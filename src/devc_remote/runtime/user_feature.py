"""Materialize the bundled local devcontainer feature.

The devcontainer CLI only accepts local feature paths that resolve below
``<workspace>/.devcontainer`` and are expressed relatively. We therefore copy
the packaged ``user`` feature into a reserved directory in the workspace right
before ``up``/``build`` and remove it afterwards.
"""

from __future__ import annotations

import posixpath
import shutil
from dataclasses import dataclass
from importlib import resources
from typing import Any

from ..config import defaults
from ..errors import ConfigError, RemoteCommandError
from .remote_fs import Remote

_FEATURE_FILES = (
    ("devcontainer-feature.json", 0o644),
    ("install.sh", 0o755),
)


@dataclass(frozen=True)
class MaterializedFeature:
    directory: str
    created_devcontainer: bool


def feature_directory(workspace: str, path_module: Any = posixpath) -> str:
    return path_module.join(
        workspace,
        ".devcontainer",
        defaults.USER_FEATURE_DIR,
        defaults.USER_FEATURE_NAME,
    )


def devcontainer_directory(workspace: str, path_module: Any = posixpath) -> str:
    return path_module.join(workspace, ".devcontainer")


def feature_ref_for_up(workspace: str, path_module: Any = posixpath) -> str:
    """Relative ref used by ``up --override-config``.

    The CLI resolves local features below ``<workspace>/.devcontainer`` for this
    command, irrespective of where the override config itself lives.
    """
    directory = feature_directory(workspace, path_module)
    base = devcontainer_directory(workspace, path_module)
    return _as_feature_ref(path_module.relpath(directory, base))


def feature_ref_for_build(
    workspace: str, generated_config: str, path_module: Any = posixpath
) -> str:
    """Relative ref used by ``build --config``.

    ``--config`` moves ``configFilePath`` to the generated file, so the CLI
    resolves local features relative to that file's directory. The resolved
    path must still be inside ``<workspace>/.devcontainer``.
    """
    directory = feature_directory(workspace, path_module)
    base = path_module.dirname(generated_config)
    try:
        relative = path_module.relpath(directory, base)
    except ValueError as exc:
        raise ConfigError(
            "cannot express the bundled user feature as a relative path from "
            f"{base} to {directory}: {exc}"
        ) from exc
    return _as_feature_ref(relative)


def _as_feature_ref(relative: str) -> str:
    normalized = relative.replace("\\", "/")
    if normalized.startswith(("/", "~")):
        raise ConfigError(
            "the bundled user feature cannot be referenced by an absolute path"
        )
    if not normalized.startswith(("./", "../")):
        normalized = "./" + normalized
    return normalized


def materialize_user_feature(remote: Remote, workspace: str) -> MaterializedFeature:
    """Write the bundled user feature below ``<workspace>/.devcontainer``."""
    path_module = remote.path_module
    devcontainer = devcontainer_directory(workspace, path_module)
    directory = feature_directory(workspace, path_module)
    created_devcontainer = not remote.exists(devcontainer)

    try:
        _remove_tree(remote, directory)
        for name, mode in _FEATURE_FILES:
            # Normalize line endings: Git for Windows may check these files out
            # as CRLF, and a CRLF shebang breaks ./install.sh on the target.
            data = (
                resources.files("devc_remote.features")
                .joinpath("user", name)
                .read_bytes()
                .replace(b"\r\n", b"\n")
                .replace(b"\r", b"\n")
            )
            remote.write_file(path_module.join(directory, name), data, mode=mode)
    except (OSError, RemoteCommandError) as exc:
        raise ConfigError(
            "cannot materialize the bundled 'user' feature under "
            f"{directory}: {exc}. The workspace must be writable; alternatively "
            "set 'ensureUser: false' and create the user in the image.",
            code="USER_FEATURE_NOT_WRITABLE",
        ) from exc

    return MaterializedFeature(
        directory=directory, created_devcontainer=created_devcontainer
    )


def cleanup_user_feature(
    remote: Remote, workspace: str, state: MaterializedFeature
) -> None:
    """Best-effort removal of the materialized feature and empty parents."""
    path_module = remote.path_module
    root = path_module.join(
        workspace, ".devcontainer", defaults.USER_FEATURE_DIR
    )
    _remove_tree(remote, state.directory)
    _remove_empty_dir(remote, root)
    if state.created_devcontainer:
        devcontainer = devcontainer_directory(workspace, path_module)
        # The devcontainer CLI creates a lockfile next to the config even for
        # local-only features. Since this .devcontainer directory did not exist
        # before, the lockfile is ours and would otherwise be left behind.
        lockfile = path_module.join(devcontainer, "devcontainer-lock.json")
        if remote.is_file(lockfile):
            remote.remove_file(lockfile)
        _remove_empty_dir(remote, devcontainer)


def _remove_tree(remote: Remote, path: str) -> None:
    if remote.is_local:
        shutil.rmtree(path, ignore_errors=True)
        return
    remote.run(["rm", "-rf", path], env={})


def _remove_empty_dir(remote: Remote, path: str) -> None:
    if remote.is_local:
        import os

        try:
            os.rmdir(path)
        except OSError:
            pass
        return
    remote.run(["rmdir", path], env={})
