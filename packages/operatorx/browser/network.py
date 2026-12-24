"""Network policy and the per-task egress proxy that enforces it.

Checking URLs before navigation is not enough: a public page can redirect to an internal address,
and DNS can change between the check and the connection. All browser traffic therefore goes through
a local proxy that resolves each host once, validates the addresses, and connects to exactly the
address it validated.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import logging
import socket
from urllib.parse import urlsplit

from pydantic import BaseModel, Field

from operatorx.shared.errors import OperatorXError

log = logging.getLogger(__name__)


class EgressDenied(OperatorXError):
    """A URL or host is outside the task's network policy."""


def host_matches(host: str, patterns: list[str]) -> bool:
    """Whether host equals, or is a subdomain of, any pattern."""
    host = host.lower().rstrip(".")
    return any(
        host == p or host.endswith("." + p)
        for p in (raw.lower().lstrip("*").lstrip(".").rstrip(".") for raw in patterns)
    )


class NetworkPolicy(BaseModel):
    """Which hosts a task may reach. Private addresses are denied unless listed explicitly."""

    allowed_domains: list[str] = Field(default_factory=list)
    blocked_domains: list[str] = Field(default_factory=list)
    private_hosts: list[str] = Field(default_factory=list)

    def check_url(self, url: str) -> None:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https"):
            raise EgressDenied(f"URL scheme {parts.scheme or 'missing'!r} is not allowed")
        if not parts.hostname:
            raise EgressDenied("URL has no host")
        port = parts.port or (443 if parts.scheme == "https" else 80)
        self.check_host(parts.hostname, port)
        with contextlib.suppress(ValueError):
            self.check_address(parts.hostname, port, parts.hostname)

    def check_host(self, host: str, port: int) -> None:
        if host_matches(host, self.blocked_domains):
            raise EgressDenied(f"{host} is on the blocklist")
        if self.allowed_domains and not (
            host_matches(host, self.allowed_domains) or self._is_listed_private(host, port)
        ):
            raise EgressDenied(f"{host} is not on the domain allowlist")

    def check_address(self, host: str, port: int, address: str) -> None:
        """Raise when address is not publicly routable and host is not explicitly permitted."""
        ip = ipaddress.ip_address(address)
        mapped = getattr(ip, "ipv4_mapped", None)
        if not (mapped or ip).is_global and not self._is_listed_private(host, port):
            raise EgressDenied(f"{host} resolves to a private address")

    def _is_listed_private(self, host: str, port: int) -> bool:
        return host in self.private_hosts or f"{host}:{port}" in self.private_hosts


class EgressProxy:
    """Minimal HTTP/CONNECT proxy bound to loopback, one per browser context."""

    def __init__(self, policy: NetworkPolicy) -> None:
        self._policy = policy
        self._server: asyncio.Server | None = None
        self._connections: set[asyncio.Task[None]] = set()
        self.denied: list[str] = []

    @property
    def url(self) -> str:
        if self._server is None:
            raise RuntimeError("proxy is not running")
        return f"http://127.0.0.1:{self._server.sockets[0].getsockname()[1]}"

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._accept, "127.0.0.1", 0, limit=256 * 1024)

    async def close(self) -> None:
        if self._server:
            self._server.close()
        for task in tuple(self._connections):
            task.cancel()
        await asyncio.gather(*self._connections, return_exceptions=True)

    async def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        if task is None:
            return
        self._connections.add(task)
        try:
            await self._serve(reader, writer)
        except asyncio.CancelledError:
            # Raised only by close(); returning keeps asyncio.streams from logging it.
            return
        except (OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, ValueError) as exc:
            log.debug("proxy connection ended", extra={"reason": repr(exc)})
        finally:
            self._connections.discard(task)
            writer.close()

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = await reader.readuntil(b"\r\n\r\n")
        request_line, *header_lines = head[:-4].split(b"\r\n")
        method, target, version = request_line.split(b" ", 2)
        tunnel = method == b"CONNECT"
        parts = urlsplit(("//" if tunnel else "") + target.decode("latin-1"))
        host, port = parts.hostname or "", parts.port or (443 if tunnel else 80)
        try:
            upstream_reader, upstream = await self._connect(host, port)
        except EgressDenied as exc:
            self.denied.append(f"{host}:{port}")
            log.warning("egress denied", extra={"host": host, "reason": str(exc)})
            await self._refuse(writer, 403, str(exc))
            return
        except OSError:
            await self._refuse(writer, 502, f"cannot reach {host}")
            return
        try:
            if tunnel:
                writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            else:
                path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
                kept = [
                    line
                    for line in header_lines
                    if not line.lower().startswith((b"proxy-", b"connection:"))
                ]
                lines = [b" ".join((method, path.encode("latin-1"), version)), *kept]
                upstream.write(b"\r\n".join([*lines, b"Connection: close"]) + b"\r\n\r\n")
            await self._relay(reader, writer, upstream_reader, upstream)
        finally:
            upstream.close()

    async def _connect(
        self, host: str, port: int
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        self._policy.check_host(host, port)
        loop = asyncio.get_running_loop()
        infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        addresses = list(dict.fromkeys(str(info[4][0]) for info in infos))
        for address in addresses:
            self._policy.check_address(host, port, address)
        error: OSError = OSError("no address")
        # IPv4 first: loopback test servers commonly listen on IPv4 only.
        for address in sorted(addresses, key=lambda a: ":" in a):
            try:
                return await asyncio.open_connection(address, port)
            except OSError as exc:
                error = exc
        raise error

    @staticmethod
    async def _relay(
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        upstream_reader: asyncio.StreamReader,
        upstream: asyncio.StreamWriter,
    ) -> None:
        async def pump(source: asyncio.StreamReader, sink: asyncio.StreamWriter) -> None:
            while chunk := await source.read(65536):
                sink.write(chunk)
                await sink.drain()

        tasks = [
            asyncio.create_task(pump(reader, upstream)),
            asyncio.create_task(pump(upstream_reader, writer)),
        ]
        try:
            # The response ending finishes the exchange; an idle request side must not hold it open.
            await tasks[1]
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    @staticmethod
    async def _refuse(writer: asyncio.StreamWriter, status: int, reason: str) -> None:
        body = f"Blocked by OperatorX: {reason}".encode()
        writer.write(
            f"HTTP/1.1 {status} Refused\r\nContent-Type: text/plain\r\n"
            f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode()
            + body
        )
        await writer.drain()
