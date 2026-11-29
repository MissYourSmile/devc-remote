from __future__ import annotations

import json

from click.testing import CliRunner

from devc_remote.cli import cli


def test_missing_settings_json_error(tmp_path):
    result = CliRunner().invoke(
        cli, ["--config-dir", str(tmp_path / "missing"), "ls", "--contexts", "--json"]
    )
    assert result.exit_code == 2
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert payload["error"]["code"] == "SETTINGS_NOT_FOUND"


def test_unknown_context_json_error(config_dir):
    result = CliRunner().invoke(
        cli,
        ["--config-dir", str(config_dir), "ls", "--context", "nope", "--json"],
    )
    assert result.exit_code == 4
    payload = json.loads(result.stdout)
    assert payload["error"]["code"] == "CONTEXT_NOT_FOUND"


def test_version_option():
    result = CliRunner().invoke(cli, ["--version"])
    assert result.exit_code == 0
    assert result.stdout.strip() == "devc-remote, version 0.1.0"


def test_help_lists_commands():
    result = CliRunner().invoke(cli, ["--help"])
    assert result.exit_code == 0
    for command in ("ls", "status", "up", "down", "build", "completion"):
        assert command in result.stdout
