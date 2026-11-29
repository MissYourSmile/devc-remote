from __future__ import annotations

import pytest
from helpers import make_context, make_project

from devc_remote.config import defaults, merge
from devc_remote.config.models import BaselineConfig, Runtime, SshConfig
from devc_remote.errors import ConfigError


def runtime(**overrides) -> Runtime:
    values = {
        "owner": "alice",
        "remote_home": "/home/alice",
        "workspace": "/home/alice/code/myproj",
        "authorized_keys_dir": "/home/alice/.devc-remote/alice",
        "ssh_port": 22100,
        "ssh_run_args": ["-p", "127.0.0.1:22100:2222"],
    }
    values.update(overrides)
    return Runtime(**values)


def baseline(**overrides) -> BaselineConfig:
    values = {
        "features": {},
        "run_args": [],
        "mounts": [],
        "post_start": [],
        "container_env": {},
        "remote_env": {},
        "image": None,
    }
    values.update(overrides)
    return BaselineConfig(**values)


def test_features_merge_priority_and_sshd_injection():
    context = make_context(
        baseline=baseline(features={"a:1": {"from_context": True, "shared": "context"}})
    )
    project = make_project(baseline=baseline(features={"a:1": {"from_project": True, "shared": "project"}}))
    devcontainer = {
        "image": "ubuntu:24.04",
        "features": {
            "a:1": {"from_devcontainer": True, "shared": "devcontainer"},
            "b:2": {},
        },
    }
    intent = merge.build_intent(context, project, devcontainer)
    assert intent["features"]["a:1"] == {
        "from_devcontainer": True,
        "from_project": True,
        "from_context": True,
        "shared": "context",
    }
    final = merge.inject_baseline(intent, context, project, runtime())
    sshd = final["features"][defaults.SSHD_FEATURE_ID]
    assert sshd == {"gatewayPorts": "no"}
    assert "b:2" in final["features"]


def test_sshd_options_are_forced_to_baseline():
    context = make_context()
    project = make_project()
    intent = {
        "image": "mcr.microsoft.com/devcontainers/base:ubuntu",
        "features": {
            defaults.SSHD_FEATURE_ID: {"gatewayPorts": "yes", "version": "1.2.0"}
        },
    }
    final = merge.inject_baseline(intent, context, project, runtime())
    assert final["features"][defaults.SSHD_FEATURE_ID] == {
        "gatewayPorts": "no",
        "version": "1.2.0",
    }


def test_run_args_order_and_dedup():
    context = make_context(baseline=baseline(run_args=["--cap-add=NET_ADMIN", "-p", "8080:80"]))
    project = make_project(baseline=baseline(run_args=["-p", "8080:80", "--init"]))
    devcontainer = {"image": "ubuntu:24.04", "runArgs": ["--init", "--shm-size=1g"]}
    intent = merge.build_intent(context, project, devcontainer)
    assert intent["runArgs"] == ["--cap-add=NET_ADMIN", "-p", "8080:80", "--init", "--shm-size=1g"]

    final = merge.inject_baseline(intent, context, project, runtime())
    assert final["runArgs"] == [
        "--cap-add=NET_ADMIN",
        "-p",
        "8080:80",
        "--init",
        "--shm-size=1g",
        "-p",
        "127.0.0.1:22100:2222",
    ]


def test_mounts_dedupe_by_target_and_reserved_target_rejected():
    context = make_context(
        baseline=baseline(mounts=["source=/host/a,target=/data,type=bind"])
    )
    project = make_project()
    devcontainer = {
        "mounts": [
            "source=/host/b,target=/data,type=bind",
            "source=/host/c,target=/cache,type=bind",
        ]
    }
    intent = merge.build_intent(context, project, devcontainer)
    assert intent["mounts"] == [
        "source=/host/a,target=/data,type=bind",
        "source=/host/c,target=/cache,type=bind",
    ]
    with pytest.raises(ConfigError):
        merge.validate_supported(
            {"mounts": ["source=/x,target=/etc/devc-remote/gitconfig,type=bind"]}, context
        )


def test_post_start_order():
    context = make_context(baseline=baseline(post_start=["ctx step"]))
    project = make_project(baseline=baseline(post_start=["project step"]))
    devcontainer = {"image": "ubuntu:24.04", "postStartCommand": "devcontainer step"}
    intent = merge.build_intent(context, project, devcontainer)
    assert intent["postStartCommand"] == ["ctx step", "project step", "devcontainer step"]
    final = merge.inject_baseline(intent, context, project, runtime())
    assert isinstance(final["postStartCommand"], str)
    assert final["postStartCommand"].startswith(
        "; ".join(defaults.BASELINE_POST_START)
    )
    assert final["postStartCommand"].endswith(
        "ctx step; project step; devcontainer step"
    )


def test_devcontainer_post_start_array_is_argv_not_multiple_commands():
    context = make_context()
    project = make_project()
    intent = merge.build_intent(
        context,
        project,
        {"image": "ubuntu", "postStartCommand": ["npm", "test"]},
    )
    assert intent["postStartCommand"] == ["npm test"]
    final = merge.inject_baseline(intent, context, project, runtime())
    assert final["postStartCommand"].endswith("npm test")


def test_remote_user_priority():
    devcontainer = {"remoteUser": "node"}
    context = make_context(container_user="vscode")
    project = make_project(container_user="dev")
    assert merge.build_intent(context, project, devcontainer)["remoteUser"] == "vscode"
    context_auto = make_context(container_user="auto")
    assert merge.build_intent(context_auto, project, devcontainer)["remoteUser"] == "dev"
    project_none = make_project(container_user=None)
    assert merge.build_intent(context_auto, project_none, devcontainer)["remoteUser"] == "node"
    assert "remoteUser" not in merge.build_intent(
        context_auto, project_none, {"image": "x"}
    )


def test_concrete_remote_user_injects_common_utils():
    context = make_context(container_user="test")
    intent = merge.build_intent(context, make_project(), {"image": "ubuntu:24.04"})
    assert intent["remoteUser"] == "test"
    assert intent["features"][defaults.COMMON_UTILS_FEATURE_ID] == {
        **defaults.ENSURE_USER_FEATURE_OPTIONS,
        "username": "test",
    }


def test_devcontainer_remote_user_injects_common_utils():
    context = make_context(container_user="auto")
    intent = merge.build_intent(
        context, make_project(), {"image": "ubuntu:24.04", "remoteUser": "dev"}
    )
    assert intent["features"][defaults.COMMON_UTILS_FEATURE_ID]["username"] == "dev"


def test_auto_remote_user_does_not_inject_common_utils():
    context = make_context(container_user="auto")
    intent = merge.build_intent(context, make_project(), {"image": "ubuntu"})
    assert "remoteUser" not in intent
    assert defaults.COMMON_UTILS_FEATURE_ID not in (intent.get("features") or {})


@pytest.mark.parametrize("remote_user", ["root", "1000", "$USER"])
def test_non_creatable_remote_users_do_not_inject_common_utils(remote_user):
    context = make_context(container_user=remote_user)
    intent = merge.build_intent(context, make_project(), {"image": "ubuntu"})
    assert intent["remoteUser"] == remote_user
    assert defaults.COMMON_UTILS_FEATURE_ID not in (intent.get("features") or {})


def test_context_ensure_user_false_disables_injection():
    context = make_context(container_user="test", ensure_user=False)
    intent = merge.build_intent(context, make_project(), {"image": "ubuntu"})
    assert defaults.COMMON_UTILS_FEATURE_ID not in (intent.get("features") or {})


def test_project_ensure_user_false_overrides_context():
    context = make_context(container_user="test", ensure_user=True)
    project = make_project(ensure_user=False)
    intent = merge.build_intent(context, project, {"image": "ubuntu"})
    assert defaults.COMMON_UTILS_FEATURE_ID not in (intent.get("features") or {})


def test_explicit_common_utils_feature_is_not_overridden():
    context = make_context(container_user="test")
    devcontainer = {
        "image": "ubuntu",
        "features": {defaults.COMMON_UTILS_FEATURE_ID: {"username": "other"}},
    }
    intent = merge.build_intent(context, make_project(), devcontainer)
    assert intent["features"][defaults.COMMON_UTILS_FEATURE_ID] == {"username": "other"}


def test_env_context_overrides_project():
    context = make_context(
        baseline=baseline(container_env={"RUST_LOG": "debug"}, remote_env={"A": "1"})
    )
    project = make_project(baseline=baseline(container_env={"RUST_LOG": "info"}))
    devcontainer = {"containerEnv": {"RUST_LOG": "trace", "KEEP": "yes"}}
    intent = merge.build_intent(context, project, devcontainer)
    assert intent["containerEnv"] == {"RUST_LOG": "debug", "KEEP": "yes"}
    assert intent["remoteEnv"] == {"A": "1"}


def test_image_fallback():
    context = make_context(baseline=baseline(image="ubuntu:24.04"))
    project = make_project()
    intent = merge.build_intent(context, project, None)
    assert intent["image"] == "ubuntu:24.04"
    final = merge.inject_baseline(intent, context, project, runtime())
    assert final["image"] == "ubuntu:24.04"


def test_no_image_or_build_is_error():
    context = make_context()
    project = make_project()
    intent = merge.build_intent(context, project, None)
    with pytest.raises(ConfigError):
        merge.inject_baseline(intent, context, project, runtime())


def test_compose_is_rejected():
    context = make_context()
    with pytest.raises(ConfigError) as exc:
        merge.validate_supported({"dockerComposeFile": "docker-compose.yml"}, context)
    assert exc.value.code == "COMPOSE_UNSUPPORTED"


@pytest.mark.parametrize(
    "run_args",
    [
        ["--network=host"],
        ["--network", "host"],
        ["--net=host"],
    ],
)
def test_host_network_run_args_are_rejected(run_args):
    context = make_context()
    with pytest.raises(ConfigError) as exc:
        merge.validate_supported({"runArgs": run_args}, context)
    assert exc.value.code == "NETWORK_MODE_UNSUPPORTED"


def test_network_mode_is_rejected():
    context = make_context()
    with pytest.raises(ConfigError):
        merge.validate_supported({"networkMode": "host"}, context)


def test_container_port_must_be_2222():
    context = make_context(ssh=SshConfig(host="dev-01", container_port=2223))
    with pytest.raises(ConfigError) as exc:
        merge.validate_supported({"image": "x"}, context)
    assert exc.value.code == "CONTAINER_PORT_UNSUPPORTED"


def test_build_has_no_port_injection():
    context = make_context()
    project = make_project()
    intent = {"build": {"dockerfile": "Dockerfile"}}
    final = merge.inject_baseline(
        intent,
        context,
        project,
        runtime(ssh_port=None, ssh_run_args=[]),
    )
    assert final["runArgs"] == []
    assert not any("127.0.0.1" in item for item in final["runArgs"])


def test_mount_target_parsing():
    assert merge.mount_target("source=/a,target=/b,type=bind") == "/b"
    assert merge.mount_target({"source": "/a", "target": "/b", "type": "bind"}) == "/b"
    assert merge.mount_target("type=bind") is None


def test_rewrite_relative_paths():
    config = {
        "build": {"dockerfile": "Dockerfile", "context": ".."},
        "dockerFile": "docker/Dockerfile",
        "workspaceMount": "source=.,target=/workspace,type=bind",
        "image": "should-not-change",
        "remoteEnv": {"P": "${localWorkspaceFolder}"},
    }
    rewritten = merge.rewrite_relative_paths(config, "/home/alice/code/myproj/.devcontainer")
    assert rewritten["build"]["dockerfile"] == (
        "/home/alice/code/myproj/.devcontainer/Dockerfile"
    )
    assert rewritten["build"]["context"] == "/home/alice/code/myproj"
    assert rewritten["dockerFile"] == "/home/alice/code/myproj/.devcontainer/docker/Dockerfile"
    assert rewritten["workspaceMount"] == (
        "source=/home/alice/code/myproj/.devcontainer,target=/workspace,type=bind"
    )
    assert rewritten["image"] == "should-not-change"


def test_rewrite_keeps_absolute_and_variable_paths():
    config = {
        "build": {
            "dockerfile": "/abs/Dockerfile",
            "context": "${localWorkspaceFolder}",
        }
    }
    rewritten = merge.rewrite_relative_paths(config, "/base")
    assert rewritten["build"]["dockerfile"] == "/abs/Dockerfile"
    assert rewritten["build"]["context"] == "${localWorkspaceFolder}"
