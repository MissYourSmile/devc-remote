"""Built-in defaults.

There is intentionally no ``defaults.json``: the real defaults live in code.
The built-in *baseline* (sshd feature, port publication, authorized_keys mount,
postStart copy) is not part of ``BUILTIN_DEFAULTS`` either; it is injected
unconditionally by :mod:`devc_remote.config.merge`.
"""

from __future__ import annotations

from typing import Any

DEFAULT_INHERIT = True
BASELINE_VERSION = 1

DEFAULT_MODE = "ssh"
MODES = frozenset({"ssh", "local"})

DEFAULT_SSH_HOST = "localhost"
DEFAULT_SSH_PORT = 22
DEFAULT_CONTAINER_PORT = 2222
DEFAULT_BIND_ADDRESS = "127.0.0.1"
DEFAULT_PORT_RANGE: tuple[int, int] = (22000, 22999)
DEFAULT_CONTAINER_USER = "auto"
DEFAULT_ENSURE_USER = True
DEFAULT_ENSURE_GIT = True
DEFAULT_REMOTE_STATE_DIR = "~/.devc-remote"
DEFAULT_WORKSPACE_ROOT = "~/code"
DEFAULT_BUILDKIT = "auto"

SSHD_FEATURE_ID = "ghcr.io/devcontainers/features/sshd:1"
SSHD_FEATURE_OPTIONS: dict[str, Any] = {"gatewayPorts": "no"}

GIT_FEATURE_ID = "ghcr.io/devcontainers/features/git:1"
#: Use the distribution package instead of compiling git from source.
GIT_FEATURE_OPTIONS: dict[str, Any] = {"version": "os-provided"}

#: Bundled feature that creates the configured remote user. It is materialized
#: under ``<workspace>/.devcontainer`` before up/build because the devcontainer
#: CLI only accepts local feature paths below that directory.
USER_FEATURE_ID = "./.devc-remote-features/user"
USER_FEATURE_DIR = ".devc-remote-features"
USER_FEATURE_NAME = "user"
#: Bump when the bundled install.sh changes so config hashes force a rebuild.
USER_FEATURE_VERSION = 1

USER_KEYS = frozenset({"username", "uid", "gid", "group", "shell"})

STATE_MOUNT_TARGET = "/etc/devc-remote"
RESERVED_MOUNT_PREFIXES = ("/etc/devc-remote",)

#: Baseline postStart commands, executed before user/project commands.
BASELINE_POST_START: tuple[str, ...] = (
    "mkdir -p ~/.ssh",
    "cp /etc/devc-remote/authorized_keys ~/.ssh/authorized_keys 2>/dev/null || true",
    "chmod 700 ~/.ssh 2>/dev/null || true",
    "chmod 600 ~/.ssh/authorized_keys 2>/dev/null || true",
)

#: Label keys owned by devc-remote.
LABEL_VERSION = "devc-remote.version"
LABEL_OWNER = "devc-remote.owner"
LABEL_CONTEXT = "devc-remote.context"
LABEL_PROJECT = "devc-remote.project"
LABEL_WORKSPACE = "devc-remote.workspace"
LABEL_CONTAINER_USER = "devc-remote.container-user"
LABEL_CONFIG_HASH = "devc-remote.config-hash"
LABEL_SSH_PORT = "devc-remote.ssh-port"

#: Keys accepted at the top level of settings.json.
TOP_LEVEL_KEYS = frozenset(
    {
        "version",
        "inherit",
        "ssh",
        "docker",
        "containerUser",
        "ensureUser",
        "ensureGit",
        "user",
        "remoteStateDir",
        "workspaceRoot",
        "owner",
        "image",
        "features",
        "runArgs",
        "mounts",
        "postStartCommand",
        "containerEnv",
        "remoteEnv",
        "projects",
        "portRange",
        "devcontainer",
        "contexts",
        "mode",
    }
)

#: Keys accepted inside a context entry / context config file.
CONTEXT_KEYS = frozenset(
    {
        "context",
        "config",
        "inherit",
        "ssh",
        "docker",
        "workspaceRoot",
        "owner",
        "containerUser",
        "ensureUser",
        "ensureGit",
        "user",
        "portRange",
        "remoteStateDir",
        "image",
        "features",
        "runArgs",
        "mounts",
        "postStartCommand",
        "containerEnv",
        "remoteEnv",
        "projects",
        "devcontainer",
        "mode",
    }
)

#: Keys accepted inside a project entry under ``projects``.
PROJECT_KEYS = frozenset(
    {
        "path",
        "config",
        "containerUser",
        "ensureUser",
        "ensureGit",
        "user",
        "image",
        "features",
        "runArgs",
        "mounts",
        "postStartCommand",
        "containerEnv",
        "remoteEnv",
    }
)

SSH_KEYS = frozenset(
    {
        "host",
        "user",
        "port",
        "containerPort",
        "bindAddress",
        "portRange",
        "forwardAgent",
        "clientPath",
        "addPath",
    }
)

DOCKER_KEYS = frozenset({"context", "host", "buildkit"})

DEVCONTAINER_KEYS = frozenset({"cli", "workspace"})

#: Plain data mirror of the built-in defaults (used for docs/tests).
BUILTIN_DEFAULTS: dict[str, Any] = {
    "mode": DEFAULT_MODE,
    "ssh": {
        "host": DEFAULT_SSH_HOST,
        "port": DEFAULT_SSH_PORT,
        "containerPort": DEFAULT_CONTAINER_PORT,
        "bindAddress": DEFAULT_BIND_ADDRESS,
        "portRange": list(DEFAULT_PORT_RANGE),
        "forwardAgent": True,
    },
    "docker": {
        "context": None,
        "host": None,
        "buildkit": DEFAULT_BUILDKIT,
    },
    "containerUser": DEFAULT_CONTAINER_USER,
    "ensureUser": DEFAULT_ENSURE_USER,
    "ensureGit": DEFAULT_ENSURE_GIT,
    "user": {},
    "remoteStateDir": DEFAULT_REMOTE_STATE_DIR,
    "features": {},
    "runArgs": [],
    "mounts": [],
    "postStartCommand": [],
    "containerEnv": {},
    "remoteEnv": {},
}
