"""Merge project configuration with devc-remote's baseline.

``devcontainer up --override-config`` replaces the whole project config, so we
must produce a complete configuration ourselves. To keep the config hash stable
we build it in two stages:

1. ``build_intent()``: user/context/project intent, without any dynamic host
   port. The hash is computed from this.
2. ``inject_baseline()``: add sshd, the authorized_keys mount, postStart, and
   the concrete ``-p`` mapping.

See design §8.
"""

from __future__ import annotations

import copy
import hashlib
import json
import posixpath
import re
import shlex
from typing import Any, Iterable

from ..errors import ConfigError
from . import defaults
from .models import Context, Project, Runtime

_CONTROL = {"context", "config", "inherit"}

#: Conservative lower-case user names ``useradd`` can create.
_USER_NAME_RE = re.compile(r"^[a-z_][a-z0-9_-]*$")


def ensure_user_enabled(context: Context, project: Project) -> bool:
    """Project-level ``ensureUser`` overrides the context/top-level value."""
    if project.ensure_user is not None:
        return project.ensure_user
    return context.ensure_user


def ensure_git_enabled(context: Context, project: Project) -> bool:
    """Project-level ``ensureGit`` overrides the context/top-level value."""
    if project.ensure_git is not None:
        return project.ensure_git
    return context.ensure_git


def needs_user_creation(remote_user: str) -> bool:
    """Whether the bundled ``user`` feature should create ``remote_user``.

    ``root`` always exists, ``auto`` is not a user name, and names that
    ``useradd`` cannot safely create (numeric IDs, placeholders, upper-case
    names) are left to the image.
    """
    return remote_user not in {"root", "auto"} and bool(
        _USER_NAME_RE.match(remote_user)
    )


def project_manages_user(features: dict) -> bool:
    """Whether project/context features already manage user creation."""
    for feature_id in features:
        if feature_id == defaults.USER_FEATURE_ID or "common-utils" in feature_id:
            return True
    return False


def effective_user_options(context: Context, project: Project) -> dict[str, str]:
    """Merge context and project ``user`` options (project wins per field)."""
    merged: dict[str, str] = {}
    for options in (context.user, project.user):
        if options is None:
            continue
        for key in defaults.USER_KEYS:
            value = getattr(options, key)
            if value is not None:
                merged[key] = str(value)
    return merged


def user_feature_options(
    context: Context, project: Project, username: str
) -> dict[str, str]:
    options = {"username": username}
    merged = effective_user_options(context, project)
    mapping = {
        "uid": "user_uid",
        "gid": "user_gid",
        "group": "user_group",
        "shell": "user_shell",
    }
    for key, feature_key in mapping.items():
        value = merged.get(key)
        if value:
            options[feature_key] = value
    return options


def _has_explicit_numeric_id(context: Context, project: Project) -> bool:
    merged = effective_user_options(context, project)
    return any(
        merged.get(key) not in (None, "auto") for key in ("uid", "gid")
    )


# ---------------------------------------------------------------------------
# Intent
# ---------------------------------------------------------------------------


def build_intent(
    context: Context,
    project: Project,
    devcontainer: dict | None,
) -> dict:
    """Merge context/project/user intent into a devcontainer.json dict."""
    project_cfg = copy.deepcopy(devcontainer) if devcontainer else {}
    if not isinstance(project_cfg, dict):
        raise ConfigError("project devcontainer.json must contain a JSON object")

    intent: dict[str, Any] = project_cfg

    raw_devcontainer_run_args = _string_list(
        project_cfg.get("runArgs"), "runArgs"
    )
    raw_devcontainer_mounts = _string_list(project_cfg.get("mounts"), "mounts")

    run_args = _dedupe_run_args(
        [
            *context.baseline.run_args,
            *project.baseline.run_args,
            *raw_devcontainer_run_args,
        ]
    )
    if run_args:
        intent["runArgs"] = run_args
    elif "runArgs" in intent:
        intent["runArgs"] = []

    mounts = _dedupe_mounts(
        [
            *context.baseline.mounts,
            *project.baseline.mounts,
            *raw_devcontainer_mounts,
        ]
    )
    if mounts:
        intent["mounts"] = mounts
    elif "mounts" in intent:
        intent["mounts"] = []

    devcontainer_post_start = _normalize_devcontainer_lifecycle(
        project_cfg.get("postStartCommand"), "postStartCommand"
    )
    post_start = _dedupe(
        [
            *context.baseline.post_start,
            *project.baseline.post_start,
            *([devcontainer_post_start] if devcontainer_post_start else []),
        ]
    )
    if post_start:
        intent["postStartCommand"] = post_start
    elif "postStartCommand" in intent:
        intent["postStartCommand"] = []

    features: dict[str, dict] = {}
    project_features = project_cfg.get("features") or {}
    if not isinstance(project_features, dict):
        raise ConfigError("'features' must be an object")
    for source in (
        project_features,
        project.baseline.features,
        context.baseline.features,
    ):
        if not isinstance(source, dict):
            raise ConfigError("'features' must be an object")
        for feature_id, options in source.items():
            if options is None:
                options = {}
            if not isinstance(options, dict):
                raise ConfigError(f"feature {feature_id!r} must be an object")
            features[str(feature_id)] = {**(features.get(str(feature_id)) or {}), **options}

    if ensure_git_enabled(context, project):
        existing_git = features.get(defaults.GIT_FEATURE_ID) or {}
        features[defaults.GIT_FEATURE_ID] = {
            **defaults.GIT_FEATURE_OPTIONS,
            **existing_git,
        }
    if features:
        intent["features"] = features

    for env_key in ("containerEnv", "remoteEnv"):
        merged_env: dict[str, str] = {}
        for source in (
            project_cfg.get(env_key) or {},
            project.baseline.container_env if env_key == "containerEnv" else project.baseline.remote_env,
            context.baseline.container_env if env_key == "containerEnv" else context.baseline.remote_env,
        ):
            if source:
                merged_env.update({str(k): str(v) for k, v in source.items()})
        if merged_env:
            intent[env_key] = merged_env
        elif env_key in intent:
            intent[env_key] = {}

    # remoteUser precedence: explicit context.containerUser > project entry >
    # user.username > devcontainer.remoteUser.
    user_options = effective_user_options(context, project)
    user_name = user_options.get("username")
    remote_user: str | None = None
    if context.container_user and context.container_user != "auto":
        remote_user = context.container_user
    elif project.container_user:
        remote_user = project.container_user
    elif user_name:
        remote_user = user_name
    elif intent.get("remoteUser"):
        remote_user = str(intent["remoteUser"])
    if remote_user:
        intent["remoteUser"] = remote_user
    else:
        intent.pop("remoteUser", None)

    # Ensure the effective user exists in the image. The bundled user feature
    # creates the user (with a home directory) when missing and is idempotent
    # for existing users. An explicitly configured common-utils (or the bundled
    # feature itself) wins. Injection happens before hashing so the hash
    # reflects the decision.
    if (
        remote_user
        and ensure_user_enabled(context, project)
        and needs_user_creation(remote_user)
        and not project_manages_user(features)
    ):
        features[defaults.USER_FEATURE_ID] = user_feature_options(
            context, project, remote_user
        )
        if _has_explicit_numeric_id(context, project):
            intent.setdefault("updateRemoteUserUID", False)

    if features:
        intent["features"] = features

    # image / build: project config wins, then context/project fallback image.
    has_build = bool(intent.get("build")) or bool(intent.get("dockerFile"))
    if not intent.get("image") and not has_build:
        fallback = project.image or context.baseline.image
        if fallback:
            intent["image"] = fallback
    return intent


def validate_supported(intent: dict, context: Context) -> None:
    if "dockerComposeFile" in intent:
        raise ConfigError(
            "compose projects are not supported in this version; "
            "use a Dockerfile/image based devcontainer, or run devcontainer directly",
            code="COMPOSE_UNSUPPORTED",
            context=context.name,
        )

    if intent.get("networkMode") == "host":
        raise ConfigError(
            "networkMode=host is not supported because devc-remote publishes an SSH port",
            code="NETWORK_MODE_UNSUPPORTED",
            context=context.name,
        )

    run_args = [str(x) for x in intent.get("runArgs") or []]
    for index, arg in enumerate(run_args):
        if arg in {"--network=host", "--net=host"}:
            raise ConfigError(
                "runArgs --network=host is not supported (conflicts with SSH port publication)",
                code="NETWORK_MODE_UNSUPPORTED",
                context=context.name,
            )
        if arg in {"--network", "--net"} and index + 1 < len(run_args) and run_args[index + 1] == "host":
            raise ConfigError(
                "runArgs --network host is not supported (conflicts with SSH port publication)",
                code="NETWORK_MODE_UNSUPPORTED",
                context=context.name,
            )

    if context.ssh.container_port != defaults.DEFAULT_CONTAINER_PORT:
        raise ConfigError(
            "ssh.containerPort must be 2222: the built-in sshd feature always listens on 2222",
            code="CONTAINER_PORT_UNSUPPORTED",
            context=context.name,
        )

    for mount in intent.get("mounts") or []:
        target = mount_target(mount)
        if target and any(
            target == prefix or target.startswith(prefix + "/")
            for prefix in defaults.RESERVED_MOUNT_PREFIXES
        ):
            raise ConfigError(
                f"mount target {target!r} is reserved for devc-remote "
                f"({defaults.STATE_MOUNT_TARGET})",
                code="RESERVED_MOUNT",
                context=context.name,
            )


# ---------------------------------------------------------------------------
# Hash
# ---------------------------------------------------------------------------


def config_hash(intent: dict, context: Context, project: Project) -> str:
    payload = {
        "version": defaults.BASELINE_VERSION,
        "context": context.name,
        "project": project.name,
        "config": strip_dynamic_port(
            intent, container_port=context.ssh.container_port
        ),
        "runtime": {
            "containerPort": context.ssh.container_port,
            "bindAddress": context.ssh.bind_address,
            "portRange": list(context.port_range) if context.port_range else None,
            "forwardAgent": context.ssh.forward_agent,
        },
    }
    features = intent.get("features")
    if isinstance(features, dict) and defaults.USER_FEATURE_ID in features:
        payload["userFeatureVersion"] = defaults.USER_FEATURE_VERSION
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]


def strip_dynamic_port(intent: dict, *, container_port: int = 2222) -> dict:
    """Remove dynamic host ports from runArgs before hashing.

    A publish mapping whose container port is ``container_port`` becomes the
    literal ``<dynamic-port>``. Other mappings are user intent and are kept.
    """
    result = copy.deepcopy(intent)
    run_args = result.get("runArgs")
    if not isinstance(run_args, list):
        return result

    stripped: list[str] = []
    index = 0
    target = str(container_port)
    while index < len(run_args):
        arg = run_args[index]
        if isinstance(arg, str) and arg in {"-p", "--publish"}:
            if index + 1 < len(run_args):
                value = str(run_args[index + 1])
                stripped.append(arg)
                stripped.append(
                    "<dynamic-port>" if _publishes_container_port(value, target) else value
                )
                index += 2
                continue
        if isinstance(arg, str) and (arg.startswith("--publish=") or arg.startswith("-p=")):
            _, _, value = arg.partition("=")
            if _publishes_container_port(value, target):
                stripped.append("<dynamic-port>")
            else:
                stripped.append(arg)
            index += 1
            continue
        stripped.append(arg)
        index += 1

    result["runArgs"] = stripped
    return result


def _publishes_container_port(spec: str, container_port: str) -> bool:
    value = spec.split("/", 1)[0]
    if ":" not in value:
        return value == container_port
    parts = value.rsplit(":", 1)
    if len(parts) != 2:
        return False
    return parts[1] == container_port


# ---------------------------------------------------------------------------
# Baseline injection
# ---------------------------------------------------------------------------


def inject_baseline(
    intent: dict,
    context: Context,
    project: Project,
    runtime: Runtime,
    *,
    user_feature_ref: str | None = None,
) -> dict:
    final = copy.deepcopy(intent)

    # features: user (when present) + git + sshd are baseline, and baseline
    # options win. The local user feature is stored under a stable logical id in
    # the intent (for hashing) and must be replaced by the command-specific
    # relative path before the config reaches the devcontainer CLI.
    existing_features = final.get("features") or {}
    features: dict[str, dict] = {}
    user_options = existing_features.get(defaults.USER_FEATURE_ID)
    if user_options is not None:
        features[user_feature_ref or defaults.USER_FEATURE_ID] = user_options
    git_options = existing_features.get(defaults.GIT_FEATURE_ID)
    if git_options is not None:
        features[defaults.GIT_FEATURE_ID] = git_options
    sshd_options = {
        **(existing_features.get(defaults.SSHD_FEATURE_ID) or {}),
        **defaults.SSHD_FEATURE_OPTIONS,
    }
    features[defaults.SSHD_FEATURE_ID] = sshd_options
    for feature_id, options in existing_features.items():
        if feature_id in {
            defaults.USER_FEATURE_ID,
            defaults.GIT_FEATURE_ID,
            defaults.SSHD_FEATURE_ID,
        }:
            continue
        features[str(feature_id)] = options
    final["features"] = features

    run_args = _dedupe_run_args(
        [str(x) for x in final.get("runArgs") or []] + [str(x) for x in runtime.ssh_run_args]
    )
    final["runArgs"] = run_args

    mounts = _dedupe_mounts(list(final.get("mounts") or []))
    state_mount = (
        f"source={runtime.authorized_keys_dir},"
        f"target={defaults.STATE_MOUNT_TARGET},type=bind,readonly"
    )
    if not any(mount_target(m) == defaults.STATE_MOUNT_TARGET for m in mounts):
        mounts.append(state_mount)
    final["mounts"] = mounts

    post_start = _dedupe(
        [
            *defaults.BASELINE_POST_START,
            *[
                str(x)
                for x in _command_list(final.get("postStartCommand"))
            ],
        ]
    )
    # A devcontainer lifecycle array is argv, not a list of shell commands.
    # Emit one shell string so baseline + user commands run in order.
    final["postStartCommand"] = "; ".join(post_start)

    if not final.get("image") and not final.get("build") and not final.get("dockerFile"):
        raise ConfigError(
            f"project {project.name!r} has no devcontainer.json image/build "
            "and no fallback image is configured",
            code="NO_IMAGE",
            context=context.name,
        )
    return final


# ---------------------------------------------------------------------------
# build: relative path rewriting
# ---------------------------------------------------------------------------


def rewrite_relative_paths(config: dict, base_dir: str, *, path_module=posixpath) -> dict:
    """Rewrite relative build paths to absolute paths for ``devcontainer build``.

    ``devcontainer build`` has no ``--override-config``; using ``--config`` moves
    ``configFilePath`` to the generated file, so relative paths would resolve
    against the wrong directory.
    """
    result = copy.deepcopy(config)

    build = result.get("build")
    if isinstance(build, dict):
        for key in ("dockerfile", "context"):
            if key in build:
                build[key] = _absolutize(build[key], base_dir, path_module)

    if "dockerFile" in result:
        result["dockerFile"] = _absolutize(result["dockerFile"], base_dir, path_module)

    if isinstance(result.get("workspaceMount"), str):
        result["workspaceMount"] = _rewrite_workspace_mount(
            result["workspaceMount"], base_dir, path_module
        )

    return result


def _absolutize(value: Any, base_dir: str, path_module=posixpath) -> Any:
    if not isinstance(value, str) or not value:
        return value
    if path_module.isabs(value) or value.startswith("~") or "$" in value:
        return value
    return path_module.normpath(path_module.join(base_dir, value))


def _rewrite_workspace_mount(value: str, base_dir: str, path_module=posixpath) -> str:
    parts = [part.strip() for part in value.split(",")]
    out: list[str] = []
    for part in parts:
        if part.startswith("source="):
            source = part[len("source=") :]
            out.append(f"source={_absolutize(source, base_dir, path_module)}")
        else:
            out.append(part)
    return ",".join(out)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def mount_target(mount: Any) -> str | None:
    if isinstance(mount, dict):
        target = mount.get("target")
        return str(target) if target else None
    if isinstance(mount, str):
        for part in mount.split(","):
            part = part.strip()
            if part.startswith("target="):
                return part[len("target=") :]
    return None


_PAIR_FLAGS = frozenset(
    {
        "-p",
        "--publish",
        "-v",
        "--volume",
        "--mount",
        "--network",
        "--net",
        "--env",
        "-e",
        "--name",
        "--cap-add",
        "--cap-drop",
        "--device",
        "--dns",
        "--add-host",
        "--label",
        "-l",
        "--user",
        "-u",
        "--entrypoint",
        "--workdir",
        "-w",
        "--ulimit",
        "--security-opt",
        "--runtime",
        "--shm-size",
        "--ipc",
        "--pid",
    }
)


def _dedupe(items: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        if item in seen:
            continue
        seen.add(item)
        result.append(item)
    return result


def _dedupe_run_args(items: Iterable[str]) -> list[str]:
    """Dedupe whole arguments, keeping flag/value pairs together.

    A naive token-level dedupe would drop the second ``-p`` and leave a
    dangling ``host:container`` value.
    """
    values = [str(x) for x in items]
    units: list[tuple[str, ...]] = []
    index = 0
    while index < len(values):
        item = values[index]
        if item in _PAIR_FLAGS and index + 1 < len(values):
            units.append((item, values[index + 1]))
            index += 2
        else:
            units.append((item,))
            index += 1

    seen: set[tuple[str, ...]] = set()
    result: list[str] = []
    for unit in units:
        if unit in seen:
            continue
        seen.add(unit)
        result.extend(unit)
    return result


def _dedupe_mounts(mounts: Iterable[Any]) -> list[Any]:
    seen: set[str] = set()
    result: list[Any] = []
    for mount in mounts:
        target = mount_target(mount)
        if target is None:
            # Mounts without a target cannot be deduped; keep them all.
            result.append(mount)
            continue
        if target in seen:
            continue
        seen.add(target)
        result.append(mount)
    return result


def _command_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple)):
        return [str(x) for x in value]
    return []


def _normalize_devcontainer_lifecycle(value: Any, field: str) -> str | None:
    """Normalize a project devcontainer lifecycle command to one shell string.

    The devcontainer spec treats an array as an argv vector (not multiple
    commands), so ``["npm", "test"]`` must become ``npm test`` and not two
    lifecycle entries.
    """
    if value is None:
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, (list, tuple)):
        if not all(isinstance(item, str) for item in value):
            raise ConfigError(f"project {field} array entries must be strings")
        return shlex.join(list(value))
    if isinstance(value, dict):
        if "command" in value:
            return _normalize_devcontainer_lifecycle(value["command"], field)
        raise ConfigError(
            f"project {field} object must contain a 'command' entry"
        )
    raise ConfigError(f"project {field} must be a string, array, or object")


def _string_list(value: Any, field: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, (list, tuple)):
        raise ConfigError(f"project {field} must be an array of strings")
    result: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise ConfigError(f"project {field} entries must be strings")
        result.append(item)
    return result
