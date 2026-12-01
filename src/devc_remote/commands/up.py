"""``devc-remote up``."""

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
from ..runtime import identity, ports, user_feature
from ..runtime.ssh import build_ssh_argv, docker_env
from .common import (
    AppContext,
    apply_local_options,
    cleanup_generated,
    common_options,
    complete_projects,
    discover_project_config,
    make_remote,
    read_public_keys,
    resolve_project,
    resolve_workspace,
    select_context,
    state_paths,
    write_ssh_block,
)


@click.command("up")
@common_options
@click.argument("project", required=False, shell_complete=complete_projects)
@click.option("--path", "project_path", default=None, help="Workspace path on the target.")
@click.option("--rebuild", is_flag=True, help="Remove and recreate the container.")
@click.option("--no-cache", "no_cache", is_flag=True, help="Build without cache.")
@click.option("--dry-run", "dry_run", is_flag=True, help="Print the plan and exit.")
@click.option("--no-ssh-config", "no_ssh_config", is_flag=True, help="Do not write SSH config.")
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
    rebuild: bool,
    no_cache: bool,
    dry_run: bool,
    no_ssh_config: bool,
    keep_generated: bool,
) -> None:
    """Create or reuse a dev container and publish its SSH port."""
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
    resolved_project = resolve_project(context, project, project_path)
    remote = make_remote(context, app)

    home = remote.home()
    workspace = resolve_workspace(remote, context, resolved_project)
    devcontainer_path, devcontainer_cfg = discover_project_config(
        remote, workspace, resolved_project.config
    )

    intent = merge.build_intent(context, resolved_project, devcontainer_cfg)
    merge.validate_supported(intent, context)
    digest = merge.config_hash(intent, context, resolved_project)

    docker_info = docker_mod.preflight(remote, context.docker)
    if docker_info.docker != context.docker:
        remote = make_remote(context, app, docker=docker_info.docker)
        app.warn(
            "using auto-detected Docker endpoint: "
            f"{docker_info.endpoint or docker_info.docker.endpoint_label()}"
        )
    cli = dc.resolve_cli(remote, context.devcontainer_cli)
    cli_version = dc.version(remote, cli)

    owner = identity.resolve_owner(
        context, remote, warn=app.warn, cache=app._owner_cache
    )
    state = state_paths(context, remote, owner)
    generated = state.generated_config(context.name, resolved_project.name, digest)
    container_user = _effective_container_user(context, resolved_project, intent)

    rows = docker_mod.list_containers(
        remote,
        owner,
        context_name=context.name,
        project=resolved_project.name,
        all=True,
    )
    old = rows[0] if rows else None
    same_config = bool(
        old
        and old.config_hash == digest
        and (old.workspace or workspace) == workspace
    )
    action = _decide_action(old, same_config, rebuild)

    used = ports.used_ports(remote)
    if old and old.ssh_port is not None:
        used.discard(old.ssh_port)

    if same_config and old is not None:
        plan = _plan_from_existing(context, old)
        if plan is None:
            plan = ports.plan_ssh_port(context, intent, used, warn=app.warn)
    else:
        plan = ports.plan_ssh_port(context, intent, used, warn=app.warn)

    up_feature_ref = user_feature.feature_ref_for_up(workspace, remote.path_module)
    final = merge.inject_baseline(
        intent,
        context,
        resolved_project,
        Runtime(
            owner=owner,
            remote_home=home,
            workspace=workspace,
            authorized_keys_dir=state.owner_dir,
            ssh_port=plan.host_port,
            ssh_run_args=plan.run_args,
        ),
        user_feature_ref=up_feature_ref,
    )
    labels = identity.container_labels(
        context,
        resolved_project,
        owner=owner,
        workspace=workspace,
        container_user=container_user,
        config_hash=digest,
        ssh_port=plan.host_port,
    )

    up_argv = _up_argv(
        cli,
        workspace=workspace,
        config_path=generated,
        labels=labels,
        buildkit=docker_info.docker.buildkit,
        no_cache=no_cache,
    )
    ssh_argv = build_ssh_argv(
        context.ssh, up_argv, docker_env(docker_info.docker)
    )
    if context.mode == "local":
        command_argv = _local_command_argv(up_argv, docker_info.docker)
    else:
        command_argv = ssh_argv

    if dry_run:
        _emit_dry_run(
            app,
            context=context,
            project=resolved_project.name,
            workspace=workspace,
            owner=owner,
            action=action,
            docker_info=docker_info,
            cli=cli,
            cli_version=cli_version,
            digest=digest,
            generated=generated,
            ssh_port=plan.host_port,
            final=final,
            ssh_argv=command_argv,
            devcontainer_path=devcontainer_path,
        )
        return

    if action == "reuse" and old is not None:
        actual_port = docker_mod.container_port(
            remote, old.id, context.ssh.container_port
        )
        if actual_port is None:
            actual_port = old.ssh_port or plan.host_port
        ssh_user = old.container_user
        if not ssh_user or ssh_user == "auto":
            ssh_user = _resolve_ssh_user(remote, old.id, None, container_user)
        _warn_user_mismatch(app, container_user, ssh_user)
        _emit_success(
            app,
            context=context,
            project=resolved_project,
            action=action,
            container_id=old.id,
            image=old.image,
            workspace=_infer_container_workspace(
                devcontainer_cfg, workspace, remote.path_module
            ),
            ssh_port=actual_port,
            ssh_user=ssh_user,
            docker_info=docker_info,
            no_ssh_config=no_ssh_config,
            keep_generated=False,
            generated=generated,
        )
        return

    if action == "rebuild":
        for stale in rows:
            docker_mod.remove_container(remote, stale.id)
        old = None

    keys = read_public_keys(app.runner, context, app.warn)
    remote.write_file(state.authorized_keys, keys, mode=0o644)
    feature_state = None
    if defaults.USER_FEATURE_ID in (intent.get("features") or {}):
        feature_state = user_feature.materialize_user_feature(remote, workspace)
    remote.write_file(
        generated,
        (json.dumps(final, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
        mode=0o600,
    )

    try:
        result, plan = _run_up_with_retries(
            app,
            remote=remote,
            context=context,
            project=resolved_project,
            cli=cli,
            workspace=workspace,
            generated=generated,
            intent=intent,
            final=final,
            plan=plan,
            owner=owner,
            home=home,
            state_dir=state.owner_dir,
            container_user=container_user,
            digest=digest,
            buildkit=docker_info.docker.buildkit,
            no_cache=no_cache,
            allow_retry=not plan.fixed,
            user_feature_ref=up_feature_ref,
        )
    except RemoteCommandError as exc:
        if action in {"create", "rebuild"}:
            _cleanup_failed_container(app, remote, context, resolved_project, owner)
        missing = _missing_remote_user(exc, container_user)
        if missing is not None:
            target = (
                f"remoteUser {missing!r}"
                if missing != "the configured remoteUser"
                else "the configured remoteUser"
            )
            raise ConfigError(
                f"{target} does not exist in the container image (no passwd entry). "
                "devc-remote normally injects the bundled 'user' feature to create it; "
                "check that 'ensureUser' is not disabled, that the project does not "
                "declare common-utils with a different username, and that the "
                "requested 'user' uid/gid/group do not conflict with the image. "
                "Alternatively create the user in the project's Dockerfile "
                "(for example: RUN useradd -m -s /bin/bash test).",
                code="REMOTE_USER_NOT_FOUND",
                context=context.name,
            ) from exc
        app.reporter.info(
            f"generated config kept for troubleshooting: {generated}"
        )
        if feature_state is not None:
            app.reporter.info(
                f"bundled user feature kept for troubleshooting: {feature_state.directory}"
            )
        raise

    if feature_state is not None and not keep_generated:
        try:
            user_feature.cleanup_user_feature(remote, workspace, feature_state)
        except RemoteCommandError as exc:
            app.warn(f"could not clean up bundled user feature: {exc}")

    container_id = str(result.get("containerId") or "")
    if not container_id:
        raise RemoteCommandError("devcontainer up did not return a containerId")

    actual_port = docker_mod.container_port(
        remote, container_id, context.ssh.container_port
    )
    if actual_port is None:
        actual_port = plan.host_port

    ssh_user = _resolve_ssh_user(
        remote, container_id, result.get("remoteUser"), container_user
    )
    _warn_user_mismatch(app, container_user, ssh_user)
    remote_workspace = result.get("remoteWorkspaceFolder") or workspace
    image = _container_image(remote, container_id)

    if not keep_generated:
        try:
            cleanup_generated(remote, generated)
        except RemoteCommandError:
            pass

    _emit_success(
        app,
        context=context,
        project=resolved_project,
        action=action,
        container_id=container_id,
        image=image,
        workspace=remote_workspace,
        ssh_port=actual_port,
        ssh_user=ssh_user,
        docker_info=docker_info,
        no_ssh_config=no_ssh_config,
        keep_generated=keep_generated,
        generated=generated,
    )


def _emit_success(
    app: AppContext,
    *,
    context,
    project,
    action: str,
    container_id: str,
    image: str | None,
    workspace: str,
    ssh_port: int | None,
    ssh_user: str | None,
    docker_info,
    no_ssh_config: bool,
    keep_generated: bool,
    generated: str,
) -> None:
    reporter = app.reporter
    alias = identity.ssh_host_alias(context.name, project.name)
    if not no_ssh_config and ssh_port is not None:
        alias = write_ssh_block(
            app=app,
            context=context,
            project=project,
            ssh_port=ssh_port,
            ssh_user=ssh_user,
        )

    payload: dict[str, Any] = {
        "ok": True,
        "mode": context.mode,
        "action": action,
        "context": context.name,
        "project": project.name,
        "container_id": container_id,
        "image": image,
        "workspace": workspace,
        "ssh_host": alias,
        "ssh_port": ssh_port,
        "ssh_user": ssh_user,
        "zed_url": identity.zed_url(alias, workspace),
    }
    if keep_generated:
        payload["generated_config"] = generated

    if app.json_mode:
        reporter.json(payload)
        return

    docker_label = _docker_label(docker_info)
    if context.mode == "local":
        ssh_detail = (
            f"{alias}  ({context.ssh.bind_address}:{ssh_port}, user={ssh_user})"
            if ssh_port is not None
            else f"{alias}  (dynamic port)"
        )
    else:
        ssh_detail = (
            f"{alias}  ({context.ssh.bind_address}:{ssh_port} via "
            f"{context.ssh.host}, user={ssh_user})"
            if ssh_port is not None
            else f"{alias}  (dynamic port)"
        )
    reporter.out(
        render_kv(
            [
                ("context", context.name),
                ("project", project.name),
                ("action", action),
                ("container", container_id[:12]),
                ("image", image),
                ("workspace", workspace),
                ("docker", docker_label),
                ("ssh", ssh_detail),
                ("zed", "zed " + payload["zed_url"]),
            ]
        )
    )
    if keep_generated:
        reporter.info(f"generated config kept at {generated}")


def _effective_container_user(context, project, intent: dict | None = None) -> str:
    """User devc-remote should use for SSH and the container-user label.

    Explicit ``containerUser`` (context, then project) wins; otherwise a
    ``remoteUser`` coming from the project's devcontainer.json is the effective
    SSH user. ``auto`` means the image/CLI decides (the container then runs as
    the image's default user, so ``docker exec id -un`` is accurate).
    """
    if context.container_user and context.container_user != "auto":
        return context.container_user
    if project.container_user:
        return project.container_user
    if intent:
        remote_user = intent.get("remoteUser")
        if remote_user:
            return str(remote_user)
    return "auto"


def _decide_action(old, same_config: bool, rebuild: bool) -> str:
    if rebuild:
        return "rebuild"
    if old is None:
        return "create"
    if not same_config:
        return "rebuild"
    return "reuse" if old.running else "start"


def _plan_from_existing(context, old) -> ports.PortPlan | None:
    container_port = context.ssh.container_port
    if old.ssh_port is not None:
        return ports.PortPlan(
            host_port=old.ssh_port,
            run_args=[
                "-p",
                f"{context.ssh.bind_address}:{old.ssh_port}:{container_port}",
            ],
            fixed=True,
        )
    if context.port_range is None:
        return ports.PortPlan(
            host_port=None,
            run_args=["-p", f"{context.ssh.bind_address}::{container_port}"],
            fixed=False,
        )
    return None


def _local_command_argv(argv: list[str], docker) -> list[str]:
    env = docker_env(docker)
    if not env:
        return list(argv)
    return ["env", *[f"{key}={value}" for key, value in env.items()], *argv]


def _up_argv(
    cli: str,
    *,
    workspace: str,
    config_path: str,
    labels: dict[str, str],
    buildkit: str,
    no_cache: bool,
) -> list[str]:
    argv = [
        cli,
        "up",
        "--workspace-folder",
        workspace,
        "--override-config",
        config_path,
    ]
    for key, value in labels.items():
        argv += ["--id-label", f"{key}={value}"]
    if buildkit == "never":
        argv += ["--buildkit", "never"]
    if no_cache:
        argv += ["--build-no-cache"]
    return argv


def _run_up_with_retries(
    app: AppContext,
    *,
    remote,
    context,
    project,
    cli: str,
    workspace: str,
    generated: str,
    intent: dict,
    final: dict,
    plan: ports.PortPlan,
    owner: str,
    home: str,
    state_dir: str,
    container_user: str,
    digest: str,
    buildkit: str,
    no_cache: bool,
    allow_retry: bool,
    user_feature_ref: str,
) -> tuple[dict, ports.PortPlan]:
    attempts = 1
    candidates: list[int] = []
    used = ports.used_ports(remote) if allow_retry and context.port_range else set()
    if allow_retry and context.port_range and plan.host_port is None:
        candidates = ports.candidate_ports(context.port_range, used, limit=3)
    elif allow_retry and context.port_range:
        candidates = [
            port
            for port in ports.candidate_ports(context.port_range, used, limit=3)
            if port != plan.host_port
        ]

    current_plan = plan
    current_final = final
    last_error: RemoteCommandError | None = None

    while attempts <= 3:
        labels = identity.container_labels(
            context,
            project,
            owner=owner,
            workspace=workspace,
            container_user=container_user,
            config_hash=digest,
            ssh_port=current_plan.host_port,
        )
        try:
            payload = dc.up(
                remote,
                cli,
                workspace=workspace,
                config_path=generated,
                labels=labels,
                buildkit=buildkit,
                no_cache=no_cache,
            )
            return payload, current_plan
        except RemoteCommandError as exc:
            last_error = exc
            if not _is_port_conflict(exc) or not candidates:
                raise
            next_port = candidates.pop(0)
            app.warn(
                f"port {current_plan.host_port} could not be published; retrying with {next_port}"
            )
            # A failed `devcontainer up` may have left a half-created container
            # behind; remove it so the retry can bind the new port.
            for stale in docker_mod.list_containers(
                remote,
                owner,
                context_name=context.name,
                project=project.name,
                all=True,
            ):
                docker_mod.remove_container(remote, stale.id)
            current_plan = ports.PortPlan(
                host_port=next_port,
                run_args=[
                    "-p",
                    f"{context.ssh.bind_address}:{next_port}:{context.ssh.container_port}",
                ],
                fixed=False,
            )
            current_final = merge.inject_baseline(
                intent,
                context,
                project,
                Runtime(
                    owner=owner,
                    remote_home=home,
                    workspace=workspace,
                    authorized_keys_dir=state_dir,
                    ssh_port=next_port,
                    ssh_run_args=current_plan.run_args,
                ),
                user_feature_ref=user_feature_ref,
            )
            remote.write_file(
                generated,
                (json.dumps(current_final, ensure_ascii=False, indent=2) + "\n").encode(
                    "utf-8"
                ),
                mode=0o600,
            )
            attempts += 1

    if last_error is not None:
        raise last_error
    raise RemoteCommandError("devcontainer up failed after retries")


def _is_port_conflict(error: RemoteCommandError) -> bool:
    text = ((error.stderr or "") + "\n" + (error.stdout or "")).lower()
    return any(
        marker in text
        for marker in (
            "port is already allocated",
            "address already in use",
            "ports are not available",
            "bind for",
            "failed to bind",
        )
    )


def _resolve_ssh_user(remote, container_id: str, cli_user, configured: str) -> str | None:
    if cli_user:
        return str(cli_user)
    if configured and configured != "auto":
        return configured
    result = remote.run(["docker", "exec", container_id, "id", "-un"], timeout=30)
    if result.ok and result.text().strip():
        return result.text().strip()
    return None


def _warn_user_mismatch(app: AppContext, configured: str, actual: str | None) -> None:
    if configured and configured != "auto" and actual and actual != configured:
        app.warn(
            f"configured containerUser {configured!r} differs from the actual "
            f"remoteUser {actual!r}"
        )


_USER_NOT_FOUND_PATTERNS = (
    re.compile(r"unable to find user ([^:\s]+)", re.IGNORECASE),
    re.compile(r"user ([^:\s]+) does not exist", re.IGNORECASE),
)


def _missing_remote_user(
    error: RemoteCommandError, configured: str
) -> str | None:
    text = "\n".join(part for part in (error.stderr, error.stdout) if part)
    lowered = text.lower()
    if (
        "no matching entries in passwd file" not in lowered
        and "unable to find user" not in lowered
    ):
        return None
    for pattern in _USER_NOT_FOUND_PATTERNS:
        match = pattern.search(text)
        if match:
            return match.group(1)
    if configured and configured != "auto":
        return configured
    return "the configured remoteUser"


def _cleanup_failed_container(
    app: AppContext,
    remote,
    context,
    project,
    owner: str,
) -> None:
    """Remove a half-created container so the next `up` cannot reuse it."""
    try:
        rows = docker_mod.list_containers(
            remote,
            owner,
            context_name=context.name,
            project=project.name,
            all=True,
        )
    except Exception as exc:  # best effort
        app.warn(f"could not check for partially created containers: {exc}")
        return
    for row in rows:
        try:
            docker_mod.remove_container(remote, row.id)
            app.warn(
                f"removed partially created container {row.id[:12]} after failed up"
            )
        except Exception as exc:  # best effort
            app.warn(
                f"failed to remove partially created container {row.id[:12]}: {exc}"
            )


def _infer_container_workspace(devcontainer_cfg, workspace: str, path_module) -> str:
    """Best-effort container workspace for the reuse path.

    ``devcontainer up`` returns ``remoteWorkspaceFolder`` only when it actually
    runs. On reuse we must derive it: explicit ``workspaceFolder`` wins, else
    the CLI default ``/workspaces/<basename>``.
    """
    if isinstance(devcontainer_cfg, dict):
        configured = devcontainer_cfg.get("workspaceFolder")
        if isinstance(configured, str) and configured and "$" not in configured:
            return configured
    base = path_module.basename(workspace.rstrip("/\\")) or "workspace"
    return f"/workspaces/{base}"


def _container_image(remote, container_id: str) -> str | None:
    try:
        detail = docker_mod.inspect_container(remote, container_id)
    except RemoteCommandError:
        return None
    config = detail.get("Config") if isinstance(detail, dict) else None
    if isinstance(config, dict):
        return config.get("Image")
    return None


def _docker_label(docker_info) -> str:
    endpoint = docker_info.endpoint or ""
    rootless = (
        docker_info.rootless
        or docker_info.docker.context == "rootless"
        or "/run/user/" in endpoint
    )
    base = "rootless" if rootless else "rootful"
    if docker_info.endpoint:
        return f"{base} ({docker_info.endpoint})"
    if docker_info.version:
        return f"{base} ({docker_info.version})"
    return base


def _emit_dry_run(
    app: AppContext,
    *,
    context,
    project: str,
    workspace: str,
    owner: str,
    action: str,
    docker_info,
    cli: str,
    cli_version: str,
    digest: str,
    generated: str,
    ssh_port: int | None,
    final: dict,
    ssh_argv: list[str],
    devcontainer_path: str | None,
) -> None:
    payload = {
        "ok": True,
        "dry_run": True,
        "mode": context.mode,
        "action": action,
        "context": context.name,
        "project": project,
        "workspace": workspace,
        "owner": owner,
        "docker": {
            "endpoint": docker_info.endpoint,
            "rootless": docker_info.rootless,
            "version": docker_info.version,
        },
        "devcontainer": {"cli": cli, "version": cli_version},
        "devcontainer_config": devcontainer_path,
        "config_hash": digest,
        "ssh_port": ssh_port,
        "generated_config": generated,
        "config": final,
        "remote_argv": ssh_argv,
    }
    reporter = app.reporter
    if app.json_mode:
        reporter.json(payload)
        return

    import shlex

    pairs = [
        ("context", context.name),
        ("mode", context.mode),
        ("project", project),
        ("workspace", workspace),
        ("owner", owner),
        ("action", action),
        ("docker", _docker_label(docker_info)),
        ("devcontainer", f"{cli} ({cli_version})"),
        ("devcontainer-config", devcontainer_path or "<none>"),
        ("config-hash", digest),
        ("ssh-port", ssh_port if ssh_port is not None else "dynamic"),
        ("generated-config", generated),
    ]
    reporter.out(render_kv(pairs))
    reporter.out("")
    reporter.out("command:")
    reporter.out(shlex.join(ssh_argv))
    reporter.out("")
    reporter.out("config:")
    reporter.out(json.dumps(final, ensure_ascii=False, indent=2, sort_keys=True))
