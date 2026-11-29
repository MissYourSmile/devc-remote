from __future__ import annotations

import json
from pathlib import Path

from click.testing import CliRunner

from devc_remote.cli import cli


def invoke(runner: CliRunner, config_dir: Path, fake_runner, monkeypatch, args, env=None):
    monkeypatch.setattr("devc_remote.cli.SubprocessRunner", lambda: fake_runner)
    return runner.invoke(
        cli,
        ["--config-dir", str(config_dir), *args],
        catch_exceptions=False,
        env=env or {},
    )


def seed_devcontainer(target, workspace: str = "/home/alice/code/myproj") -> str:
    path = f"{workspace}/.devcontainer/devcontainer.json"
    target.files[path] = (
        '{\n'
        '  // project config\n'
        '  "name": "myproj",\n'
        '  "build": { "dockerfile": "Dockerfile", "context": ".." },\n'
        '  "postCreateCommand": "make setup",\n'
        "}\n"
    ).encode()
    return path


def test_up_dry_run_json(config_dir, fake_target, fake_runner, monkeypatch):
    seed_devcontainer(fake_target)
    runner = CliRunner()
    result = invoke(
        runner,
        config_dir,
        fake_runner,
        monkeypatch,
        ["up", "myproj", "--context", "remote1", "--dry-run", "--json"],
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["dry_run"] is True
    assert payload["context"] == "remote1"
    assert payload["project"] == "myproj"
    assert payload["owner"] == "alice"
    assert payload["ssh_port"] == 22100
    assert payload["devcontainer_config"].endswith(".devcontainer/devcontainer.json")
    config = payload["config"]
    assert config["runArgs"] == ["-p", "127.0.0.1:22100:2222"]
    assert "ghcr.io/devcontainers/features/sshd:1" in config["features"]
    assert any(
        "target=/etc/devc-remote" in mount for mount in config["mounts"]
    )
    assert isinstance(config["postStartCommand"], str)
    assert config["postStartCommand"].startswith("mkdir -p ~/.ssh; ")
    assert "cp /etc/devc-remote/authorized_keys" in config["postStartCommand"]
    assert payload["remote_argv"][-1].startswith("env DOCKER_CONTEXT=rootless ")
    assert "--override-config" in payload["remote_argv"][-1]


def test_up_dry_run_human_golden(config_dir, fake_target, fake_runner, monkeypatch):
    seed_devcontainer(fake_target)
    runner = CliRunner()
    result = invoke(
        runner,
        config_dir,
        fake_runner,
        monkeypatch,
        ["up", "myproj", "--context", "remote1", "--dry-run"],
    )
    assert result.exit_code == 0, result.output
    golden = Path(__file__).parent / "golden" / "up_dry_run.txt"
    import os

    if os.environ.get("UPDATE_GOLDEN"):
        golden.parent.mkdir(parents=True, exist_ok=True)
        golden.write_text(result.stdout, encoding="utf-8")
    expected = golden.read_text("utf-8")
    assert result.stdout == expected


def _dry_run_payload(config_dir, fake_target, fake_runner, monkeypatch):
    seed_devcontainer(fake_target)
    runner = CliRunner()
    result = invoke(
        runner,
        config_dir,
        fake_runner,
        monkeypatch,
        ["up", "myproj", "--context", "remote1", "--dry-run", "--json"],
    )
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


def test_up_creates_container_writes_state_and_ssh_config(
    config_dir, fake_target, fake_runner, monkeypatch, ssh_isolation
):
    payload = _dry_run_payload(config_dir, fake_target, fake_runner, monkeypatch)
    digest = payload["config_hash"]
    generated = payload["generated_config"]
    lock_file = generated.rsplit("/", 1)[0] + "/devcontainer-lock.json"
    fake_target.files[lock_file] = b"{}"
    fake_runner.calls.clear()

    result = invoke(
        CliRunner(),
        config_dir,
        fake_runner,
        monkeypatch,
        ["up", "myproj", "--context", "remote1", "--json"],
    )
    assert result.exit_code == 0, result.output
    up_payload = json.loads(result.stdout)
    assert up_payload["ok"] is True
    assert up_payload["action"] == "create"
    assert up_payload["container_id"] == "cid1234567890"
    assert up_payload["ssh_host"] == "devc-remote-remote1-myproj"
    assert up_payload["ssh_port"] == 22100
    assert up_payload["ssh_user"] == "vscode"

    authorized = "/home/alice/.devc-remote/alice/authorized_keys"
    assert fake_target.files[authorized].decode().startswith("ssh-ed25519 ")
    assert not any("tmp/alice" in path for path in fake_target.files)
    assert lock_file not in fake_target.files

    generated = ssh_isolation / "devc-remote" / "config"
    text = generated.read_text("utf-8")
    assert "# >>> devc-remote:remote1/myproj >>>" in text
    assert "Host devc-remote-remote1-myproj" in text
    assert "ProxyJump alice@dev-01" in text
    assert "User vscode" in text
    assert "Port 22100" in text
    assert "\r" not in text

    main = ssh_isolation / "config"
    assert "Include devc-remote/config" in main.read_text("utf-8")
    assert digest in " ".join(fake_runner.remote_commands)


def test_up_reuses_running_container(
    config_dir, fake_target, fake_runner, monkeypatch, ssh_isolation
):
    payload = _dry_run_payload(config_dir, fake_target, fake_runner, monkeypatch)
    fake_target.add_container(
        cid="reuse123456",
        project="myproj",
        workspace="/home/alice/code/myproj",
        config_hash=payload["config_hash"],
        ssh_port=22105,
    )
    fake_runner.calls.clear()

    result = invoke(
        CliRunner(),
        config_dir,
        fake_runner,
        monkeypatch,
        ["up", "myproj", "--context", "remote1", "--json"],
    )
    assert result.exit_code == 0, result.output
    out = json.loads(result.stdout)
    assert out["action"] == "reuse"
    assert out["ssh_port"] == 22105
    assert out["workspace"] == "/workspaces/myproj"
    assert out["zed_url"].endswith("/workspaces/myproj")
    assert not any("devcontainer up" in cmd for cmd in fake_runner.remote_commands)


def test_up_rebuilds_when_hash_changes(
    config_dir, fake_target, fake_runner, monkeypatch, ssh_isolation
):
    fake_target.add_container(
        cid="stale1234567",
        project="myproj",
        workspace="/home/alice/code/myproj",
        config_hash="deadbeef0000",
        ssh_port=22106,
    )
    seed_devcontainer(fake_target)
    fake_runner.calls.clear()

    result = invoke(
        CliRunner(),
        config_dir,
        fake_runner,
        monkeypatch,
        ["up", "myproj", "--context", "remote1", "--json"],
    )
    assert result.exit_code == 0, result.output
    out = json.loads(result.stdout)
    assert out["action"] == "rebuild"
    assert "docker rm -f stale1234567" in " ".join(fake_runner.remote_commands)


def test_up_starts_stopped_container_with_same_hash(
    config_dir, fake_target, fake_runner, monkeypatch, ssh_isolation
):
    payload = _dry_run_payload(config_dir, fake_target, fake_runner, monkeypatch)
    fake_target.add_container(
        cid="stopped12345",
        project="myproj",
        workspace="/home/alice/code/myproj",
        config_hash=payload["config_hash"],
        state="exited",
        ssh_port=22107,
    )
    fake_runner.calls.clear()

    result = invoke(
        CliRunner(),
        config_dir,
        fake_runner,
        monkeypatch,
        ["up", "myproj", "--context", "remote1", "--json"],
    )
    assert result.exit_code == 0, result.output
    out = json.loads(result.stdout)
    assert out["action"] == "start"
    assert "docker rm -f stopped12345" not in " ".join(fake_runner.remote_commands)
    assert any("devcontainer up" in cmd for cmd in fake_runner.remote_commands)


def test_up_retries_on_port_conflict(
    config_dir, fake_target, fake_runner, monkeypatch, ssh_isolation
):
    seed_devcontainer(fake_target)
    fake_target.up_fail_times = 1
    result = invoke(
        CliRunner(),
        config_dir,
        fake_runner,
        monkeypatch,
        ["up", "myproj", "--context", "remote1", "--json"],
    )
    assert result.exit_code == 0, result.output
    out = json.loads(result.stdout)
    assert out["ssh_port"] == 22101


def test_up_keep_generated(config_dir, fake_target, fake_runner, monkeypatch, ssh_isolation):
    seed_devcontainer(fake_target)
    result = invoke(
        CliRunner(),
        config_dir,
        fake_runner,
        monkeypatch,
        ["up", "myproj", "--context", "remote1", "--keep-generated", "--json"],
    )
    assert result.exit_code == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["generated_config"] in fake_target.files


def test_up_no_ssh_config(config_dir, fake_target, fake_runner, monkeypatch, ssh_isolation):
    seed_devcontainer(fake_target)
    result = invoke(
        CliRunner(),
        config_dir,
        fake_runner,
        monkeypatch,
        ["up", "myproj", "--context", "remote1", "--no-ssh-config", "--json"],
    )
    assert result.exit_code == 0, result.stderr
    assert not (ssh_isolation / "devc-remote" / "config").exists()
    assert not (ssh_isolation / "config").exists()


def test_up_failure_keeps_generated_config(
    config_dir, fake_target, fake_runner, monkeypatch, ssh_isolation
):
    seed_devcontainer(fake_target)
    fake_target.up_fail_times = 5
    result = invoke(
        CliRunner(),
        config_dir,
        fake_runner,
        monkeypatch,
        ["up", "myproj", "--context", "remote1"],
    )
    assert result.exit_code == 6
    assert any("tmp/alice" in path for path in fake_target.files)
    assert "generated config kept" in result.stderr


def test_up_warns_on_container_user_mismatch(
    config_dir, fake_target, fake_runner, monkeypatch, ssh_isolation
):
    seed_devcontainer(fake_target)
    fake_target.devcontainer_up_result = {
        "outcome": "success",
        "containerId": "cid1234567890",
        "remoteUser": "node",
        "remoteWorkspaceFolder": "/workspaces/myproj",
    }
    result = invoke(
        CliRunner(),
        config_dir,
        fake_runner,
        monkeypatch,
        ["up", "myproj", "--context", "remote1", "--json"],
    )
    assert result.exit_code == 0, result.stderr
    assert "differs" in result.stderr
