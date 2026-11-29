from __future__ import annotations

import json
from pathlib import Path

from click.testing import CliRunner
from conftest import base_settings, write_settings

from devc_remote.cli import cli
from devc_remote.runtime.runner import Result


def invoke(config_dir: Path, fake_runner, monkeypatch, args):
    monkeypatch.setattr("devc_remote.cli.SubprocessRunner", lambda: fake_runner)
    return CliRunner().invoke(
        cli, ["--config-dir", str(config_dir), *args], catch_exceptions=False
    )


def test_ls_contexts_human(config_dir, fake_target, fake_runner, monkeypatch):
    result = invoke(config_dir, fake_runner, monkeypatch, ["ls", "--contexts"])
    assert result.exit_code == 0, result.stderr
    assert "NAME" in result.stdout
    assert "local" in result.stdout
    assert "remote1" in result.stdout
    assert "dev-01" in result.stdout
    assert "rootless" in result.stdout


def test_ls_contexts_json(config_dir, fake_runner, monkeypatch):
    result = invoke(config_dir, fake_runner, monkeypatch, ["ls", "--contexts", "--json"])
    assert result.exit_code == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    contexts = {item["context"]: item for item in payload["contexts"]}
    assert contexts["local"]["ssh_host"] == "localhost"
    assert contexts["remote1"]["docker"] == "rootless"
    assert contexts["remote1"]["projects"] == ["myproj"]
    assert contexts["remote1"]["port_range"] == [22100, 22199]


def test_ls_groups_containers_and_absent_projects(
    tmp_path, fake_target, fake_runner, monkeypatch
):
    config_dir = tmp_path / "config"
    write_settings(
        config_dir,
        base_settings(
            context_overrides={
                "projects": {"myproj": "~/code/myproj", "api": "~/code/api"}
            }
        ),
    )
    fake_target.add_container(
        cid="abcdef123456", project="myproj", workspace="/home/alice/code/myproj"
    )
    result = invoke(
        config_dir, fake_runner, monkeypatch, ["ls", "--context", "remote1", "--json"]
    )
    assert result.exit_code == 0, result.stderr
    payload = json.loads(result.stdout)
    assert len(payload["contexts"]) == 1
    listing = payload["contexts"][0]
    assert listing["context"] == "remote1"
    containers = {item["project"]: item for item in listing["containers"]}
    assert containers["myproj"]["state"] == "running"
    assert containers["myproj"]["container_id"] == "abcdef123456"
    assert containers["myproj"]["ssh_host"] == "devc-remote-remote1-myproj"
    assert containers["api"]["state"] == "absent"


def test_ls_stopped_hidden_unless_all(tmp_path, fake_target, fake_runner, monkeypatch):
    config_dir = tmp_path / "config"
    write_settings(
        config_dir,
        base_settings(context_overrides={"projects": {"myproj": "~/code/myproj"}}),
    )
    fake_target.add_container(cid="stopped1234", project="myproj", state="exited")
    result = invoke(
        config_dir, fake_runner, monkeypatch, ["ls", "--context", "remote1", "--json"]
    )
    listing = json.loads(result.stdout)["contexts"][0]
    item = listing["containers"][0]
    assert item["state"] == "absent"

    result_all = invoke(
        config_dir,
        fake_runner,
        monkeypatch,
        ["ls", "--context", "remote1", "--all", "--json"],
    )
    listing_all = json.loads(result_all.stdout)["contexts"][0]
    assert listing_all["containers"][0]["state"] == "exited"


def test_ls_context_error_does_not_abort(config_dir, fake_target, fake_runner, monkeypatch):
    fake_target.docker_fail = Result(returncode=1, stderr=b"ssh: connect to host dev-01: Connection timed out")
    result = invoke(config_dir, fake_runner, monkeypatch, ["ls", "--context", "remote1", "--json"])
    assert result.exit_code == 0, result.stderr
    listing = json.loads(result.stdout)["contexts"][0]
    assert "error" in listing
    assert "Connection timed out" in listing["error"]


def test_ls_human_table(config_dir, fake_target, fake_runner, monkeypatch):
    fake_target.add_container(cid="abcdef123456", project="myproj")
    result = invoke(config_dir, fake_runner, monkeypatch, ["ls", "--context", "remote1"])
    assert result.exit_code == 0, result.stderr
    assert "[remote1]  ssh=dev-01  docker=rootless" in result.stdout
    assert "PROJECT" in result.stdout
    assert "myproj" in result.stdout
    assert "running" in result.stdout
