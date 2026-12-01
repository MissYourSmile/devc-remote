from __future__ import annotations

import json

import pytest
from conftest import base_settings, write_settings

from devc_remote.config import defaults, loader
from devc_remote.errors import ConfigError, NotFoundError


def test_load_settings_with_contexts(tmp_path):
    write_settings(tmp_path, base_settings())
    settings = loader.load_settings(tmp_path)
    assert settings.version == 1
    assert settings.inherit is True
    assert loader.resolve_context_names(settings) == ["local", "remote1"]


def test_local_context_uses_builtin_defaults(tmp_path):
    write_settings(
        tmp_path,
        {
            "version": 1,
            "contexts": [{"context": "local"}],
        },
    )
    context = loader.resolve_context(loader.load_settings(tmp_path), "local")
    assert context.ssh.host == "localhost"
    assert context.ssh.port == 22
    assert context.ssh.container_port == 2222
    assert context.ssh.port_range == (22000, 22999)
    assert context.port_range == (22000, 22999)
    assert context.container_user == "auto"
    assert context.workspace_root == defaults.DEFAULT_WORKSPACE_ROOT
    assert context.remote_state_dir == "~/.devc-remote"


def test_ensure_user_defaults_true_and_can_be_disabled(tmp_path):
    write_settings(
        tmp_path,
        {
            "version": 1,
            "ensureUser": False,
            "contexts": [{"context": "a"}, {"context": "b", "ensureUser": True}],
        },
    )
    settings = loader.load_settings(tmp_path)
    assert loader.resolve_context(settings, "a").ensure_user is False
    assert loader.resolve_context(settings, "b").ensure_user is True


def test_project_ensure_user_is_parsed(tmp_path):
    write_settings(
        tmp_path,
        {
            "version": 1,
            "projects": {"p": {"path": "~/p", "ensureUser": False}},
            "contexts": [{"context": "a"}],
        },
    )
    context = loader.resolve_context(loader.load_settings(tmp_path), "a")
    assert context.ensure_user is True
    assert context.projects["p"].ensure_user is False


def test_ensure_git_defaults_true_and_can_be_disabled(tmp_path):
    write_settings(
        tmp_path,
        {
            "version": 1,
            "ensureGit": False,
            "contexts": [{"context": "a"}, {"context": "b", "ensureGit": True}],
            "projects": {"p": {"path": "~/p", "ensureGit": False}},
        },
    )
    settings = loader.load_settings(tmp_path)
    assert loader.resolve_context(settings, "a").ensure_git is False
    assert loader.resolve_context(settings, "b").ensure_git is True
    assert loader.resolve_context(settings, "b").projects["p"].ensure_git is False


def test_user_options_are_parsed_and_merged(tmp_path):
    write_settings(
        tmp_path,
        {
            "version": 1,
            "user": {"uid": 1000, "group": "ctxgroup"},
            "contexts": [
                {
                    "context": "a",
                    "user": {"gid": "2000"},
                    "projects": {
                        "p": {
                            "path": "~/p",
                            "user": {
                                "username": "alice",
                                "uid": "3000",
                                "shell": "/bin/zsh",
                            },
                        }
                    },
                }
            ],
        },
    )
    context = loader.resolve_context(loader.load_settings(tmp_path), "a")
    assert context.user.uid == "1000"
    assert context.user.gid == "2000"
    assert context.user.group == "ctxgroup"
    project = context.projects["p"]
    assert project.user is not None
    assert project.user.username == "alice"
    assert project.user.uid == "3000"
    assert project.user.shell == "/bin/zsh"


@pytest.mark.parametrize("uid", [0, -1, "abc", True])
def test_user_invalid_ids_are_rejected(tmp_path, uid):
    write_settings(
        tmp_path,
        {
            "version": 1,
            "user": {"uid": uid},
            "contexts": [{"context": "a"}],
        },
    )
    with pytest.raises(ConfigError):
        loader.resolve_context(loader.load_settings(tmp_path), "a")


def test_user_invalid_name_is_rejected(tmp_path):
    write_settings(
        tmp_path,
        {
            "version": 1,
            "user": {"username": "Alice"},
            "contexts": [{"context": "a"}],
        },
    )
    with pytest.raises(ConfigError):
        loader.resolve_context(loader.load_settings(tmp_path), "a")


def test_context_overrides_top_level(tmp_path):
    write_settings(tmp_path, base_settings())
    context = loader.resolve_context(loader.load_settings(tmp_path), "remote1")
    assert context.ssh.host == "dev-01"
    assert context.ssh.user == "alice"
    assert context.docker.context == "rootless"
    assert context.container_user == "vscode"
    assert context.port_range == (22100, 22199)
    assert context.owner == "alice"
    assert "myproj" in context.projects
    assert context.projects["myproj"].path == "~/code/myproj"


def test_top_level_inherit_false_is_not_merged(tmp_path):
    settings_payload = {
        "version": 1,
        "inherit": False,
        "containerUser": "toplevel",
        "ssh": {"portRange": [30000, 30099]},
        "contexts": [{"context": "a"}, {"context": "b", "inherit": True}],
    }
    write_settings(tmp_path, settings_payload)
    settings = loader.load_settings(tmp_path)
    a = loader.resolve_context(settings, "a")
    b = loader.resolve_context(settings, "b")
    assert a.inherit is False
    assert a.container_user == "auto"
    assert a.port_range == (22000, 22999)
    assert b.inherit is True
    assert b.container_user == "toplevel"
    assert b.port_range == (30000, 30099)


def test_context_inherit_false_with_top_true(tmp_path):
    write_settings(
        tmp_path,
        {
            "version": 1,
            "inherit": True,
            "containerUser": "toplevel",
            "contexts": [{"context": "a", "inherit": False}],
        },
    )
    context = loader.resolve_context(loader.load_settings(tmp_path), "a")
    assert context.container_user == "auto"


def test_separate_config_file(tmp_path):
    (tmp_path / "contexts").mkdir()
    (tmp_path / "contexts" / "remote2.json").write_text(
        json.dumps(
            {
                "ssh": {"host": "dev-02", "user": "bob"},
                "docker": {"host": "unix:///run/user/2000/docker.sock"},
                "workspaceRoot": "/srv/work",
                "owner": "bob",
                "containerUser": "node",
                "portRange": [23100, 23199],
                "projects": {"api": "/srv/work/api"},
            }
        ),
        encoding="utf-8",
    )
    write_settings(
        tmp_path,
        {
            "version": 1,
            "docker": {"context": "rootless"},
            "containerUser": "top",
            "contexts": [
                {"context": "remote2", "config": "contexts/remote2.json", "inherit": False}
            ],
        },
    )
    context = loader.resolve_context(loader.load_settings(tmp_path), "remote2")
    assert context.ssh.host == "dev-02"
    assert context.docker.host.startswith("unix://")
    assert context.docker.context is None
    assert context.container_user == "node"
    assert context.port_range == (23100, 23199)
    assert context.workspace_root == "/srv/work"
    assert context.projects["api"].path == "/srv/work/api"


def test_inherit_in_config_file_is_ignored_with_warning(tmp_path):
    (tmp_path / "c.json").write_text(json.dumps({"inherit": False, "owner": "bob"}))
    write_settings(
        tmp_path,
        {"version": 1, "contexts": [{"context": "a", "config": "c.json"}]},
    )
    warnings: list[str] = []
    context = loader.resolve_context(
        loader.load_settings(tmp_path, warn=warnings.append), "a", warn=warnings.append
    )
    assert context.owner == "bob"
    assert any("inherit" in message for message in warnings)


def test_unknown_keys_warn(tmp_path):
    write_settings(
        tmp_path,
        {
            "version": 1,
            "unknownTop": True,
            "contexts": [{"context": "a", "unknownCtx": 1}],
        },
    )
    warnings: list[str] = []
    settings = loader.load_settings(tmp_path, warn=warnings.append)
    loader.resolve_context(settings, "a", warn=warnings.append)
    joined = "\n".join(warnings)
    assert "unknownTop" in joined
    assert "unknownCtx" in joined


def test_missing_settings(tmp_path):
    with pytest.raises(ConfigError):
        loader.load_settings(tmp_path)


def test_settings_must_be_object(tmp_path):
    (tmp_path / "settings.json").write_text("[]")
    with pytest.raises(ConfigError):
        loader.load_settings(tmp_path)


def test_contexts_must_be_array(tmp_path):
    write_settings(tmp_path, {"version": 1, "contexts": {}})
    with pytest.raises(ConfigError):
        loader.load_settings(tmp_path)


def test_duplicate_context_name(tmp_path):
    write_settings(
        tmp_path,
        {"version": 1, "contexts": [{"context": "a"}, {"context": "a"}]},
    )
    with pytest.raises(ConfigError):
        loader.load_settings(tmp_path)


def test_invalid_context_name(tmp_path):
    write_settings(tmp_path, {"version": 1, "contexts": [{"context": "bad name"}]})
    with pytest.raises(ConfigError):
        loader.load_settings(tmp_path)


def test_docker_context_and_host_conflict(tmp_path):
    write_settings(
        tmp_path,
        {
            "version": 1,
            "contexts": [
                {
                    "context": "a",
                    "docker": {"context": "rootless", "host": "unix:///tmp/docker.sock"},
                }
            ],
        },
    )
    with pytest.raises(ConfigError):
        loader.resolve_context(loader.load_settings(tmp_path), "a")


def test_invalid_port_range(tmp_path):
    write_settings(
        tmp_path,
        {"version": 1, "contexts": [{"context": "a", "portRange": [30000, 20000]}]},
    )
    with pytest.raises(ConfigError):
        loader.resolve_context(loader.load_settings(tmp_path), "a")


def test_relative_remote_state_dir_rejected(tmp_path):
    write_settings(
        tmp_path,
        {"version": 1, "contexts": [{"context": "a", "remoteStateDir": "relative/path"}]},
    )
    with pytest.raises(ConfigError):
        loader.resolve_context(loader.load_settings(tmp_path), "a")


def test_unknown_context_raises_not_found(tmp_path):
    write_settings(tmp_path, base_settings())
    with pytest.raises(NotFoundError):
        loader.resolve_context(loader.load_settings(tmp_path), "nope")


def test_ssh_container_port_is_kept(tmp_path):
    write_settings(
        tmp_path,
        {
            "version": 1,
            "contexts": [{"context": "a", "ssh": {"containerPort": 2223}}],
        },
    )
    context = loader.resolve_context(loader.load_settings(tmp_path), "a")
    assert context.ssh.container_port == 2223


def test_mode_defaults_to_ssh(tmp_path):
    write_settings(tmp_path, {"version": 1, "contexts": [{"context": "a"}]})
    context = loader.resolve_context(loader.load_settings(tmp_path), "a")
    assert context.mode == "ssh"


def test_mode_local_is_accepted(tmp_path):
    write_settings(
        tmp_path,
        {"version": 1, "contexts": [{"context": "a", "mode": "local"}]},
    )
    context = loader.resolve_context(loader.load_settings(tmp_path), "a")
    assert context.mode == "local"


def test_mode_local_can_be_inherited_from_top_level(tmp_path):
    write_settings(
        tmp_path,
        {
            "version": 1,
            "mode": "local",
            "contexts": [{"context": "a"}, {"context": "b", "mode": "ssh"}],
        },
    )
    settings = loader.load_settings(tmp_path)
    assert loader.resolve_context(settings, "a").mode == "local"
    assert loader.resolve_context(settings, "b").mode == "ssh"


def test_invalid_mode_rejected(tmp_path):
    write_settings(
        tmp_path,
        {"version": 1, "contexts": [{"context": "a", "mode": "docker"}]},
    )
    with pytest.raises(ConfigError):
        loader.resolve_context(loader.load_settings(tmp_path), "a")
