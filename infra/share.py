"""Put the copy on this computer online through a Cloudflare quick tunnel, locked with a token.

Usage: uv run python infra/share.py [--model openai_compatible:<model>] [--reasoning-effort none]
"""

from __future__ import annotations

import argparse
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
from pathlib import Path
from typing import TextIO, cast

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "apps" / "web" / "out"
TOKEN = ROOT / "data" / "share-token.txt"
ADDRESS = re.compile(r"https://(?!api\.)[a-z0-9-]+\.trycloudflare\.com")
INSTALLED = Path(r"C:\Program Files (x86)\cloudflared\cloudflared.exe")


def _cloudflared() -> str:
    if found := shutil.which("cloudflared"):
        return found
    if INSTALLED.exists():
        return str(INSTALLED)
    sys.exit("cloudflared is not installed. See docs/deploy.md.")


def _token() -> str:
    """Keep one token across restarts, readable only through this computer's files."""
    if not TOKEN.exists():
        TOKEN.parent.mkdir(exist_ok=True)
        TOKEN.write_text(secrets.token_urlsafe(32), encoding="utf-8")
        TOKEN.chmod(0o600)
    token = TOKEN.read_text(encoding="utf-8").strip()
    if len(token) < 32:
        sys.exit(f"The token in {TOKEN} is too short. Delete the file to get a new one.")
    return token


def _require_free(port: int) -> None:
    """Whatever already listens there would be put online instead."""
    with socket.socket() as probe:
        probe.settimeout(1)
        if probe.connect_ex(("127.0.0.1", port)) == 0:
            sys.exit(f"Port {port} is in use. Stop that program first, or pass --port.")


def _address(tunnel: subprocess.Popen[str]) -> str:
    log = cast(TextIO, tunnel.stderr)
    for line in log:
        if match := ADDRESS.search(line):
            # Keep reading, or the full pipe would block cloudflared.
            threading.Thread(target=log.read, daemon=True).start()
            return match[0]
    sys.exit("Cloudflare gave no address. Check the internet connection and try again.")


def main() -> int:
    options = argparse.ArgumentParser(description=__doc__)
    options.add_argument("--port", type=int, default=8000)
    options.add_argument("--model", help="provider:model, instead of the one in .env")
    options.add_argument("--reasoning-effort", help='"none" for local models')
    chosen = options.parse_args()
    if not (WEB / "index.html").exists():
        sys.exit("Build the dashboard first. See docs/deploy.md.")
    program, token = _cloudflared(), _token()
    _require_free(chosen.port)

    local = f"http://127.0.0.1:{chosen.port}"
    tunnel = subprocess.Popen(
        [program, "tunnel", "--no-autoupdate", "--url", local],
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    try:
        address = _address(tunnel)
        env = os.environ | {
            "OPERATORX_HOST": "127.0.0.1",
            "OPERATORX_PORT": str(chosen.port),
            "OPERATORX_API_TOKEN": token,
            "OPERATORX_PUBLIC_URL": address,
            "OPERATORX_WEB_DIR": str(WEB),
        }
        if chosen.model:
            env["OPERATORX_MODEL_DEFAULT"] = chosen.model
        if chosen.reasoning_effort:
            env["OPERATORX_OPENAI_COMPATIBLE_REASONING_EFFORT"] = chosen.reasoning_effort
        print(f"\nAddress: {address}\nToken:   in {TOKEN}\nStop:    Ctrl+C\n", flush=True)
        command = [sys.executable, "-c", "from operatorx_api.main import run; run()"]
        return subprocess.run(command, env=env, cwd=ROOT, check=False).returncode
    except KeyboardInterrupt:
        return 0
    finally:
        tunnel.terminate()


if __name__ == "__main__":
    sys.exit(main())
