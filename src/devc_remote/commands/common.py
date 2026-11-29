"""Shared command helpers."""

from __future__ import annotations

import os
import posixpath
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import click

from ..config import jsonc, paths
from ..config.loader import load_settings, resolve_context
from ..config.models import Context, Project, Settings
from ..errors import ConfigError, NotFoundError, PrerequisiteError, RemoteCommandError
from ..output import Reporter
from ..runtime import identity, ssh_config
from ..runtime.remote_fs import Remote
from ..runtime.runner import CommandRunner
from ..runtime.ssh import SshExecutor, resolve_ssh_add


@dataclass
class AppContext:
    config_dir: Path | None = None
    context_name: str | None = None
    json_mode: bool = False
    verbose: int = 0
    no_color: bool = False
    timeout: float | None = None
    runner: CommandRunner | None = None
    report: Reporter | None = None
    _settings: Settings | None = None
    _owner_cache: dict[str, str] = field(default_factory=dict)

    @property
    def reporter(self) -> Reporter:
        if self.report is None:
            self.report = Reporter(json_mode=self.json_mode, verbose=self.verbose)
        return self.report

    def warn(self, message: str) -> None:
        self.reporter.warn(message)

    def active_config_dir(self) -> Path:
        return paths.config_dir(self.config_dir)

    def settings(self) -> Settings:
        if self._settings is None:
            self._settings = load_settings(self.active_config_dir(), warn=self.warn)
        return self._settings


def apply_local_options(
    app: AppContext,
    *,
    context_name: str | None,
    json_mode: bool | None,
    verbose: int,
    no_color: bool | None,
    config_dir: str | None,
    timeout: float | None,
) -> None:
    if context_name is not None:
        app.context_name = context_name
    if json_mode is not None:
        app.json_mode = json_mode
    if verbose:
        app.verbose += verbose
    if no_color is not None:
        app.no_color = no_color
    if config_dir is not None:
        app.config_dir = Path(config_dir).expanduser()
    if timeout is not None:
        app.timeout = timeout
    app.report = Reporter(json_mode=app.json_mode, verbose=app.verbose, no_color=app.no_color)


def common_options(func: Callable) -> Callable:
    func = click.option(
        "--context",
        "-c",
        "context_name",
        default=None,
        help="Context name (default: first configured context).",
        shell_complete=complete_contexts,
    )(func)
    func = click.option(
        "--json", "json_mode", is_flag=True, default=None, help="Emit JSON."
    )(func)
    func = click.option(
        "--verbose", "-v", count=True, default=0, help="Print underlying commands."
    )(func)
    func = click.option(
        "--no-color", "no_color", is_flag=True, default=None, help="Disable color."
    )(func)
    func = click.option(
        "--config-dir",
        "config_dir",
        type=click.Path(file_okay=False),
        default=None,
        help="Override the configuration directory.",
    )(func)
    func = click.option(
        "--timeout", type=float, default=None, help="SSH command timeout in seconds."
    )(func)
    return func


def complete_contexts(ctx: click.Context, param: click.Parameter, incomplete: str) -> list[str]:
    config_dir = _completion_config_dir(ctx)
    try:
        settings = load_settings(config_dir)
    except Exception:
        return []
    return [
        entry.name for entry in settings.contexts if entry.name.startswith(incomplete)
    ]


def complete_projects(ctx: click.Context, param: click.Parameter, incomplete: str) -> list[str]:
    config_dir = _completion_config_dir(ctx)
    context_name = ctx.params.get("context_name") or ctx.params.get("context")
    if context_name is None:
        context_name = os.environ.get("DEVC_REMOTE_CONTEXT")
    try:
        settings = load_settings(config_dir)
        if context_name is None:
            if not settings.contexts:
                return []
            context_name = settings.contexts[0].name
        context = resolve_context(settings, context_name)
    except Exception:
        return []
    names = list(context.projects)
    return [name for name in names if name.startswith(incomplete)]


def _completion_config_dir(ctx: click.Context) -> Path:
    value = ctx.params.get("config_dir")
    if not value:
        root = ctx.find_root()
        if root.obj is not None and isinstance(root.obj, AppContext):
            return root.obj.active_config_dir()
    return paths.config_dir(value)


def select_context(app: AppContext, name: str | None = None) -> Context:
    settings = app.settings()
    chosen = name or app.context_name or os.environ.get("DEVC_REMOTE_CONTEXT")
    if not chosen:
        if not settings.contexts:
            raise ConfigError("settings.json contains no contexts")
        chosen = settings.contexts[0].name
    return resolve_context(settings, chosen, warn=app.warn)


def resolve_project(context: Context, name: str | None, path: str | None) -> Project:
    path_module = _path_module(context)
    if path:
        project_name = name or _basename(path, path_module)
        if not identity.is_valid_name(project_name):
            raise ConfigError(
                f"invalid project name {project_name!r} derived from --path; pass PROJECT explicitly",
                code="INVALID_NAME",
            )
        return Project(name=project_name, path=path)
    if name and name in context.projects:
        return context.projects[name]
    if name:
        if not identity.is_valid_name(name):
            raise ConfigError(
                f"invalid project name {name!r}: only [A-Za-z0-9._-] is allowed",
                code="INVALID_NAME",
            )
        if context.workspace_root:
            return Project(
                name=name, path=_join_path(path_module, context.workspace_root, name)
            )
    if not name and len(context.projects) == 1:
        return next(iter(context.projects.values()))
    raise NotFoundError(
        "project not specified and the context does not have exactly one project",
        code="PROJECT_NOT_FOUND",
        context=context.name,
    )


def make_remote(context: Context, app: AppContext, docker=None) -> Remote:
    from ..runtime.local import LocalExecutor
    from ..runtime.runner import SubprocessRunner

    if app.runner is None:  # pragma: no cover - CLI always sets this
        app.runner = SubprocessRunner()

    docker_cfg = docker or context.docker
    timeout = app.timeout if app.timeout is not None else 30
    if context.mode == "local":
        executor = LocalExecutor(docker_cfg, app.runner, default_timeout=timeout)
    else:
        executor = SshExecutor(context.ssh, docker_cfg, app.runner, default_timeout=timeout)
    return Remote(executor)


def _path_module(context: Context):
    return os.path if context.mode == "local" else posixpath


def _is_home_relative(path: str) -> bool:
    return path == "~" or path.startswith(("~/", "~\\"))


def resolve_workspace(remote: Remote, context: Context, project: Project) -> str:
    path_module = remote.path_module
    path = project.path
    if path == "~":
        return remote.home()
    if _is_home_relative(path):
        return path_module.normpath(path_module.join(remote.home(), path[2:]))
    if path_module.isabs(path):
        return path_module.normpath(path)

    root = context.workspace_root
    if root == "~":
        root = remote.home()
    elif _is_home_relative(root):
        root = path_module.join(remote.home(), root[2:])
    return path_module.normpath(path_module.join(root, path))


def discover_project_config(
    remote: Remote, workspace: str, hint: str | None
) -> tuple[str | None, dict | None]:
    path_module = remote.path_module
    candidates: list[str]
    if hint:
        path = hint
        if not path_module.isabs(path) and not path.startswith("~"):
            path = path_module.join(workspace, path)
        candidates = [remote.expand_path(path)]
    else:
        candidates = [
            path_module.join(workspace, ".devcontainer", "devcontainer.json"),
            path_module.join(workspace, ".devcontainer.json"),
        ]

    for candidate in candidates:
        if remote.is_file(candidate):
            raw = remote.read_file(candidate)
            try:
                data = jsonc.loads(raw.decode("utf-8-sig"), source=candidate)
            except UnicodeDecodeError as exc:
                raise ConfigError(f"{candidate} is not valid UTF-8: {exc}") from exc
            if not isinstance(data, dict):
                raise ConfigError(f"{candidate} must contain a JSON object")
            return candidate, data

    if hint:
        raise ConfigError(f"project devcontainer config not found: {candidates[0]}")
    return None, None


@dataclass(frozen=True)
class StatePaths:
    state_dir: str
    owner_dir: str
    authorized_keys: str
    tmp_dir: str
    path_module: Any = posixpath

    def generated_config(self, context_name: str, project_name: str, digest: str) -> str:
        return self.path_module.join(
            self.tmp_dir, f"{context_name}-{project_name}-{digest}.json"
        )


def state_paths(context: Context, remote: Remote, owner: str) -> StatePaths:
    path_module = remote.path_module
    state_dir = remote.expand_path(context.remote_state_dir)
    owner_dir = path_module.join(state_dir, owner)
    return StatePaths(
        state_dir=state_dir,
        owner_dir=owner_dir,
        authorized_keys=path_module.join(owner_dir, "authorized_keys"),
        tmp_dir=path_module.join(state_dir, "tmp", owner),
        path_module=path_module,
    )


def read_public_keys(runner: CommandRunner, context: Context, warn: Callable[[str], None]) -> bytes:
    add = resolve_ssh_add(context.ssh)
    result = runner.run([add, "-L"], timeout=10)
    lines: list[str] = []
    if result.ok:
        lines = [
            line.strip()
            for line in result.text().splitlines()
            if line.strip() and _looks_like_public_key(line)
        ]
    if not lines:
        ssh_dir = paths.ssh_dir()
        for pub in sorted(ssh_dir.glob("*.pub")):
            try:
                text = pub.read_text("utf-8", "replace").strip()
            except OSError:
                continue
            if _looks_like_public_key(text):
                lines.append(text)
    deduped: list[str] = []
    seen: set[str] = set()
    for line in lines:
        if line in seen:
            continue
        seen.add(line)
        deduped.append(line)
    if not deduped:
        raise PrerequisiteError(
            "no public key found: add one to ssh-agent (`ssh-add`) or create ~/.ssh/*.pub. "
            "devc-remote never uploads private keys.",
            code="NO_PUBLIC_KEY",
        )
    return ("\n".join(deduped) + "\n").encode("utf-8")


def _looks_like_public_key(line: str) -> bool:
    stripped = line.strip()
    return stripped.startswith(("ssh-", "ecdsa-", "sk-ssh-", "sk-ecdsa-"))


def ssh_paths() -> tuple[Path, Path, Path]:
    return (
        paths.main_ssh_config_path(),
        paths.generated_ssh_config_path(),
        paths.known_hosts_path(),
    )


def write_ssh_block(
    *,
    app: AppContext,
    context: Context,
    project: Project,
    ssh_port: int,
    ssh_user: str | None,
) -> str:
    main_config, generated_config, known_hosts = ssh_paths()
    alias = identity.ssh_host_alias(context.name, project.name)
    key = ssh_config.block_key(context.name, project.name)
    from ..runtime.ssh import proxy_jump_target

    proxy_jump = None if context.mode == "local" else proxy_jump_target(context.ssh)
    ssh_config.apply_project_block(
        key=key,
        alias=alias,
        hostname=context.ssh.bind_address,
        port=ssh_port,
        user=ssh_user,
        proxy_jump=proxy_jump,
        forward_agent=context.ssh.forward_agent,
        main_config=main_config,
        generated_config=generated_config,
        known_hosts=known_hosts,
        runner=app.runner,
    )
    return alias


def cleanup_generated(remote: Remote, generated: str) -> None:
    """Remove the generated config and the CLI's adjacent feature lock file."""
    remote.remove_file(generated)
    lock = remote.path_module.join(
        remote.path_module.dirname(generated), "devcontainer-lock.json"
    )
    try:
        remote.remove_file(lock)
    except RemoteCommandError:
        pass


def remove_ssh_block(
    context: Context,
    project_name: str,
    known_host: str,
    port: int | None,
    *,
    runner: CommandRunner | None = None,
) -> bool:
    _main_config, generated_config, known_hosts = ssh_paths()
    key = ssh_config.block_key(context.name, project_name)
    removed = ssh_config.remove_block(generated_config, key=key)
    if port is not None:
        ssh_config.cleanup_known_hosts(
            known_hosts, host=known_host, port=port, runner=runner
        )
    return removed


def _basename(path: str, path_module) -> str:
    cleaned = path.rstrip("/\\")
    return path_module.basename(cleaned) or "project"


def _join_path(path_module, base: str, name: str) -> str:
    if base.endswith(("/", "\\")):
        return base + name
    return path_module.join(base, name)
