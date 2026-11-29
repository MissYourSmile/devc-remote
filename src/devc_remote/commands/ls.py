"""``devc-remote ls``."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

import click

from ..config.loader import resolve_context
from ..config.models import Context
from ..output import render_table
from ..runtime import docker as docker_mod
from ..runtime import identity
from ..runtime.remote_fs import Remote
from .common import (
    AppContext,
    apply_local_options,
    common_options,
    make_remote,
)


@dataclass
class ContextListing:
    context: str
    ssh_host: str
    docker: str
    mode: str = "ssh"
    owner: str | None = None
    containers: list[dict[str, Any]] = field(default_factory=list)
    error: str | None = None


def collect_listing(
    context: Context,
    app: AppContext,
    *,
    all_containers: bool,
) -> ContextListing:
    listing = ContextListing(
        context=context.name,
        ssh_host="local" if context.mode == "local" else context.ssh.host,
        docker=context.docker.endpoint_label(),
        mode=context.mode,
    )
    try:
        remote = make_remote(context, app)
        owner = identity.resolve_owner(
            context, remote, warn=app.warn, cache=app._owner_cache
        )
        listing.owner = owner
        rows = docker_mod.list_containers(
            remote, owner, context_name=context.name, all=all_containers
        )
        listing.containers = _merge_configured(context, remote, rows)
    except Exception as exc:  # per-context failure must not abort others
        listing.error = _format_error(exc)
    return listing


def _format_error(exc: Exception) -> str:
    from ..errors import RemoteCommandError

    if isinstance(exc, RemoteCommandError) and exc.stderr:
        lines = [line.strip() for line in exc.stderr.splitlines() if line.strip()]
        if lines:
            return f"{exc.message}: {lines[-1]}"
    return str(exc)


def _merge_configured(context: Context, remote: Remote, rows) -> list[dict[str, Any]]:
    by_project: dict[str, dict[str, Any]] = {}
    for row in rows:
        project = row.project or row.name or row.id[:12]
        ssh_port = row.ssh_port
        if ssh_port is None:
            ssh_port = docker_mod.container_port(remote, row.id, context.ssh.container_port)
        by_project[project] = _row_payload(context, project, row, ssh_port)

    for project_name in context.projects:
        if project_name not in by_project:
            by_project[project_name] = _absent_payload(project_name)

    return [by_project[name] for name in sorted(by_project)]


def _row_payload(context: Context, project: str, row, ssh_port: int | None) -> dict[str, Any]:
    return {
        "project": project,
        "state": row.state or row.status or "unknown",
        "ssh_host": identity.ssh_host_alias(context.name, project) if ssh_port else None,
        "ssh_port": ssh_port,
        "container_id": row.id[:12],
        "workspace": row.workspace,
        "owner": row.owner,
        "container_user": row.container_user,
        "config_hash": row.config_hash,
    }


def _absent_payload(project: str) -> dict[str, Any]:
    return {
        "project": project,
        "state": "absent",
        "ssh_host": None,
        "ssh_port": None,
        "container_id": None,
        "workspace": None,
        "owner": None,
        "container_user": None,
        "config_hash": None,
    }


def render_listings(listings: list[ContextListing]) -> str:
    blocks: list[str] = []
    for listing in listings:
        header = (
            f"[{listing.context}]  ssh={listing.ssh_host}  docker={listing.docker}"
        )
        lines = [header]
        if listing.error:
            lines.append(f"  ERROR: {listing.error}")
        else:
            if not listing.containers:
                lines.append("  (no containers or configured projects)")
            else:
                rows = [
                    [
                        item["project"],
                        item["state"],
                        item["ssh_host"] or "-",
                        item["ssh_port"] if item["ssh_port"] is not None else "-",
                        item["container_id"] or "-",
                        item["workspace"] or "-",
                    ]
                    for item in listing.containers
                ]
                table = render_table(
                    ["PROJECT", "STATE", "SSH", "PORT", "CONTAINER", "WORKSPACE"], rows
                )
                lines.extend("  " + line for line in table.splitlines())
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def listings_to_json(listings: list[ContextListing]) -> dict[str, Any]:
    contexts: list[dict[str, Any]] = []
    for listing in listings:
        payload: dict[str, Any] = {
            "context": listing.context,
            "mode": listing.mode,
            "ssh_host": listing.ssh_host,
            "docker": listing.docker,
        }
        if listing.error:
            payload["error"] = listing.error
            payload["containers"] = []
        else:
            payload["owner"] = listing.owner
            payload["containers"] = listing.containers
        contexts.append(payload)
    return {"ok": True, "contexts": contexts}


@click.command("ls")
@common_options
@click.option("--all", "all_containers", is_flag=True, help="Include stopped containers.")
@click.option(
    "--contexts", "list_contexts", is_flag=True, help="Only list configured contexts."
)
@click.pass_obj
def command(
    app: AppContext,
    context_name: str | None,
    json_mode: bool | None,
    verbose: int,
    no_color: bool | None,
    config_dir: str | None,
    timeout: float | None,
    all_containers: bool,
    list_contexts: bool,
) -> None:
    """List containers grouped by context, or configured contexts."""
    apply_local_options(
        app,
        context_name=context_name,
        json_mode=json_mode,
        verbose=verbose,
        no_color=no_color,
        config_dir=config_dir,
        timeout=timeout,
    )
    settings = app.settings()
    reporter = app.reporter

    if list_contexts:
        payload = _contexts_payload(app, settings)
        if app.json_mode:
            reporter.json(payload)
        else:
            rows = [
                [item["context"], item["ssh_host"], item["docker"], len(item["projects"])]
                for item in payload["contexts"]
            ]
            reporter.out(render_table(["NAME", "SSH", "DOCKER", "PROJECTS"], rows))
        return

    wanted = app.context_name
    if wanted is not None:
        contexts = [resolve_context(settings, wanted, warn=app.warn)]
    else:
        contexts = [resolve_context(settings, e.name, warn=app.warn) for e in settings.contexts]

    max_workers = max(1, min(8, len(contexts)))
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        listings = list(
            pool.map(lambda ctx: collect_listing(ctx, app, all_containers=all_containers), contexts)
        )

    if app.json_mode:
        reporter.json(listings_to_json(listings))
    else:
        reporter.out(render_listings(listings))


def _contexts_payload(app: AppContext, settings) -> dict[str, Any]:
    contexts = []
    for entry in settings.contexts:
        item: dict[str, Any] = {"context": entry.name}
        try:
            context = resolve_context(settings, entry.name, warn=app.warn)
            item.update(
                {
                    "mode": context.mode,
                    "ssh_host": "local" if context.mode == "local" else context.ssh.host,
                    "docker": context.docker.endpoint_label(),
                    "projects": list(context.projects),
                    "owner": context.owner,
                    "port_range": list(context.port_range) if context.port_range else None,
                }
            )
        except Exception as exc:
            item["error"] = str(exc)
            item.setdefault("mode", None)
            item.setdefault("ssh_host", None)
            item.setdefault("docker", None)
            item.setdefault("projects", [])
        contexts.append(item)
    return {"ok": True, "contexts": contexts}

