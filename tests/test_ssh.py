from __future__ import annotations

import shlex

import pytest
from conftest import FakeRunner

from devc_remote.config.models import DockerConfig, SshConfig
from devc_remote.errors import PrerequisiteError
from devc_remote.runtime import ssh
from devc_remote.runtime.runner import Result


def test_docker_env_is_exclusive():
    assert ssh.docker_env(DockerConfig(context="rootless")) == {
        "DOCKER_CONTEXT": "rootless"
    }
    assert ssh.docker_env(DockerConfig(host="unix:///run/user/1000/docker.sock")) == {
        "DOCKER_HOST": "unix:///run/user/1000/docker.sock"
    }
    assert ssh.docker_env(DockerConfig(context="rootless", host="unix:///x")) == {
        "DOCKER_CONTEXT": "rootless"
    }
    assert ssh.docker_env(DockerConfig()) == {}


def test_remote_command_prefixes_env_and_quotes():
    command = ssh.remote_command(
        ["docker", "ps", "--format", "{{.Ports}}"], {"DOCKER_CONTEXT": "rootless"}
    )
    tokens = shlex.split(command)
    assert tokens[:3] == ["env", "DOCKER_CONTEXT=rootless", "docker"]
    assert tokens[-1] == "{{.Ports}}"


def test_remote_command_quotes_paths_with_spaces_and_quotes():
    command = ssh.remote_command(["cat", "/tmp/a b'c"])
    assert shlex.split(command) == ["cat", "/tmp/a b'c"]
    assert command != "cat /tmp/a b'c"


def test_build_ssh_argv_order():
    config = SshConfig(host="dev-01", user="alice", port=2222, client_path="ssh")
    argv = ssh.build_ssh_argv(config, ["true"], {"DOCKER_CONTEXT": "rootless"})
    assert argv[:2] == ["ssh", "-o"]
    assert "BatchMode=yes" in argv
    assert "ConnectTimeout=10" in argv
    assert argv[argv.index("-p") + 1] == "2222"
    assert argv[argv.index("-l") + 1] == "alice"
    # ``--`` must come before the host.
    assert argv.index("--") < argv.index("dev-01")
    assert argv[-1].startswith("env DOCKER_CONTEXT=rootless true")


def test_build_ssh_argv_without_user_or_port():
    config = SshConfig(host="localhost", client_path="ssh")
    argv = ssh.build_ssh_argv(config, ["true"])
    assert "-p" not in argv
    assert "-l" not in argv
    assert argv[-2] == "localhost"


def test_proxy_jump_target():
    assert ssh.proxy_jump_target(SshConfig(host="dev-01")) == "dev-01"
    assert ssh.proxy_jump_target(SshConfig(host="dev-01", user="alice")) == "alice@dev-01"
    assert (
        ssh.proxy_jump_target(SshConfig(host="dev-01", user="alice", port=2222))
        == "alice@dev-01:2222"
    )
    assert ssh.proxy_jump_target(SshConfig(host="bob@dev-01", user="alice")) == "bob@dev-01"


def test_resolve_ssh_client_override():
    assert ssh.resolve_ssh_client(SshConfig(client_path="/opt/ssh")) == "/opt/ssh"


def test_ssh_transport_failure_maps_to_prerequisite():
    runner = FakeRunner(
        lambda argv, data: Result(
            argv=list(argv),
            returncode=255,
            stderr=b"ssh: connect to host dev-01 port 22: Connection timed out",
        )
    )
    executor = ssh.SshExecutor(SshConfig(host="dev-01"), DockerConfig(), runner)
    with pytest.raises(PrerequisiteError) as exc:
        executor.run(["true"])
    assert exc.value.code == "SSH_CONNECTION_FAILED"
    assert exc.value.exit_code == 3
