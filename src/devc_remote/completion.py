"""``completion`` command and completion scripts for four shells."""

from __future__ import annotations

import click

SHELLS = ("bash", "zsh", "fish", "powershell")


def script_for(shell: str) -> str:
    if shell == "bash":
        return 'eval "$(_DEVC_REMOTE_COMPLETE=bash_source devc-remote)"'
    if shell == "zsh":
        return 'eval "$(_DEVC_REMOTE_COMPLETE=zsh_source devc-remote)"'
    if shell == "fish":
        return "_DEVC_REMOTE_COMPLETE=fish_source devc-remote | source"
    if shell == "powershell":
        return (
            "$env:_DEVC_REMOTE_COMPLETE = 'powershell_source'\n"
            "devc-remote | Out-String | Invoke-Expression\n"
            "Remove-Item Env:_DEVC_REMOTE_COMPLETE"
        )
    raise click.BadParameter(f"unsupported shell: {shell}")


@click.command("completion")
@click.argument("shell", type=click.Choice(SHELLS, case_sensitive=False))
def completion(shell: str) -> None:
    """Print the activation snippet for SHELL."""
    click.echo(script_for(shell.lower()))
