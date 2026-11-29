from __future__ import annotations

import json

import pytest
from conftest import FakeRunner

from devc_remote.config.models import DockerConfig, SshConfig
from devc_remote.errors import PrerequisiteError
from devc_remote.runtime import docker as docker_mod
from devc_remote.runtime.remote_fs import Remote
from devc_remote.runtime.runner import Result
from devc_remote.runtime.ssh import SshExecutor


def make_remote(target, docker_config: DockerConfig | None = None):
    ssh_config = SshConfig(host="dev-01", user="alice")
    runner = FakeRunner(target)
    return Remote(SshExecutor(ssh_config, docker_config or DockerConfig(context="rootless"), runner)), runner


def test_parse_labels_and_ps_json():
    labels = docker_mod.parse_labels("a=1,b=two=2,c")
    assert labels == {"a": "1", "b": "two=2"}
    rows = docker_mod.parse_ps_json(
        json.dumps(
            {
                "ID": "abc",
                "Names": "n",
                "Image": "img",
                "State": "running",
                "Status": "Up",
                "Ports": "127.0.0.1:22100->2222/tcp",
                "Labels": "devc-remote.owner=alice,devc-remote.ssh-port=22100",
                "CreatedAt": "now",
            }
        )
    )
    assert len(rows) == 1
    assert rows[0].id == "abc"
    assert rows[0].owner == "alice"
    assert rows[0].ssh_port == 22100
    assert rows[0].running is True


def test_list_containers_filters_owner_context_project(fake_target):
    fake_target.add_container(cid="a1", project="myproj", owner="alice", context="remote1")
    fake_target.add_container(cid="b1", project="other", owner="alice", context="remote1")
    fake_target.add_container(cid="c1", project="myproj", owner="bob", context="remote1")
    remote, _ = make_remote(fake_target)
    rows = docker_mod.list_containers(
        remote, "alice", context_name="remote1", project="myproj"
    )
    assert [row.id for row in rows] == ["a1"]


def test_list_containers_includes_stopped_when_asked(fake_target):
    fake_target.add_container(cid="a1", project="myproj", state="exited")
    remote, _ = make_remote(fake_target)
    assert docker_mod.list_containers(remote, "alice", context_name="remote1") == []
    assert len(
        docker_mod.list_containers(
            remote, "alice", context_name="remote1", all=True
        )
    ) == 1


def test_container_port_and_inspect(fake_target):
    fake_target.add_container(cid="abc123", project="myproj", ssh_port=22100)
    remote, _ = make_remote(fake_target)
    assert docker_mod.container_port(remote, "abc123", 2222) == 22100
    detail = docker_mod.inspect_container(remote, "abc123")
    assert detail["Config"]["Image"].startswith("devc-remote/")


def test_image_in_use(fake_target):
    fake_target.add_container(cid="abc", project="myproj", image="img:1")
    remote, _ = make_remote(fake_target)
    assert docker_mod.image_in_use(remote, "img:1") is True
    assert docker_mod.image_in_use(remote, "img:2") is False


def test_preflight_detects_rootless(fake_target):
    fake_target.security_options = ["name=seccomp", "name=rootless"]
    remote, _ = make_remote(fake_target)
    info = docker_mod.preflight(remote, DockerConfig())
    assert info.version == "27.0.0"
    assert info.rootless is True
    assert info.docker == DockerConfig()


def test_preflight_permission_denied(fake_target):
    fake_target.docker_fail = Result(
        returncode=1,
        stderr=b"Got permission denied while trying to connect to the Docker daemon socket",
    )
    remote, _ = make_remote(fake_target)
    with pytest.raises(PrerequisiteError) as exc:
        docker_mod.preflight(remote, DockerConfig())
    assert exc.value.code == "DOCKER_PERMISSION_DENIED"
    assert "docker" in str(exc.value).lower()


def test_preflight_probes_rootless_context(fake_target):
    fake_target.docker_fail = Result(
        returncode=1,
        stderr=(
            b"Cannot connect to the Docker daemon at unix:///var/run/docker.sock. "
            b"Is the docker daemon running?"
        ),
    )
    fake_target.contexts = ["default", "rootless"]
    fake_target.rootless_context = "rootless"
    remote, _ = make_remote(fake_target, DockerConfig())
    info = docker_mod.preflight(remote, DockerConfig())
    assert info.docker.context == "rootless"


def test_preflight_unavailable_without_probe(fake_target):
    fake_target.docker_fail = Result(
        returncode=1,
        stderr=b"Cannot connect to the Docker daemon. Is the docker daemon running?",
    )
    remote, _ = make_remote(fake_target, DockerConfig())
    with pytest.raises(PrerequisiteError) as exc:
        docker_mod.preflight(remote, DockerConfig())
    assert exc.value.code == "DOCKER_UNAVAILABLE"
    assert "linger" in str(exc.value)


def test_list_containers_permission_denied_is_prerequisite(fake_target):
    fake_target.docker_fail = Result(
        returncode=1, stderr=b"Got permission denied while trying to connect to the Docker daemon"
    )
    remote, _ = make_remote(fake_target)
    with pytest.raises(PrerequisiteError) as exc:
        docker_mod.list_containers(remote, "alice", context_name="remote1")
    assert exc.value.code == "DOCKER_PERMISSION_DENIED"


def test_list_containers_daemon_down_is_prerequisite(fake_target):
    fake_target.docker_fail = Result(
        returncode=1, stderr=b"Cannot connect to the Docker daemon at unix:///var/run/docker.sock"
    )
    remote, _ = make_remote(fake_target)
    with pytest.raises(PrerequisiteError) as exc:
        docker_mod.list_containers(remote, "alice", context_name="remote1")
    assert exc.value.code == "DOCKER_UNAVAILABLE"
