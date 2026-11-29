from __future__ import annotations

import click
import pytest
from click.testing import CliRunner
from conftest import base_settings, write_settings

from devc_remote.cli import cli
from devc_remote.commands.common import complete_contexts, complete_projects
from devc_remote.completion import SHELLS, script_for


@pytest.mark.parametrize("shell", SHELLS)
def test_script_for_each_shell(shell):
    script = script_for(shell)
    assert f"{shell}_source" in script
    assert "devc-remote" in script


def test_completion_command_bash():
    result = CliRunner().invoke(cli, ["completion", "bash"])
    assert result.exit_code == 0
    assert "_DEVC_REMOTE_COMPLETE=bash_source" in result.stdout


def test_completion_command_rejects_unknown_shell():
    result = CliRunner().invoke(cli, ["completion", "tcsh"])
    assert result.exit_code != 0


def test_dynamic_completion_callbacks(tmp_path):
    write_settings(
        tmp_path,
        base_settings(
            context_overrides={
                "projects": {"myproj": "~/code/myproj", "api": "~/code/api"}
            }
        ),
    )
    ctx = click.Context(click.Command("devc-remote"))
    ctx.params = {"config_dir": str(tmp_path), "context_name": "remote1"}
    assert complete_contexts(ctx, None, "re") == ["remote1"]
    assert complete_contexts(ctx, None, "zzz") == []
    assert complete_projects(ctx, None, "m") == ["myproj"]
    assert complete_projects(ctx, None, "") == ["myproj", "api"]


def test_completion_callbacks_are_tolerant(tmp_path):
    ctx = click.Context(click.Command("devc-remote"))
    ctx.params = {"config_dir": str(tmp_path)}
    assert complete_contexts(ctx, None, "") == []
    assert complete_projects(ctx, None, "") == []
