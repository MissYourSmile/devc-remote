"""``devc-remote status``."""

from __future__ import annotations

from typing import Any

import click

from ..errors import ConfigError, NotFoundError, RemoteCommandError
from ..output import render_kv
from ..runtime import docker as docker_mod
from ..runtime import identity
from .common import (
    AppContext,
    apply_local_options,
    common_options,
    complete_projects,
    discover_project_config,
    make_remote,
    resolve_project,
    select_context,
)
from .ls import collect_listing, listings_to_json, render_listings


@click.command("status")
@common_options
@click.argument("project", required=False, shell_complete=complete_projects)
@click.option("--logs", "log_lines", type=int, default=None, help="Append last N log lines.")
@click.pass_obj
def command(
    app: AppContext,
    context_name: str | None,
    json_mode: bool | None,
    verbose: int,
    no_color: bool | None,
    config_dir: str | None,
    timeout: float | None,
    project: str | None,
    log_lines: int | None,
) -> None:
    """Show one project/container, or an overview for the context."""
    apply_local_options(
        app,
        context_name=context_name,
        json_mode=json_mode,
        verbose=verbose,
        no_color=no_color,
        config_dir=config_dir,
        timeout=timeout,
    )
    context = select_context(app)
    reporter = app.reporter

    if project is None:
        listing = collect_listing(context, app, all_containers=True)
        if app.json_mode:
            reporter.json(listings_to_json([listing]))
        else:
            reporter.out(render_listings([listing]))
        return

    resolved_project = resolve_project(context, project, None)
    remote = make_remote(context, app)
    owner = identity.resolve_owner(context, remote, warn=app.warn, cache=app._owner_cache)
    rows = docker_mod.list_containers(
        remote,
        owner,
        context_name=context.name,
        project=resolved_project.name,
        all=True,
    )
    if not rows:
        raise NotFoundError(
            f"container for project {resolved_project.name!r} not found in context "
            f"{context.name!r} (owner={owner})",
            code="CONTAINER_NOT_FOUND",
            context=context.name,
        )
    row = next((item for item in rows if item.running), rows[0])
    detail = docker_mod.inspect_container(remote, row.id)

    ssh_port = row.ssh_port
    if ssh_port is None:
        ssh_port = docker_mod.container_port(remote, row.id, context.ssh.container_port)
    ssh_user = row.container_user
    if not ssh_user or ssh_user == "auto":
        ssh_user = _project_remote_user(remote, row, resolved_project)
    if not ssh_user or ssh_user == "auto":
        exec_result = remote.run(["docker", "exec", row.id, "id", "-un"], timeout=30)
        if exec_result.ok and exec_result.text().strip():
            ssh_user = exec_result.text().strip()

    labels = {
        key: value
        for key, value in row.labels.items()
        if key.startswith("devc-remote.")
    }

    payload: dict[str, Any] = {
        "context": context.name,
        "mode": context.mode,
        "project": resolved_project.name,
        "owner": row.owner or owner,
        "state": row.state or detail.get("State", {}).get("Status"),
        "health": (detail.get("State") or {}).get("Health", {}).get("Status")
        if isinstance(detail.get("State"), dict)
        else None,
        "container_id": row.id,
        "image": row.image or detail.get("Config", {}).get("Image"),
        "created": detail.get("Created"),
        "started": (detail.get("State") or {}).get("StartedAt")
        if isinstance(detail.get("State"), dict)
        else None,
        "ssh_host": identity.ssh_host_alias(context.name, resolved_project.name),
        "ssh_port": ssh_port,
        "ssh_user": ssh_user,
        "workspace": row.workspace,
        "config_hash": row.config_hash,
        "docker": context.docker.endpoint_label(),
        "labels": labels,
    }
    if log_lines is not None:
        payload["logs"] = docker_mod.logs(remote, row.id, log_lines)

    if app.json_mode:
        reporter.json(payload)
        return

    pairs = [
        ("context", payload["context"]),
        ("mode", payload["mode"]),
        ("project", payload["project"]),
        ("owner", payload["owner"]),
        ("state", payload["state"]),
        ("health", payload["health"]),
        ("container", payload["container_id"]),
        ("image", payload["image"]),
        ("created", payload["created"]),
        ("started", payload["started"]),
        ("docker", payload["docker"]),
        ("ssh", payload["ssh_host"]),
        ("port", payload["ssh_port"]),
        ("user", payload["ssh_user"]),
        ("workspace", payload["workspace"]),
        ("config-hash", payload["config_hash"]),
    ]
    reporter.out(render_kv(pairs))
    if labels:
        reporter.out("")
        reporter.out(render_kv(sorted(labels.items())))
    if log_lines is not None:
        reporter.out("")
        reporter.out(payload["logs"].rstrip("\n"))


def _project_remote_user(remote, row, project) -> str | None:
    """Best-effort ``remoteUser`` for containers labeled ``auto``.

    ``docker exec id -un`` reports the container's run user (usually root), not
    the devcontainer ``remoteUser``, so prefer the project configuration.
    """
    workspace = row.workspace or project.path
    if not workspace:
        return None
    if workspace.startswith("~"):
        workspace = remote.expand_path(workspace)
    try:
        _, config = discover_project_config(remote, workspace, project.config)
    except (ConfigError, RemoteCommandError):
        return None
    if isinstance(config, dict):
        value = config.get("remoteUser")
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None
