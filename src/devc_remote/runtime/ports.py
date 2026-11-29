"""Port parsing and selection.

The host port for the container sshd is chosen from a closed range. Dynamic
port choice never affects the config hash (see ``merge.strip_dynamic_port``).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

from ..config.models import Context
from ..errors import ConflictError
from .remote_fs import Remote

_PORT_FORWARD_RE = re.compile(r":(\d+)->")
_SS_PORT_RE = re.compile(r":(\d+)\s")


@dataclass(frozen=True)
class PortMapping:
    host_port: int | None
    container_port: int | None


@dataclass
class PortPlan:
    host_port: int | None
    run_args: list[str] = field(default_factory=list)
    fixed: bool = False


def parse_ps_ports(text: str) -> set[int]:
    return {int(match) for match in _PORT_FORWARD_RE.findall(text)}


def parse_ss_ports(text: str) -> set[int]:
    ports: set[int] = set()
    for line in text.splitlines():
        for match in _SS_PORT_RE.findall(line):
            ports.add(int(match))
    return ports


def used_ports(remote: Remote) -> set[int]:
    result = remote.run(
        ["docker", "ps", "-a", "--format", "{{.Ports}}"], timeout=30
    )
    if not result.ok:
        from .docker import _raise_docker_failure

        _raise_docker_failure(result, "failed to list Docker published ports")
    ports = parse_ps_ports(result.text())
    # Optional: catch non-Docker listeners too. Ignore failures.
    ss = remote.sh(
        "command -v ss >/dev/null 2>&1 && ss -lntH || true", env={}
    )
    if ss.ok and ss.text().strip():
        ports |= parse_ss_ports(ss.text())
    return ports


def parse_publish_spec(spec: str) -> PortMapping:
    value = spec.split("/", 1)[0]
    if value.startswith("["):
        close = value.find("]")
        rest = value[close + 1 :] if close >= 0 else ""
        parts = [p for p in rest.lstrip(":").split(":") if p != ""]
    else:
        parts = value.split(":")

    if len(parts) == 1:
        # ``-p 2222`` publishes container port 2222 on a random host port.
        return PortMapping(None, _to_int(parts[0]))
    if len(parts) == 2:
        return PortMapping(_to_int(parts[0]), _to_int(parts[1]))
    return PortMapping(_to_int(parts[-2]), _to_int(parts[-1]))


def run_args_host_ports(run_args: Iterable[Any]) -> set[int]:
    ports: set[int] = set()
    values = [str(a) for a in run_args]
    index = 0
    while index < len(values):
        arg = values[index]
        spec: str | None = None
        if arg in {"-p", "--publish"} and index + 1 < len(values):
            spec = values[index + 1]
            index += 2
        elif arg.startswith("--publish=") or arg.startswith("-p="):
            spec = arg.split("=", 1)[1]
            index += 1
        else:
            index += 1
            continue
        mapping = parse_publish_spec(spec)
        if mapping.host_port is not None:
            ports.add(mapping.host_port)
    return ports


def find_ssh_mapping(run_args: Iterable[Any], container_port: int) -> PortMapping | None:
    values = [str(a) for a in run_args]
    index = 0
    while index < len(values):
        arg = values[index]
        spec: str | None = None
        if arg in {"-p", "--publish"} and index + 1 < len(values):
            spec = values[index + 1]
            index += 2
        elif arg.startswith("--publish=") or arg.startswith("-p="):
            spec = arg.split("=", 1)[1]
            index += 1
        else:
            index += 1
            continue
        mapping = parse_publish_spec(spec)
        if mapping.container_port == container_port:
            return mapping
    return None


def app_port_hosts(intent: dict) -> set[int]:
    value = intent.get("appPort")
    if value is None:
        return set()
    items = value if isinstance(value, (list, tuple)) else [value]
    ports: set[int] = set()
    for item in items:
        if isinstance(item, bool):
            continue
        if isinstance(item, int):
            ports.add(int(item))
            continue
        if isinstance(item, str):
            if item.isdigit():
                ports.add(int(item))
                continue
            mapping = parse_publish_spec(item)
            if mapping.host_port is not None:
                ports.add(mapping.host_port)
    return ports


def select_port(port_range: tuple[int, int], used: set[int]) -> int:
    start, end = port_range
    for port in range(start, end + 1):
        if port not in used:
            return port
    raise ConflictError(
        f"no free port in {start}-{end}",
        code="PORT_EXHAUSTED",
    )


def candidate_ports(
    port_range: tuple[int, int], used: set[int], limit: int = 3
) -> list[int]:
    start, end = port_range
    result: list[int] = []
    for port in range(start, end + 1):
        if port in used:
            continue
        result.append(port)
        if len(result) >= limit:
            break
    return result


def plan_ssh_port(
    context: Context,
    intent: dict,
    used: set[int],
    *,
    warn: Callable[[str], None] | None = None,
) -> PortPlan:
    warn = warn or (lambda _: None)
    container_port = context.ssh.container_port
    run_args = [str(x) for x in intent.get("runArgs") or []]

    existing = find_ssh_mapping(run_args, container_port)
    if existing is not None:
        if existing.host_port is None:
            return PortPlan(host_port=None, run_args=[], fixed=False)
        if context.port_range and not (
            context.port_range[0] <= existing.host_port <= context.port_range[1]
        ):
            warn(
                f"project already maps container port {container_port} to host port "
                f"{existing.host_port}, which is outside portRange "
                f"{context.port_range[0]}-{context.port_range[1]}; reusing it"
            )
        return PortPlan(host_port=existing.host_port, run_args=[], fixed=True)

    if context.port_range is None:
        run_args_out = ["-p", f"{context.ssh.bind_address}::{container_port}"]
        return PortPlan(host_port=None, run_args=run_args_out, fixed=False)

    if context.port_range[0] < 1024:
        warn(
            f"portRange {context.port_range[0]}-{context.port_range[1]} includes "
            "privileged ports; rootless Docker may not be able to bind them"
        )

    occupied = set(used) | app_port_hosts(intent) | run_args_host_ports(run_args)
    port = select_port(context.port_range, occupied)
    run_args_out = [
        "-p",
        f"{context.ssh.bind_address}:{port}:{container_port}",
    ]
    return PortPlan(host_port=port, run_args=run_args_out, fixed=False)


def _to_int(value: str) -> int | None:
    value = value.strip()
    if not value.isdigit():
        return None
    return int(value)
