"""Generate and maintain local SSH configuration.

Blocks live in ``~/.ssh/devc-remote/config`` and are included from
``~/.ssh/config``. Everything is written with LF and atomically.
"""

from __future__ import annotations

from pathlib import Path

from ..config import paths
from .runner import CommandRunner

INCLUDE_LINE = "Include devc-remote/config"


def block_key(context_name: str, project_name: str) -> str:
    return f"{context_name}/{project_name}"


def _start_marker(key: str) -> str:
    return f"# >>> devc-remote:{key} >>>"


def _end_marker(key: str) -> str:
    return f"# <<< devc-remote:{key} <<<"


def render_block(
    *,
    key: str,
    alias: str,
    hostname: str,
    port: int,
    user: str | None,
    proxy_jump: str | None,
    forward_agent: bool,
    known_hosts: str = "~/.ssh/devc-remote/known_hosts",
) -> str:
    lines = [
        _start_marker(key),
        f"Host {alias}",
        f"    HostName {hostname}",
        f"    Port {port}",
    ]
    if user:
        lines.append(f"    User {user}")
    if proxy_jump:
        lines.append(f"    ProxyJump {proxy_jump}")
    lines += [
        f"    ForwardAgent {'yes' if forward_agent else 'no'}",
        "    StrictHostKeyChecking accept-new",
        f"    UserKnownHostsFile {known_hosts}",
        "    ServerAliveInterval 30",
        "    ServerAliveCountMax 3",
        _end_marker(key),
    ]
    return "\n".join(lines) + "\n"


def ensure_include(
    main_config: Path,
    *,
    include: str = INCLUDE_LINE,
) -> bool:
    """Ensure ``Include devc-remote/config`` exists. Returns True if changed."""
    text = paths.read_text_lf(main_config)
    wanted = include.strip()
    for line in text.splitlines():
        stripped = line.strip()
        if stripped == wanted:
            return False
        if stripped.startswith("Include ") and stripped.split(None, 1)[1].strip().endswith(
            "devc-remote/config"
        ):
            return False

    if text and not text.endswith("\n"):
        text += "\n"
    new_text = f"{wanted}\n\n{text}" if text else f"{wanted}\n"
    paths.atomic_write_lf(main_config, new_text)
    return True


def upsert_block(config_path: Path, *, key: str, block: str) -> None:
    text = paths.read_text_lf(config_path)
    lines = text.splitlines()
    start = _start_marker(key)
    end = _end_marker(key)

    output: list[str] = []
    index = 0
    while index < len(lines):
        if lines[index].strip() == start:
            while index < len(lines) and lines[index].strip() != end:
                index += 1
            index += 1  # skip end marker
            continue
        output.append(lines[index])
        index += 1

    while output and output[-1].strip() == "":
        output.pop()

    block_lines = block.rstrip("\n").splitlines()
    if output:
        output.append("")
    output.extend(block_lines)

    new_text = "\n".join(output) + "\n"
    paths.atomic_write_lf(config_path, new_text)


def remove_block(config_path: Path, *, key: str) -> bool:
    text = paths.read_text_lf(config_path)
    if not text:
        return False
    lines = text.splitlines()
    start = _start_marker(key)
    end = _end_marker(key)
    output: list[str] = []
    index = 0
    removed = False
    while index < len(lines):
        if lines[index].strip() == start:
            while index < len(lines) and lines[index].strip() != end:
                index += 1
            index += 1
            removed = True
            continue
        output.append(lines[index])
        index += 1
    if not removed:
        return False

    while output and output[-1].strip() == "":
        output.pop()
    new_text = ("\n".join(output) + "\n") if output else ""
    paths.atomic_write_lf(config_path, new_text)
    return True


def known_hosts_key(host: str, port: int) -> str:
    return f"[{host}]:{port}"


def cleanup_known_hosts(
    known_hosts: Path,
    *,
    host: str,
    port: int,
    runner: CommandRunner | None = None,
) -> None:
    """Remove a host key entry using ssh-keygen -R, then enforce removal."""
    key = known_hosts_key(host, port)
    if runner is not None and known_hosts.exists():
        runner.run(["ssh-keygen", "-R", key, "-f", str(known_hosts)])
        old = known_hosts.with_name(known_hosts.name + ".old")
        if old.exists():
            try:
                old.unlink()
            except OSError:
                pass

    text = paths.read_text_lf(known_hosts)
    if not text:
        return
    kept: list[str] = []
    changed = False
    for line in text.splitlines():
        if line.split() and line.split()[0] == key:
            changed = True
            continue
        kept.append(line)
    if changed:
        new_text = ("\n".join(kept) + "\n") if kept else ""
        paths.atomic_write_lf(known_hosts, new_text, mode=0o600)


def display_known_hosts_path(known_hosts: Path) -> str:
    try:
        home = Path.home()
        return "~/" + str(known_hosts.relative_to(home)).replace("\\", "/")
    except ValueError:
        return known_hosts.as_posix()


def apply_project_block(
    *,
    key: str,
    alias: str,
    hostname: str,
    port: int,
    user: str | None,
    proxy_jump: str | None,
    forward_agent: bool,
    main_config: Path,
    generated_config: Path,
    known_hosts: Path,
    runner: CommandRunner | None = None,
) -> None:
    ensure_include(main_config)
    block = render_block(
        key=key,
        alias=alias,
        hostname=hostname,
        port=port,
        user=user,
        proxy_jump=proxy_jump,
        forward_agent=forward_agent,
        known_hosts=display_known_hosts_path(known_hosts),
    )
    upsert_block(generated_config, key=key, block=block)
    cleanup_known_hosts(known_hosts, host=hostname, port=port, runner=runner)


def write_lf(path: Path, content: str, *, mode: int | None = None) -> None:
    paths.atomic_write_lf(path, content, mode=mode)


__all__ = [
    "INCLUDE_LINE",
    "block_key",
    "render_block",
    "ensure_include",
    "upsert_block",
    "remove_block",
    "cleanup_known_hosts",
    "known_hosts_key",
    "apply_project_block",
    "display_known_hosts_path",
    "write_lf",
]
