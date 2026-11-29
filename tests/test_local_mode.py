from __future__ import annotations

import json
from pathlib import Path

from click.testing import CliRunner
from conftest import write_settings

from devc_remote.cli import cli


def local_settings(tmp_path: Path, *, docker: dict | None = None) -> dict:
    context = {
        "context": "local",
        "mode": "local",
        "workspaceRoot": str(tmp_path / "code"),
        "owner": "alice",
        "containerUser": "vscode",
        "portRange": [22100, 22199],
        "projects": {"myproj": str(tmp_path / "code" / "myproj")},
    }
    if docker is not None:
        context["docker"] = docker
    return {
        "version": 1,
        "ssh": {"bindAddress": "127.0.0.1"},
        "remoteStateDir": "~/.devc-remote",
        "contexts": [context],
    }


def seed_local_devcontainer(tmp_path: Path, extra: str = "") -> str:
    path = tmp_path / "code" / "myproj" / ".devcontainer" / "devcontainer.json"
    path.parent.mkdir(parents=True)
    path.write_text(
        '{\n'
        '  "name": "myproj",\n'
        '  "build": { "dockerfile": "Dockerfile", "context": ".." }\n'
        f"{extra}"
        "}\n",
        encoding="utf-8",
    )
    return str(path)


def invoke(config_dir, fake_runner, monkeypatch, args):
    monkeypatch.setattr("devc_remote.cli.SubprocessRunner", lambda: fake_runner)
    return CliRunner().invoke(
        cli, ["--config-dir", str(config_dir), *args], catch_exceptions=False
    )


def setup_local(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    ssh_dir = tmp_path / "ssh"
    monkeypatch.setenv("DEVC_REMOTE_SSH_DIR", str(ssh_dir))
    config_dir = tmp_path / "config"
    write_settings(config_dir, local_settings(tmp_path, docker={"context": "rootless"}))
    return config_dir, ssh_dir


def test_local_up_runs_directly_without_ssh(
    tmp_path, fake_target, fake_runner, monkeypatch
):
    config_dir, ssh_dir = setup_local(tmp_path, monkeypatch)
    seed_local_devcontainer(tmp_path)

    result = invoke(config_dir, fake_runner, monkeypatch, ["up", "myproj", "--json"]
    )
    assert result.exit_code == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["mode"] == "local"
    assert payload["action"] == "create"
    assert payload["container_id"] == "cid1234567890"
    assert payload["ssh_host"] == "devc-remote-local-myproj"
    assert payload["ssh_port"] == 22100
    assert payload["ssh_user"] == "vscode"

    # No SSH invocation at all: every call is local (no ``--`` separator).
    assert all("--" not in call.argv for call in fake_runner.calls)
    assert any(call.env == {"DOCKER_CONTEXT": "rootless"} for call in fake_runner.calls)

    authorized = tmp_path / ".devc-remote" / "alice" / "authorized_keys"
    assert authorized.exists()
    assert authorized.read_bytes().startswith(b"ssh-ed25519 ")

    generated_dir = tmp_path / ".devc-remote" / "tmp" / "alice"
    assert not list(generated_dir.glob("*.json"))

    config_text = (ssh_dir / "devc-remote" / "config").read_text()
    assert "Host devc-remote-local-myproj" in config_text
    assert "HostName 127.0.0.1" in config_text
    assert "Port 22100" in config_text
    assert "User vscode" in config_text
    assert "ProxyJump" not in config_text
    assert "\r" not in config_text

    main = (ssh_dir / "config").read_text()
    assert "Include devc-remote/config" in main


def test_local_up_dry_run_uses_local_command(tmp_path, fake_target, fake_runner, monkeypatch):
    config_dir, _ = setup_local(tmp_path, monkeypatch)
    seed_local_devcontainer(tmp_path)

    result = invoke(
        config_dir,
        fake_runner,
        monkeypatch,
        ["up", "myproj", "--dry-run", "--json"],
    )
    assert result.exit_code == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["mode"] == "local"
    assert payload["ssh_port"] == 22100
    assert "ssh" not in payload["remote_argv"]
    assert payload["remote_argv"][0] == "env"
    assert "DOCKER_CONTEXT=rootless" in payload["remote_argv"]
    assert "up" in payload["remote_argv"]
    assert payload["config"]["runArgs"] == ["-p", "127.0.0.1:22100:2222"]

    # Dry run must not create local state or SSH config.
    assert not (tmp_path / ".devc-remote").exists()
    assert all("--" not in call.argv for call in fake_runner.calls)


def test_local_build_rewrites_paths_without_ssh(
    tmp_path, fake_target, fake_runner, monkeypatch
):
    config_dir, _ = setup_local(tmp_path, monkeypatch)
    seed_local_devcontainer(tmp_path)

    result = invoke(
        config_dir,
        fake_runner,
        monkeypatch,
        ["build", "myproj", "--keep-generated", "--json"],
    )
    assert result.exit_code == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["image"] == "devc-remote/local/myproj:latest"
    generated = Path(payload["generated_config"])
    assert generated.exists()

    config = json.loads(generated.read_text())
    assert config["build"]["dockerfile"] == str(
        tmp_path / "code" / "myproj" / ".devcontainer" / "Dockerfile"
    )
    assert config["build"]["context"] == str(tmp_path / "code" / "myproj")
    assert all("--" not in call.argv for call in fake_runner.calls)
    build_calls = [
        call.argv
        for call in fake_runner.calls
        if "build" in call.argv and "--config" in call.argv
    ]
    assert build_calls
    assert str(generated) in build_calls[0]


def test_ls_contexts_reports_local_mode(tmp_path, fake_runner, monkeypatch):
    config_dir = tmp_path / "config"
    write_settings(config_dir, local_settings(tmp_path))
    result = invoke(config_dir, fake_runner, monkeypatch, ["ls", "--contexts", "--json"]
    )
    assert result.exit_code == 0, result.stderr
    listing = json.loads(result.stdout)["contexts"][0]
    assert listing["context"] == "local"
    assert listing["mode"] == "local"
    assert listing["ssh_host"] == "local"
