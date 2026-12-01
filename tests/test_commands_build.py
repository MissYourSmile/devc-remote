from __future__ import annotations

import json

from click.testing import CliRunner

from devc_remote.cli import cli
from devc_remote.runtime.runner import Result


def invoke(config_dir, fake_runner, monkeypatch, args):
    monkeypatch.setattr("devc_remote.cli.SubprocessRunner", lambda: fake_runner)
    return CliRunner().invoke(
        cli, ["--config-dir", str(config_dir), *args], catch_exceptions=False
    )


def seed_build(target, workspace="/home/alice/code/myproj"):
    path = f"{workspace}/.devcontainer/devcontainer.json"
    target.files[path] = (
        "{\n"
        '  "name": "myproj",\n'
        '  "build": { "dockerfile": "Dockerfile", "context": ".." },\n'
        '  "runArgs": ["--init"]\n'
        "}\n"
    ).encode()
    return path


def seed_image_only(target, workspace="/home/alice/code/myproj"):
    path = f"{workspace}/.devcontainer/devcontainer.json"
    target.files[path] = b'{"image": "ubuntu:24.04"}\n'
    return path


def test_build_rewrites_paths_and_invokes_cli(
    config_dir, fake_target, fake_runner, monkeypatch
):
    seed_build(fake_target)
    result = invoke(
        config_dir,
        fake_runner,
        monkeypatch,
        ["build", "myproj", "--context", "remote1", "--keep-generated", "--json"],
    )
    assert result.exit_code == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    assert payload["image"] == "devc-remote/remote1/myproj:latest"
    assert payload["config_hash"]
    generated = payload["generated_config"]
    assert generated.startswith("/home/alice/.devc-remote/tmp/alice/")

    config = json.loads(fake_target.files[generated])
    assert config["build"]["dockerfile"] == (
        "/home/alice/code/myproj/.devcontainer/Dockerfile"
    )
    assert config["build"]["context"] == "/home/alice/code/myproj"
    assert "--init" in config["runArgs"]
    assert not any("2222" in arg for arg in config["runArgs"])
    feature_refs = [
        key for key in config["features"] if key.endswith(".devc-remote-features/user")
    ]
    assert feature_refs and feature_refs[0].startswith("../")
    assert not any(
        "authorized_keys" in path for path in fake_target.files
    )

    command = " ".join(fake_runner.remote_commands)
    assert "devcontainer build" in command
    assert f"--config {generated}" in command
    assert "--image-name devc-remote/remote1/myproj:latest" in command
    assert "--override-config" not in command


def test_build_removes_generated_config_on_success(
    config_dir, fake_target, fake_runner, monkeypatch
):
    seed_build(fake_target)
    result = invoke(
        config_dir,
        fake_runner,
        monkeypatch,
        ["build", "myproj", "--context", "remote1", "--json"],
    )
    assert result.exit_code == 0, result.stderr
    assert not any("tmp/alice" in path for path in fake_target.files)
    assert not any(".devc-remote-features" in path for path in fake_target.files)


def test_build_no_cache_flag(config_dir, fake_target, fake_runner, monkeypatch):
    seed_build(fake_target)
    result = invoke(
        config_dir,
        fake_runner,
        monkeypatch,
        ["build", "myproj", "--context", "remote1", "--no-cache", "--json"],
    )
    assert result.exit_code == 0, result.stderr
    assert any("--no-cache" in cmd for cmd in fake_runner.remote_commands)


def test_build_custom_image_name(config_dir, fake_target, fake_runner, monkeypatch):
    seed_build(fake_target)
    fake_target.devcontainer_build_result = {
        "outcome": "success",
        "imageName": "registry.local/me/proj:dev",
    }
    result = invoke(
        config_dir,
        fake_runner,
        monkeypatch,
        [
            "build",
            "myproj",
            "--context",
            "remote1",
            "--image-name",
            "registry.local/me/proj:dev",
            "--json",
        ],
    )
    assert result.exit_code == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["image"] == "registry.local/me/proj:dev"


def test_build_reported_image_list_is_normalized(
    config_dir, fake_target, fake_runner, monkeypatch
):
    seed_build(fake_target)
    fake_target.devcontainer_build_result = {
        "outcome": "success",
        "imageName": ["registry.local/me/proj:dev"],
    }
    result = invoke(
        config_dir,
        fake_runner,
        monkeypatch,
        ["build", "myproj", "--context", "remote1", "--json"],
    )
    assert result.exit_code == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["image"] == "registry.local/me/proj:dev"


def test_build_image_only_project_fails(config_dir, fake_target, fake_runner, monkeypatch):
    seed_image_only(fake_target)
    result = invoke(
        config_dir,
        fake_runner,
        monkeypatch,
        ["build", "myproj", "--context", "remote1", "--json"],
    )
    assert result.exit_code == 2
    payload = json.loads(result.stdout)
    assert payload["error"]["code"] == "NOTHING_TO_BUILD"


def test_build_failure_keeps_generated_config(
    config_dir, fake_target, fake_runner, monkeypatch
):
    seed_build(fake_target)
    fake_target.build_fail = Result(returncode=1, stderr=b"build failed: no space left")
    result = invoke(
        config_dir,
        fake_runner,
        monkeypatch,
        ["build", "myproj", "--context", "remote1"],
    )
    assert result.exit_code == 6
    assert any("tmp/alice" in path for path in fake_target.files)
    assert any(".devc-remote-features/user" in path for path in fake_target.files)
    assert "generated config kept" in result.stderr


def test_build_rejects_compose(config_dir, fake_target, fake_runner, monkeypatch):
    path = "/home/alice/code/myproj/.devcontainer/devcontainer.json"
    fake_target.files[path] = b'{"dockerComposeFile": "compose.yml"}\n'
    result = invoke(
        config_dir,
        fake_runner,
        monkeypatch,
        ["build", "myproj", "--context", "remote1", "--json"],
    )
    assert result.exit_code == 2
    payload = json.loads(result.stdout)
    assert payload["error"]["code"] == "COMPOSE_UNSUPPORTED"
