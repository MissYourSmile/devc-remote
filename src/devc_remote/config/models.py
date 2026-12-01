"""Configuration data models.

All models are frozen dataclasses so they can be shared across threads in
``ls`` without defensive copies.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

PortRange = tuple[int, int]


@dataclass(frozen=True)
class SshConfig:
    host: str = "localhost"
    user: str | None = None
    port: int = 22
    container_port: int = 2222
    bind_address: str = "127.0.0.1"
    port_range: PortRange | None = (22000, 22999)
    forward_agent: bool = True
    client_path: str | None = None
    add_path: str | None = None


@dataclass(frozen=True)
class DockerConfig:
    context: str | None = None
    host: str | None = None
    buildkit: str = "auto"

    def endpoint_label(self) -> str:
        """Human readable Docker access mode."""
        if self.context:
            return self.context if self.context == "rootless" else f"context:{self.context}"
        if self.host:
            if "/run/user/" in self.host or "rootless" in self.host:
                return "rootless"
            return self.host
        return "default"


@dataclass(frozen=True)
class UserOptions:
    """Options for the bundled ``user`` feature.

    ``None`` means "not configured"; the feature metadata supplies defaults.
    ``uid`` / ``gid`` are normalized to strings (``"auto"`` or digits).
    """

    username: str | None = None
    uid: str | None = None
    gid: str | None = None
    group: str | None = None
    shell: str | None = None


@dataclass(frozen=True)
class BaselineConfig:
    features: dict[str, dict] = field(default_factory=dict)
    run_args: list[str] = field(default_factory=list)
    mounts: list[str] = field(default_factory=list)
    post_start: list[str] = field(default_factory=list)
    container_env: dict[str, str] = field(default_factory=dict)
    remote_env: dict[str, str] = field(default_factory=dict)
    image: str | None = None


@dataclass(frozen=True)
class Project:
    name: str
    path: str
    config: str | None = None
    container_user: str | None = None
    ensure_user: bool | None = None
    ensure_git: bool | None = None
    user: UserOptions | None = None
    image: str | None = None
    baseline: BaselineConfig = field(default_factory=BaselineConfig)


@dataclass(frozen=True)
class Context:
    name: str
    inherit: bool
    ssh: SshConfig
    docker: DockerConfig
    workspace_root: str
    owner: str | None
    container_user: str
    port_range: PortRange | None
    remote_state_dir: str
    devcontainer_cli: str | None
    projects: dict[str, Project]
    baseline: BaselineConfig
    mode: str = "ssh"
    ensure_user: bool = True
    ensure_git: bool = True
    user: UserOptions = field(default_factory=UserOptions)


@dataclass(frozen=True)
class ContextEntry:
    name: str
    inherit: bool | None
    config: str | None
    raw: dict


@dataclass(frozen=True)
class Settings:
    version: int
    inherit: bool
    config_dir: Path
    contexts: list[ContextEntry]
    shared: dict


@dataclass(frozen=True)
class Runtime:
    """Values known only at execution time (after SSH probes)."""

    owner: str
    remote_home: str
    workspace: str
    authorized_keys_dir: str
    ssh_port: int | None
    ssh_run_args: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class PreparedConfig:
    intent: dict
    final: dict
    hash: str
