"""``devc-remote build``."""

from __future__ import annotations

import json
import re
from typing import Any

import click

from ..config import defaults, merge
from ..config.models import Runtime
from ..errors import ConfigError, RemoteCommandError
from ..output import render_kv
from ..runtime import devcontainer as dc
from ..runtime import docker as docker_mod
from ..runtime import identity, user_feature
from .common import (
    AppContext,
    apply_local_options,
    cleanup_generated,
    common_options,
    complete_projects,
    discover_project_config,
    make_remote,
    resolve_project,
    resolve_workspace,
    select_context,
    state_paths,
)


@click.command("build")
@common_options
@click.argument("project", required=False, shell_complete=complete_projects)
@click.option("--path", "project_path", default=None, help="Workspace path on the target.")
@click.option("--no-cache", "no_cache", is_flag=True, help="Build without cache.")
@click.option("--image-name", "image_name", default=None, help="Override the image tag.")
@click.option("--keep-generated", "keep_generated", is_flag=True, help="Keep generated config.")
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
    project_path: str | None,
    no_cache: bool,
    image_name: str | None,
    keep_generated: bool,
) -> None:
    """Build the project image on the SSH target (no container is created)."""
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
    resolved_project = resolve_project(context, project, project_path)
    remote = make_remote(context, app)

    home = remote.home()
    workspace = resolve_workspace(remote, context, resolved_project)
    devcontainer_path, devcontainer_cfg = discover_project_config(
        remote, workspace, resolved_project.config
    )

    intent = merge.build_intent(context, resolved_project, devcontainer_cfg)
    merge.validate_supported(intent, context)
    if not intent.get("build") and not intent.get("dockerFile"):
        raise ConfigError(
            f"project {resolved_project.name!r} has no build configuration; nothing to build "
            "(image-only projects are not buildable)",
            code="NOTHING_TO_BUILD",
            context=context.name,
        )

    digest = merge.config_hash(intent, context, resolved_project)
    docker_info = docker_mod.preflight(remote, context.docker)
    if docker_info.docker != context.docker:
        remote = make_remote(context, app, docker=docker_info.docker)
    cli = dc.resolve_cli(remote, context.devcontainer_cli)
    dc.version(remote, cli)

    owner = identity.resolve_owner(
        context, remote, warn=app.warn, cache=app._owner_cache
    )
    state = state_paths(context, remote, owner)
    generated = state.generated_config(context.name, resolved_project.name, digest)
    needs_user_feature = defaults.USER_FEATURE_ID in (intent.get("features") or {})
    build_feature_ref = (
        user_feature.feature_ref_for_build(workspace, generated, remote.path_module)
        if needs_user_feature
        else None
    )

    final = merge.inject_baseline(
        intent,
        context,
        resolved_project,
        Runtime(
            owner=owner,
            remote_home=home,
            workspace=workspace,
            authorized_keys_dir=state.owner_dir,
            ssh_port=None,
            ssh_run_args=[],
        ),
        user_feature_ref=build_feature_ref,
    )
    base_dir = (
        remote.path_module.dirname(devcontainer_path)
        if devcontainer_path
        else workspace
    )
    final = merge.rewrite_relative_paths(
        final, base_dir, path_module=remote.path_module
    )
    target_image = image_name or _default_image_name(
        context.name, resolved_project.name
    )

    feature_state = None
    if needs_user_feature:
        feature_state = user_feature.materialize_user_feature(remote, workspace)

    remote.write_file(
        generated,
        (json.dumps(final, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
        mode=0o600,
    )

    try:
        result = dc.build(
            remote,
            cli,
            workspace=workspace,
            config_path=generated,
            image_name=target_image,
            buildkit=docker_info.docker.buildkit,
            no_cache=no_cache,
        )
    except RemoteCommandError:
        reporter.info(f"generated config kept for troubleshooting: {generated}")
        if feature_state is not None:
            reporter.info(
                "bundled user feature kept for troubleshooting: "
                f"{feature_state.directory}"
            )
        raise

    if feature_state is not None and not keep_generated:
        try:
            user_feature.cleanup_user_feature(remote, workspace, feature_state)
        except RemoteCommandError as exc:
            reporter.warn(f"could not clean up bundled user feature: {exc}")

    if not keep_generated:
        try:
            cleanup_generated(remote, generated)
        except RemoteCommandError:
            pass

    built_image = _reported_image(result.get("imageName"), target_image)
    payload: dict[str, Any] = {
        "ok": True,
        "context": context.name,
        "project": resolved_project.name,
        "image": built_image,
        "workspace": workspace,
        "config_hash": digest,
        "devcontainer_config": devcontainer_path,
    }
    if keep_generated:
        payload["generated_config"] = generated

    if app.json_mode:
        reporter.json(payload)
        return

    reporter.out(
        render_kv(
            [
                ("context", context.name),
                ("project", resolved_project.name),
                ("image", built_image),
                ("workspace", workspace),
                ("config-hash", digest),
            ]
        )
    )
    if keep_generated:
        reporter.info(f"generated config kept at {generated}")


def _reported_image(value, fallback: str) -> str:
    if isinstance(value, str) and value:
        return value
    if isinstance(value, (list, tuple)) and value:
        first = value[0]
        if isinstance(first, str) and first:
            return first
    return fallback


def _default_image_name(context_name: str, project_name: str) -> str:
    def component(value: str) -> str:
        cleaned = re.sub(r"[^a-z0-9._-]+", "-", value.lower()).strip("-._")
        return cleaned or "x"

    return f"devc-remote/{component(context_name)}/{component(project_name)}:latest"
