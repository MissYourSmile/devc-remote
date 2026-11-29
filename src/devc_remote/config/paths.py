"""Local paths: config directory, SSH directory, LF-safe atomic writes."""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path
from typing import Mapping

APP_DIR_NAME = "devc-remote"


def _env(environ: Mapping[str, str] | None) -> Mapping[str, str]:
    return os.environ if environ is None else environ


def config_dir(
    override: str | os.PathLike[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    home: Path | None = None,
) -> Path:
    """Return the local configuration directory.

    Windows: ``%APPDATA%\\devc-remote``
    Others:  ``${XDG_CONFIG_HOME:-~/.config}/devc-remote``
    """
    if override is not None:
        return Path(override).expanduser()
    env = _env(environ)
    if sys.platform.startswith("win") or env.get("APPDATA") and env.get("OS") == "Windows_NT":
        appdata = env.get("APPDATA")
        if appdata:
            return Path(appdata) / APP_DIR_NAME
    xdg = env.get("XDG_CONFIG_HOME")
    if xdg:
        return Path(xdg) / APP_DIR_NAME
    base = home if home is not None else Path.home()
    return base / ".config" / APP_DIR_NAME


def home_dir(*, environ: Mapping[str, str] | None = None) -> Path:
    env = _env(environ)
    if sys.platform.startswith("win") and env.get("USERPROFILE"):
        return Path(env["USERPROFILE"])
    return Path.home()


def ssh_dir(*, environ: Mapping[str, str] | None = None) -> Path:
    """Return the local ``~/.ssh`` directory.

    ``DEVC_REMOTE_SSH_DIR`` is an internal test/CI override.
    """
    env = _env(environ)
    override = env.get("DEVC_REMOTE_SSH_DIR")
    if override:
        return Path(override).expanduser()
    return home_dir(environ=environ) / ".ssh"


def devc_ssh_dir(*, environ: Mapping[str, str] | None = None) -> Path:
    return ssh_dir(environ=environ) / APP_DIR_NAME


def generated_ssh_config_path(*, environ: Mapping[str, str] | None = None) -> Path:
    return devc_ssh_dir(environ=environ) / "config"


def known_hosts_path(*, environ: Mapping[str, str] | None = None) -> Path:
    return devc_ssh_dir(environ=environ) / "known_hosts"


def main_ssh_config_path(*, environ: Mapping[str, str] | None = None) -> Path:
    return ssh_dir(environ=environ) / "config"


def atomic_write_lf(path: Path, text: str, *, mode: int | None = None) -> None:
    """Atomically write text with LF line endings (Windows included)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    data = normalized.encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if mode is not None:
            os.chmod(tmp, mode)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def read_text_lf(path: Path) -> str:
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return ""
    return raw.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
