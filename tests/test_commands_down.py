from __future__ import annotations

import json

from click.testing import CliRunner

from devc_remote.cli import cli
from devc_remote.runtime import ssh_config


def invoke(config_dir, fake_runner, monkeypatch, args):
    monkeypatch.setattr("devc_remote.cli.SubprocessRunner", lambda: fake_runner)
    return CliRunner().invoke(
        cli, ["--config-dir", str(config_dir), *args], catch_exceptions=False
    )


def write_block(ssh_dir, port=22100):
    config = ssh_dir / "devc-remote" / "config"
    block = ssh_config.render_block(
        key="remote1/myproj",
        alias="devc-remote-remote1-myproj",
        hostname="127.0.0.1",
        port=port,
        user="vscode",
        proxy_jump="alice@dev-01",
        forward_agent=True,
    )
    ssh_config.upsert_block(config, key="remote1/myproj", block=block)
    known_hosts = ssh_dir / "devc-remote" / "known_hosts"
    known_hosts.parent.mkdir(parents=True, exist_ok=True)
    known_hosts.write_text(f"[127.0.0.1]:{port} ssh-ed25519 AAAA\n")
    return config, known_hosts


def test_down_removes_container_and_ssh_config(
    config_dir, fake_target, fake_runner, monkeypatch, ssh_isolation
):
    fake_target.add_container(cid="abcdef123456", project="myproj", ssh_port=22100)
    config, known_hosts = write_block(ssh_isolation)

    result = invoke(
        config_dir,
        fake_runner,
        monkeypatch,
        ["down", "myproj", "--context", "remote1", "--json"],
    )
    assert result.exit_code == 0, result.stderr
    payload = json.loads(result.stdout)
    assert len(payload["removed"]) == 1
    assert payload["not_found"] is False
    assert fake_target.containers == []
    assert "devc-remote:remote1/myproj" not in config.read_text()
    assert "22100" not in known_hosts.read_text()


def test_down_stop_only_keeps_container_and_ssh_config(
    config_dir, fake_target, fake_runner, monkeypatch, ssh_isolation
):
    fake_target.add_container(cid="abcdef123456", project="myproj", ssh_port=22100)
    config, _ = write_block(ssh_isolation)

    result = invoke(
        config_dir,
        fake_runner,
        monkeypatch,
        ["down", "myproj", "--context", "remote1", "--stop-only", "--json"],
    )
    assert result.exit_code == 0, result.stderr
    payload = json.loads(result.stdout)
    assert len(payload["stopped"]) == 1
    assert payload["removed"] == []
    assert fake_target.containers[0]["state"] == "exited"
    assert "devc-remote:remote1/myproj" in config.read_text()
    assert any("docker stop abcdef123456" in cmd for cmd in fake_runner.remote_commands)


def test_down_absent_is_success(
    config_dir, fake_target, fake_runner, monkeypatch, ssh_isolation
):
    config, _ = write_block(ssh_isolation)
    result = invoke(
        config_dir,
        fake_runner,
        monkeypatch,
        ["down", "myproj", "--context", "remote1", "--json"],
    )
    assert result.exit_code == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["not_found"] is True
    assert payload["removed"] == []
    assert "devc-remote:remote1/myproj" not in config.read_text()


def test_down_rm_image(config_dir, fake_target, fake_runner, monkeypatch, ssh_isolation):
    fake_target.add_container(
        cid="abcdef123456", project="myproj", image="devc-remote/remote1/myproj:latest"
    )
    result = invoke(
        config_dir,
        fake_runner,
        monkeypatch,
        ["down", "myproj", "--context", "remote1", "--rm-image", "--json"],
    )
    assert result.exit_code == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["images_removed"] == ["devc-remote/remote1/myproj:latest"]
    assert any(
        "docker rmi devc-remote/remote1/myproj:latest" in cmd
        for cmd in fake_runner.remote_commands
    )


def test_down_all(config_dir, fake_target, fake_runner, monkeypatch, ssh_isolation):
    fake_target.add_container(cid="aaaa123456", project="myproj")
    fake_target.add_container(cid="bbbb123456", project="api")
    result = invoke(
        config_dir,
        fake_runner,
        monkeypatch,
        ["down", "--all", "--context", "remote1", "--json"],
    )
    assert result.exit_code == 0, result.stderr
    payload = json.loads(result.stdout)
    assert len(payload["removed"]) == 2
    assert fake_target.containers == []
