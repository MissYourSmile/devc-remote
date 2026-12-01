from __future__ import annotations

from devc_remote.config import defaults


def test_builtin_defaults_shape():
    assert defaults.BASELINE_VERSION == 1
    assert defaults.DEFAULT_INHERIT is True
    assert defaults.DEFAULT_MODE == "ssh"
    assert defaults.MODES == frozenset({"ssh", "local"})
    builtin = defaults.BUILTIN_DEFAULTS
    assert builtin["mode"] == "ssh"
    assert builtin["ssh"]["host"] == "localhost"
    assert builtin["ssh"]["containerPort"] == 2222
    assert builtin["ssh"]["portRange"] == [22000, 22999]
    assert builtin["ssh"]["bindAddress"] == "127.0.0.1"
    assert builtin["docker"] == {"context": None, "host": None, "buildkit": "auto"}
    assert builtin["containerUser"] == "auto"
    assert builtin["ensureUser"] is True
    assert builtin["ensureGit"] is True
    assert builtin["user"] == {}
    assert builtin["remoteStateDir"] == "~/.devc-remote"
    assert builtin["runArgs"] == []
    assert builtin["mounts"] == []
    assert builtin["postStartCommand"] == []


def test_baseline_constants():
    assert defaults.SSHD_FEATURE_ID == "ghcr.io/devcontainers/features/sshd:1"
    assert defaults.SSHD_FEATURE_OPTIONS == {"gatewayPorts": "no"}
    assert defaults.GIT_FEATURE_ID == "ghcr.io/devcontainers/features/git:1"
    assert defaults.GIT_FEATURE_OPTIONS == {"version": "os-provided"}
    assert defaults.USER_FEATURE_ID == "./.devc-remote-features/user"
    assert defaults.USER_FEATURE_DIR == ".devc-remote-features"
    assert defaults.USER_FEATURE_NAME == "user"
    assert defaults.USER_FEATURE_VERSION == 1
    assert defaults.STATE_MOUNT_TARGET == "/etc/devc-remote"
    assert "/etc/devc-remote" in defaults.RESERVED_MOUNT_PREFIXES
    assert defaults.BASELINE_POST_START[0] == "mkdir -p ~/.ssh"
    assert defaults.DEFAULT_WORKSPACE_ROOT == "~/code"


def test_label_keys():
    assert defaults.LABEL_OWNER == "devc-remote.owner"
    assert defaults.LABEL_CONTEXT == "devc-remote.context"
    assert defaults.LABEL_PROJECT == "devc-remote.project"
    assert defaults.LABEL_CONFIG_HASH == "devc-remote.config-hash"
    assert defaults.LABEL_SSH_PORT == "devc-remote.ssh-port"
