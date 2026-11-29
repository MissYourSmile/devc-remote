"""``devc-remote down``."""

from __future__ import annotations

from typing import Any

import click

from ..output import render_kv
from ..runtime import docker as docker_mod
from ..runtime import identity
from .common import (
    AppContext,
    apply_local_options,
    common_options,
    complete_projects,
    make_remote,
    remove_ssh_block,
    resolve_project,
    select_context,
)


@click.command("down")
@common_options
@click.argument("project", required=False, shell_complete=complete_projects)
@click.option("--all", "all_projects", is_flag=True, help="All projects in the context.")
@click.option("--stop-only", "stop_only", is_flag=True, help="Stop without deleting.")
@click.option("--rm-image", "rm_image", is_flag=True, help="Remove unused images.")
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
    all_projects: bool,
    stop_only: bool,
    rm_image: bool,
) -> None:
    """Stop (and by default remove) containers for an owner/context/project."""
    apply_local_options(
        app,
        context_name=context_name,
        json_mode=json_mode,
        verbose=verbose,
        no_color=no_color,
        config_dir=config_dir,
        timeout=timeout,
    )
    reporter = app.reporter
    context = select_context(app)
    remote = make_remote(context, app)
    owner = identity.resolve_owner(context, remote, warn=app.warn, cache=app._owner_cache)

    requested_project = None
    if not all_projects:
        requested_project = resolve_project(context, project, None)

    rows = docker_mod.list_containers(
        remote,
        owner,
        context_name=context.name,
        project=requested_project.name if requested_project else None,
        all=True,
    )

    removed: list[dict[str, Any]] = []
    stopped: list[dict[str, Any]] = []
    images: set[str] = set()

    for row in rows:
        ssh_port = row.ssh_port
        if ssh_port is None and row.state.lower() == "running":
            ssh_port = docker_mod.container_port(
                remote, row.id, context.ssh.container_port
            )
        item = {
            "project": row.project,
            "container_id": row.id,
            "ssh_port": ssh_port,
            "image": row.image,
        }
        if stop_only:
            docker_mod.stop_container(remote, row.id)
            stopped.append(item)
            continue
        docker_mod.remove_container(remote, row.id)
        removed.append(item)
        if row.image:
            images.add(row.image)
        if row.project:
            remove_ssh_block(
                context,
                row.project,
                context.ssh.bind_address,
                ssh_port,
                runner=app.runner,
            )

    if not stop_only and requested_project is not None:
        # Idempotent: also clean a stale SSH block when the container is gone.
        remove_ssh_block(
            context,
            requested_project.name,
            context.ssh.bind_address,
            None,
            runner=app.runner,
        )

    images_removed: list[str] = []
    if rm_image and not stop_only:
        for image in sorted(images):
            if docker_mod.image_in_use(remote, image):
                app.warn(f"image {image} is still used by another container; keeping it")
                continue
            if docker_mod.remove_image(remote, image):
                images_removed.append(image)
            else:
                app.warn(f"failed to remove image {image}")

    not_found = not rows and requested_project is not None
    payload = {
        "ok": True,
        "context": context.name,
        "owner": owner,
        "removed": removed,
        "stopped": stopped,
        "images_removed": images_removed,
        "not_found": not_found,
    }

    if app.json_mode:
        reporter.json(payload)
        return

    pairs = [
        ("context", context.name),
        ("owner", owner),
        ("removed", len(removed)),
        ("stopped", len(stopped)),
    ]
    if requested_project is not None:
        pairs.insert(1, ("project", requested_project.name))
    if rm_image:
        pairs.append(("images-removed", len(images_removed)))
    if not_found:
        pairs.append(("status", "not found (treated as success)"))
    reporter.out(render_kv(pairs))
    for item in removed:
        reporter.out(f"  removed {item['project'] or item['container_id'][:12]}")
    for item in stopped:
        reporter.out(f"  stopped {item['project'] or item['container_id'][:12]}")
    for image in images_removed:
        reporter.out(f"  removed image {image}")
