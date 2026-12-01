"""Load ``settings.json`` and resolve context entries.

Layer order (design §6.6)::

    built-in defaults
      -> settings.json top-level fields (if effective inherit)
      -> context.config file (if set)
      -> inline context entry
"""

from __future__ import annotations

import copy
import re
from pathlib import Path
from typing import Any, Callable

from ..errors import ConfigError, NotFoundError
from . import defaults, jsonc
from .models import (
    BaselineConfig,
    Context,
    ContextEntry,
    DockerConfig,
    Project,
    Settings,
    SshConfig,
    UserOptions,
)

NAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")
USER_NAME_RE = re.compile(r"^[a-z_][a-z0-9_-]*$")

Warn = Callable[[str], None]


def _noop(_: str) -> None:
    return None


def load_settings(
    config_dir: Path,
    *,
    warn: Warn | None = None,
) -> Settings:
    warn = warn or _noop
    path = config_dir / "settings.json"
    if not path.exists():
        raise ConfigError(
            f"settings.json not found in {config_dir}",
            code="SETTINGS_NOT_FOUND",
        )
    raw = jsonc.load_file(path)
    if not isinstance(raw, dict):
        raise ConfigError("settings.json must contain a JSON object", code="SETTINGS_NOT_OBJECT")

    for key in raw:
        if key not in defaults.TOP_LEVEL_KEYS:
            warn(f"unknown top-level settings key: {key}")

    version = _as_int(raw.get("version", 1), "version")
    inherit = _as_bool(raw.get("inherit", defaults.DEFAULT_INHERIT), "inherit")

    contexts_raw = raw.get("contexts")
    if not isinstance(contexts_raw, list):
        raise ConfigError("settings.json: 'contexts' must be an array", code="CONTEXTS_NOT_ARRAY")

    entries: list[ContextEntry] = []
    seen: set[str] = set()
    for index, item in enumerate(contexts_raw):
        if not isinstance(item, dict):
            raise ConfigError(f"contexts[{index}] must be an object")
        entry = _parse_context_entry(item, index=index, warn=warn)
        if entry.name in seen:
            raise ConfigError(f"duplicate context name: {entry.name}", code="DUPLICATE_CONTEXT")
        seen.add(entry.name)
        entries.append(entry)

    shared = {
        key: value
        for key, value in raw.items()
        if key not in {"contexts", "inherit", "version"}
    }
    return Settings(
        version=version,
        inherit=inherit,
        config_dir=config_dir,
        contexts=entries,
        shared=shared,
    )


def _parse_context_entry(item: dict, *, index: int, warn: Warn) -> ContextEntry:
    name = item.get("context")
    if not isinstance(name, str) or not name:
        raise ConfigError(f"contexts[{index}].context must be a non-empty string")
    if not NAME_RE.match(name):
        raise ConfigError(
            f"invalid context name {name!r}: only [A-Za-z0-9._-] is allowed",
            code="INVALID_NAME",
        )
    for key in item:
        if key not in defaults.CONTEXT_KEYS:
            warn(f"unknown key in context {name!r}: {key}")
    config = item.get("config")
    if config is not None and not isinstance(config, str):
        raise ConfigError(f"context {name!r}: 'config' must be a string")
    inherit_raw = item.get("inherit")
    inherit = None if inherit_raw is None else _as_bool(inherit_raw, f"context {name!r}.inherit")
    return ContextEntry(name=name, inherit=inherit, config=config, raw=item)


def resolve_context(settings: Settings, name: str, *, warn: Warn | None = None) -> Context:
    warn = warn or _noop
    entry = next((e for e in settings.contexts if e.name == name), None)
    if entry is None:
        available = ", ".join(e.name for e in settings.contexts) or "<none>"
        raise NotFoundError(
            f"context {name!r} not found (available: {available})",
            code="CONTEXT_NOT_FOUND",
            context=name,
        )

    effective_inherit = entry.inherit if entry.inherit is not None else settings.inherit

    merged: dict[str, Any] = {}
    merged = _merge_layer(merged, defaults.BUILTIN_DEFAULTS)
    if effective_inherit:
        merged = _merge_layer(merged, settings.shared)
    if entry.config:
        config_path = _resolve_config_path(settings.config_dir, entry.config)
        file_cfg = jsonc.load_file(config_path)
        if not isinstance(file_cfg, dict):
            raise ConfigError(f"context config {config_path} must contain a JSON object")
        if "context" in file_cfg:
            raise ConfigError(
                f"{config_path}: 'context' is not allowed inside a context config file"
            )
        if "inherit" in file_cfg:
            warn(f"{config_path}: 'inherit' is ignored inside a context config file")
        for key in file_cfg:
            if key not in defaults.CONTEXT_KEYS:
                warn(f"unknown key in {config_path}: {key}")
        merged = _merge_layer(merged, _strip_control(file_cfg))
    merged = _merge_layer(merged, _strip_control(entry.raw))
    return _build_context(name, effective_inherit, merged, warn=warn)


def resolve_context_names(settings: Settings) -> list[str]:
    return [entry.name for entry in settings.contexts]


def _resolve_config_path(config_dir: Path, value: str) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = config_dir / path
    return path


def _strip_control(raw: dict) -> dict:
    return {
        key: value
        for key, value in raw.items()
        if key not in {"context", "config", "inherit"}
    }


def _merge_layer(base: dict, overlay: dict) -> dict:
    """Merge one configuration layer into an accumulated raw dict."""
    result = copy.deepcopy(base)
    for key, value in overlay.items():
        if key in {"ssh", "docker", "devcontainer", "user"}:
            current = result.get(key)
            if not isinstance(current, dict):
                current = {}
            if not isinstance(value, dict):
                raise ConfigError(f"'{key}' must be an object")
            result[key] = {**current, **copy.deepcopy(value)}
        elif key == "features":
            current = result.get("features")
            if not isinstance(current, dict):
                current = {}
            if not isinstance(value, dict):
                raise ConfigError("'features' must be an object")
            new = copy.deepcopy(current)
            for feature_id, opts in value.items():
                if opts is None:
                    opts = {}
                if not isinstance(opts, dict):
                    raise ConfigError(f"feature {feature_id!r} must be an object")
                existing = new.get(feature_id)
                new[feature_id] = {**(existing or {}), **copy.deepcopy(opts)}
            result["features"] = new
        elif key in {"containerEnv", "remoteEnv", "projects"}:
            current = result.get(key)
            if not isinstance(current, dict):
                current = {}
            if not isinstance(value, dict):
                raise ConfigError(f"'{key}' must be an object")
            result[key] = {**copy.deepcopy(current), **copy.deepcopy(value)}
        elif key in {"runArgs", "mounts"}:
            current = result.get(key)
            if not isinstance(current, list):
                current = []
            if not isinstance(value, list):
                raise ConfigError(f"'{key}' must be an array")
            result[key] = [*copy.deepcopy(current), *copy.deepcopy(value)]
        elif key == "postStartCommand":
            current = _as_command_list(result.get(key))
            result[key] = [*current, *_as_command_list(value)]
        else:
            result[key] = copy.deepcopy(value)
    return result


def _build_context(name: str, inherit: bool, merged: dict, *, warn: Warn) -> Context:
    mode = merged.get("mode", defaults.DEFAULT_MODE)
    if not isinstance(mode, str) or mode not in defaults.MODES:
        raise ConfigError(
            f"context {name!r}: mode must be one of {sorted(defaults.MODES)}",
            code="INVALID_MODE",
            context=name,
        )
    ssh = _parse_ssh(merged.get("ssh") or {}, warn=warn)
    docker = _parse_docker(merged.get("docker") or {})
    if docker.context and docker.host:
        raise ConfigError(
            f"context {name!r}: docker.context and docker.host are mutually exclusive",
            code="DOCKER_ENDPOINT_CONFLICT",
            context=name,
        )

    workspace_root = _as_str(
        merged.get("workspaceRoot", defaults.DEFAULT_WORKSPACE_ROOT), "workspaceRoot"
    )
    _validate_remote_path(workspace_root, "workspaceRoot")
    remote_state_dir = _as_str(
        merged.get("remoteStateDir", defaults.DEFAULT_REMOTE_STATE_DIR), "remoteStateDir"
    )
    _validate_remote_path(remote_state_dir, "remoteStateDir")

    owner = merged.get("owner")
    if owner is not None and not isinstance(owner, str):
        raise ConfigError("'owner' must be a string")

    container_user = _as_str(
        merged.get("containerUser", defaults.DEFAULT_CONTAINER_USER), "containerUser"
    )
    ensure_user = _as_bool(
        merged.get("ensureUser", defaults.DEFAULT_ENSURE_USER), "ensureUser"
    )
    ensure_git = _as_bool(
        merged.get("ensureGit", defaults.DEFAULT_ENSURE_GIT), "ensureGit"
    )
    user = _parse_user_options(merged.get("user") or {}, field="user", warn=warn)

    port_range = _parse_port_range_override(merged, ssh, name=name)

    devcontainer_raw = merged.get("devcontainer") or {}
    if not isinstance(devcontainer_raw, dict):
        raise ConfigError("'devcontainer' must be an object")
    for key in devcontainer_raw:
        if key not in defaults.DEVCONTAINER_KEYS:
            warn(f"unknown key in context {name!r} devcontainer: {key}")
    devcontainer_cli = devcontainer_raw.get("cli")
    if devcontainer_cli is not None and not isinstance(devcontainer_cli, str):
        raise ConfigError("devcontainer.cli must be a string")

    projects_raw = merged.get("projects") or {}
    if not isinstance(projects_raw, dict):
        raise ConfigError("'projects' must be an object")
    projects = {
        project_name: _parse_project(project_name, value, workspace_root, warn=warn)
        for project_name, value in projects_raw.items()
    }

    baseline = _parse_baseline(merged)
    return Context(
        name=name,
        inherit=inherit,
        ssh=ssh,
        docker=docker,
        workspace_root=workspace_root,
        owner=owner,
        container_user=container_user,
        port_range=port_range,
        remote_state_dir=remote_state_dir,
        devcontainer_cli=devcontainer_cli,
        projects=projects,
        baseline=baseline,
        mode=mode,
        ensure_user=ensure_user,
        ensure_git=ensure_git,
        user=user,
    )


def _parse_ssh(raw: dict, *, warn: Warn) -> SshConfig:
    if not isinstance(raw, dict):
        raise ConfigError("'ssh' must be an object")
    for key in raw:
        if key not in defaults.SSH_KEYS:
            warn(f"unknown ssh key: {key}")
    host = raw.get("host")
    if host is not None and not isinstance(host, str):
        raise ConfigError("ssh.host must be a string")
    user = raw.get("user")
    if user is not None and not isinstance(user, str):
        raise ConfigError("ssh.user must be a string")
    port = _as_int(raw.get("port", defaults.DEFAULT_SSH_PORT), "ssh.port")
    if not 1 <= port <= 65535:
        raise ConfigError("ssh.port must be in 1..65535")
    container_port = _as_int(
        raw.get("containerPort", defaults.DEFAULT_CONTAINER_PORT), "ssh.containerPort"
    )
    bind_address = _as_str(
        raw.get("bindAddress", defaults.DEFAULT_BIND_ADDRESS), "ssh.bindAddress"
    )
    port_range = _parse_port_range(
        raw.get("portRange", list(defaults.DEFAULT_PORT_RANGE)),
        "ssh.portRange",
        allow_none=True,
    )
    forward_agent = _as_bool(raw.get("forwardAgent", True), "ssh.forwardAgent")
    client_path = raw.get("clientPath")
    add_path = raw.get("addPath")
    for field_name, value in (("clientPath", client_path), ("addPath", add_path)):
        if value is not None and not isinstance(value, str):
            raise ConfigError(f"ssh.{field_name} must be a string")
    return SshConfig(
        host=host or defaults.DEFAULT_SSH_HOST,
        user=user,
        port=port,
        container_port=container_port,
        bind_address=bind_address,
        port_range=port_range,
        forward_agent=forward_agent,
        client_path=client_path,
        add_path=add_path,
    )


def _parse_docker(raw: dict) -> DockerConfig:
    if not isinstance(raw, dict):
        raise ConfigError("'docker' must be an object")
    context = raw.get("context")
    host = raw.get("host")
    if context is not None and not isinstance(context, str):
        raise ConfigError("docker.context must be a string")
    if host is not None and not isinstance(host, str):
        raise ConfigError("docker.host must be a string")
    buildkit = _as_str(raw.get("buildkit", defaults.DEFAULT_BUILDKIT), "docker.buildkit")
    if buildkit not in {"auto", "never"}:
        raise ConfigError("docker.buildkit must be 'auto' or 'never'")
    return DockerConfig(context=context or None, host=host or None, buildkit=buildkit)


def _parse_port_range_override(merged: dict, ssh: SshConfig, *, name: str) -> tuple[int, int] | None:
    """Context-level ``portRange`` wins over ``ssh.portRange``."""
    if "portRange" in merged:
        return _parse_port_range(
            merged["portRange"], f"context {name!r}.portRange", allow_none=True
        )
    return ssh.port_range


def _parse_port_range(value: Any, field: str, *, allow_none: bool) -> tuple[int, int] | None:
    if value is None:
        if allow_none:
            return None
        raise ConfigError(f"{field} must not be null")
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise ConfigError(f"{field} must be [start, end]")
    start = _as_int(value[0], f"{field}[0]")
    end = _as_int(value[1], f"{field}[1]")
    if not (1 <= start <= end <= 65535):
        raise ConfigError(f"{field} must satisfy 1 <= start <= end <= 65535")
    return (start, end)


def _parse_project(name: str, value: Any, workspace_root: str, *, warn: Warn) -> Project:
    if not isinstance(name, str) or not NAME_RE.match(name):
        raise ConfigError(f"invalid project name {name!r}: only [A-Za-z0-9._-] is allowed")
    if isinstance(value, str):
        return Project(name=name, path=value)
    if not isinstance(value, dict):
        raise ConfigError(f"project {name!r} must be a string path or an object")
    for key in value:
        if key not in defaults.PROJECT_KEYS:
            warn(f"unknown key in project {name!r}: {key}")
    path = value.get("path")
    if path is None:
        path = _join_posix(workspace_root, name)
    if not isinstance(path, str) or not path:
        raise ConfigError(f"project {name!r}: 'path' must be a non-empty string")
    config = value.get("config")
    if config is not None and not isinstance(config, str):
        raise ConfigError(f"project {name!r}: 'config' must be a string")
    container_user = value.get("containerUser")
    if container_user is not None and not isinstance(container_user, str):
        raise ConfigError(f"project {name!r}: 'containerUser' must be a string")
    ensure_user = value.get("ensureUser")
    if ensure_user is not None:
        ensure_user = _as_bool(ensure_user, f"project {name!r}.ensureUser")
    ensure_git = value.get("ensureGit")
    if ensure_git is not None:
        ensure_git = _as_bool(ensure_git, f"project {name!r}.ensureGit")
    user_raw = value.get("user")
    user = (
        _parse_user_options(user_raw, field=f"project {name!r}.user", warn=warn)
        if user_raw is not None
        else None
    )
    image = value.get("image")
    if image is not None and not isinstance(image, str):
        raise ConfigError(f"project {name!r}: 'image' must be a string")
    return Project(
        name=name,
        path=path,
        config=config,
        container_user=container_user,
        ensure_user=ensure_user,
        ensure_git=ensure_git,
        user=user,
        image=image,
        baseline=_parse_baseline(value),
    )


def _parse_user_options(raw: dict, *, field: str, warn: Warn) -> UserOptions:
    if not isinstance(raw, dict):
        raise ConfigError(f"'{field}' must be an object")
    for key in raw:
        if key not in defaults.USER_KEYS:
            warn(f"unknown key in {field}: {key}")

    username = raw.get("username")
    if username == "auto":
        username = None
    elif username is not None and (
        not isinstance(username, str) or not USER_NAME_RE.match(username)
    ):
        raise ConfigError(
            f"{field}.username must match [a-z_][a-z0-9_-]*: {username!r}"
        )

    group = raw.get("group")
    if group is not None and (
        not isinstance(group, str) or not USER_NAME_RE.match(group)
    ):
        raise ConfigError(
            f"{field}.group must match [a-z_][a-z0-9_-]*: {group!r}"
        )

    shell = raw.get("shell")
    if shell is not None and (not isinstance(shell, str) or not shell):
        raise ConfigError(f"{field}.shell must be a non-empty string")

    return UserOptions(
        username=username,
        uid=_parse_user_id(raw.get("uid"), f"{field}.uid"),
        gid=_parse_user_id(raw.get("gid"), f"{field}.gid"),
        group=group,
        shell=shell,
    )


def _parse_user_id(value: Any, field: str) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ConfigError(f"{field} must be 'auto' or a positive integer")
    if isinstance(value, int):
        if value <= 0:
            raise ConfigError(f"{field} must be greater than 0")
        return str(value)
    if isinstance(value, str):
        if value == "auto":
            return value
        if value.isdigit() and int(value) > 0:
            return value
    raise ConfigError(f"{field} must be 'auto' or a positive integer")


def _parse_baseline(raw: dict) -> BaselineConfig:
    features_raw = raw.get("features") or {}
    if not isinstance(features_raw, dict):
        raise ConfigError("'features' must be an object")
    features: dict[str, dict] = {}
    for feature_id, opts in features_raw.items():
        if opts is None:
            opts = {}
        if not isinstance(opts, dict):
            raise ConfigError(f"feature {feature_id!r} must be an object")
        features[str(feature_id)] = dict(opts)

    image = raw.get("image")
    if image is not None and not isinstance(image, str):
        raise ConfigError("'image' must be a string")

    return BaselineConfig(
        features=features,
        run_args=_as_str_list(raw.get("runArgs"), "runArgs"),
        mounts=_as_str_list(raw.get("mounts"), "mounts"),
        post_start=_as_command_list(raw.get("postStartCommand")),
        container_env=_as_env_dict(raw.get("containerEnv"), "containerEnv"),
        remote_env=_as_env_dict(raw.get("remoteEnv"), "remoteEnv"),
        image=image,
    )


def _as_command_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple)):
        result: list[str] = []
        for item in value:
            if not isinstance(item, str):
                raise ConfigError("postStartCommand entries must be strings")
            result.append(item)
        return result
    raise ConfigError("postStartCommand must be a string or an array of strings")


def _as_str_list(value: Any, field: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, (list, tuple)):
        raise ConfigError(f"{field} must be an array of strings")
    result = []
    for item in value:
        if not isinstance(item, str):
            raise ConfigError(f"{field} entries must be strings")
        result.append(item)
    return result


def _as_env_dict(value: Any, field: str) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ConfigError(f"{field} must be an object")
    return {str(key): str(val) for key, val in value.items()}


def _as_int(value: Any, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{field} must be an integer")
    return value


def _as_bool(value: Any, field: str) -> bool:
    if not isinstance(value, bool):
        raise ConfigError(f"{field} must be a boolean")
    return value


def _as_str(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value:
        raise ConfigError(f"{field} must be a non-empty string")
    return value


def _validate_remote_path(value: str, field: str) -> None:
    if not (value.startswith("/") or value.startswith("~")):
        raise ConfigError(f"{field} must be absolute or start with '~': {value!r}")


def _join_posix(base: str, name: str) -> str:
    if base.endswith("/"):
        return base + name
    return f"{base}/{name}"
