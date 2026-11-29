from __future__ import annotations

import json

from click.testing import CliRunner

from devc_remote.cli import cli


def invoke(config_dir, fake_runner, monkeypatch, args):
    monkeypatch.setattr("devc_remote.cli.SubprocessRunner", lambda: fake_runner)
    return CliRunner().invoke(
        cli, ["--config-dir", str(config_dir), *args], catch_exceptions=False
    )


def test_status_project_json(config_dir, fake_target, fake_runner, monkeypatch):
    fake_target.add_container(
        cid="abcdef123456", project="myproj", ssh_port=22100, config_hash="abc"
    )
    result = invoke(
        config_dir,
        fake_runner,
        monkeypatch,
        ["status", "myproj", "--context", "remote1", "--json"],
    )
    assert result.exit_code == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["context"] == "remote1"
    assert payload["project"] == "myproj"
    assert payload["state"] == "running"
    assert payload["container_id"] == "abcdef123456"
    assert payload["ssh_port"] == 22100
    assert payload["ssh_user"] == "vscode"
    assert payload["docker"] == "rootless"
    assert payload["labels"]["devc-remote.owner"] == "alice"


def test_status_uses_project_remote_user_when_label_is_auto(
    config_dir, fake_target, fake_runner, monkeypatch
):
    fake_target.files[
        "/home/alice/code/myproj/.devcontainer/devcontainer.json"
    ] = b'{"image": "ubuntu:24.04", "remoteUser": "test"}\n'
    fake_target.add_container(
        cid="abcdef123456",
        project="myproj",
        ssh_port=22100,
        container_user="auto",
    )
    result = invoke(
        config_dir,
        fake_runner,
        monkeypatch,
        ["status", "myproj", "--context", "remote1", "--json"],
    )
    assert result.exit_code == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["ssh_user"] == "test"


def test_status_logs(config_dir, fake_target, fake_runner, monkeypatch):
    fake_target.add_container(cid="abcdef123456", project="myproj")
    result = invoke(
        config_dir,
        fake_runner,
        monkeypatch,
        ["status", "myproj", "--context", "remote1", "--logs", "5", "--json"],
    )
    assert result.exit_code == 0, result.stderr
    payload = json.loads(result.stdout)
    assert "container log line" in payload["logs"]
    assert any("docker logs --tail 5 abcdef123456" in cmd for cmd in fake_runner.remote_commands)


def test_status_not_found_exit_4(config_dir, fake_runner, monkeypatch):
    result = invoke(
        config_dir,
        fake_runner,
        monkeypatch,
        ["status", "myproj", "--context", "remote1", "--json"],
    )
    assert result.exit_code == 4
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert payload["error"]["code"] == "CONTAINER_NOT_FOUND"


def test_status_overview(config_dir, fake_target, fake_runner, monkeypatch):
    fake_target.add_container(cid="abcdef123456", project="myproj")
    result = invoke(
        config_dir, fake_runner, monkeypatch, ["status", "--context", "remote1", "--json"]
    )
    assert result.exit_code == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["contexts"][0]["containers"][0]["project"] == "myproj"
