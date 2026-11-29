"""Container identity: owner resolution, labels, host aliases."""

from __future__ import annotations

import getpass
import hashlib
import re
from typing import Callable

from ..config import defaults
from ..config.models import Context, Project
from ..errors import RemoteCommandError
from .remote_fs import Remote

NAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_UNSAFE = re.compile(r"[^A-Za-z0-9._-]")


def is_valid_name(name: str) -> bool:
    return bool(NAME_RE.match(name))


def sanitize_owner(owner: str) -> str:
    cleaned = _UNSAFE.sub("_", owner.strip())
    return cleaned or "unknown"


def resolve_owner(
    context: Context,
    remote: Remote,
    *,
    warn: Callable[[str], None] | None = None,
    cache: dict[str, str] | None = None,
) -> str:
    """owner priority: context.owner > ssh.user > remote login user > local user."""
    warn = warn or (lambda _: None)
    key = f"{context.ssh.host}:{context.ssh.user or ''}"
    if cache is not None and key in cache:
        return cache[key]

    if context.owner:
        owner = sanitize_owner(context.owner)
    elif context.mode != "local" and context.ssh.user:
        owner = sanitize_owner(context.ssh.user)
    else:
        try:
            owner = sanitize_owner(remote.login_user())
        except RemoteCommandError:
            local = getpass.getuser()
            warn(
                "could not resolve the remote login user; falling back to the "
                f"local user {local!r} as owner"
            )
            owner = sanitize_owner(local)
    if cache is not None:
        cache[key] = owner
    return owner


def container_labels(
    context: Context,
    project: Project,
    *,
    owner: str,
    workspace: str,
    container_user: str,
    config_hash: str,
    ssh_port: int | None,
) -> dict[str, str]:
    labels: dict[str, str] = {
        defaults.LABEL_VERSION: str(defaults.BASELINE_VERSION),
        defaults.LABEL_OWNER: owner,
        defaults.LABEL_CONTEXT: context.name,
        defaults.LABEL_PROJECT: project.name,
        defaults.LABEL_WORKSPACE: workspace,
        defaults.LABEL_CONTAINER_USER: container_user,
        defaults.LABEL_CONFIG_HASH: config_hash,
    }
    if ssh_port is not None:
        labels[defaults.LABEL_SSH_PORT] = str(ssh_port)
    return labels


def label_filters(owner: str, context_name: str, project: str | None = None) -> list[str]:
    """Return ``--filter label=...`` argument pairs."""
    args = ["--filter", f"label={defaults.LABEL_OWNER}={owner}"]
    args += ["--filter", f"label={defaults.LABEL_CONTEXT}={context_name}"]
    if project is not None:
        args += ["--filter", f"label={defaults.LABEL_PROJECT}={project}"]
    return args


def ssh_host_alias(context_name: str, project_name: str) -> str:
    raw = f"devc-remote-{context_name}-{project_name}"
    cleaned = _UNSAFE.sub("-", raw)
    if len(cleaned) > 60:
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:8]
        cleaned = f"{cleaned[:51]}-{digest}"
    return cleaned


def zed_url(alias: str, workspace: str) -> str:
    from urllib.parse import quote

    normalized = workspace.replace("\\", "/")
    path = normalized if normalized.startswith("/") else f"/{normalized}"
    return f"ssh://{alias}{quote(path, safe='/:')}"
