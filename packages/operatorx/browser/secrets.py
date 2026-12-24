"""User-registered secrets and files. Models only ever see their reference names."""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import BaseModel, SecretStr

from operatorx.browser.network import host_matches
from operatorx.shared.ids import new_id

SECRET_REF = re.compile(r"\{\{secret:([\w.\-]+)\}\}")


class BoundSecret(BaseModel):
    name: str
    value: SecretStr
    domain: str


class AuthorizedFile(BaseModel):
    file_id: str
    name: str
    path: Path


class SecretVault:
    """In-memory only. A secret can be used solely on the domain it was registered for."""

    def __init__(self) -> None:
        self._secrets: dict[str, BoundSecret] = {}
        self._files: dict[str, AuthorizedFile] = {}

    def add(self, name: str, value: str, domain: str) -> None:
        self._secrets[name] = BoundSecret(name=name, value=SecretStr(value), domain=domain)

    def describe(self) -> list[str]:
        """Reference names and domains, safe to show to a model."""
        return [f"{{{{secret:{s.name}}}}} (only on {s.domain})" for s in self._secrets.values()]

    def values(self) -> list[str]:
        return [s.value.get_secret_value() for s in self._secrets.values()]

    def permits(self, text: str, url: str) -> bool:
        """Whether every secret referenced in text is bound to url's host."""
        host = urlsplit(url).hostname or ""
        return all(
            name in self._secrets and host_matches(host, [self._secrets[name].domain])
            for name in SECRET_REF.findall(text)
        )

    def resolve(self, text: str, url: str) -> str:
        if not self.permits(text, url):
            raise PermissionError("secret is not bound to this site")
        return SECRET_REF.sub(lambda m: self._secrets[m[1]].value.get_secret_value(), text)

    def add_file(self, path: Path, name: str) -> AuthorizedFile:
        file = AuthorizedFile(file_id=new_id("file"), name=name, path=path)
        self._files[file.file_id] = file
        return file

    def file(self, file_id: str) -> AuthorizedFile | None:
        return self._files.get(file_id)

    def files(self) -> list[AuthorizedFile]:
        return list(self._files.values())
