"""Click entry point."""

from __future__ import annotations

import json
import sys
import traceback
from pathlib import Path

import click

from . import __version__
from .commands import build as build_cmd
from .commands import down as down_cmd
from .commands import ls as ls_cmd
from .commands import status as status_cmd
from .commands import up as up_cmd
from .commands.common import AppContext
from .completion import completion
from .errors import DevcRemoteError, RemoteCommandError
from .runtime.runner import SubprocessRunner, VerboseRunner


class DevcGroup(click.Group):
    """Convert :class:`DevcRemoteError` into a stable exit code and message."""

    def invoke(self, ctx: click.Context):
        try:
            return super().invoke(ctx)
        except DevcRemoteError as exc:
            _render_error(ctx, exc)
            raise click.exceptions.Exit(exc.exit_code) from None


@click.group(
    cls=DevcGroup,
    context_settings={"help_option_names": ["-h", "--help"]},
    help="Manage dev containers on SSH-accessible Docker hosts.",
)
@click.option("--context", "-c", "context_name", default=None, help="Default context.")
@click.option(
    "--config-dir",
    "config_dir",
    type=click.Path(file_okay=False),
    default=None,
    help="Override the configuration directory.",
)
@click.option("--json", "json_mode", is_flag=True, default=False, help="Emit JSON.")
@click.option("--verbose", "-v", count=True, default=0, help="Print underlying commands.")
@click.option("--no-color", "no_color", is_flag=True, default=False, help="Disable color.")
@click.option("--timeout", type=float, default=None, help="SSH command timeout in seconds.")
@click.version_option(version=__version__, prog_name="devc-remote")
@click.pass_context
def cli(
    ctx: click.Context,
    context_name: str | None,
    config_dir: str | None,
    json_mode: bool,
    verbose: int,
    no_color: bool,
    timeout: float | None,
) -> None:
    runner = SubprocessRunner()
    if verbose:
        runner = VerboseRunner(runner)  # type: ignore[assignment]
    ctx.obj = AppContext(
        config_dir=Path(config_dir).expanduser() if config_dir else None,
        context_name=context_name,
        json_mode=json_mode,
        verbose=verbose,
        no_color=no_color,
        timeout=timeout,
        runner=runner,
    )


cli.add_command(ls_cmd.command, "ls")
cli.add_command(status_cmd.command, "status")
cli.add_command(up_cmd.command, "up")
cli.add_command(down_cmd.command, "down")
cli.add_command(build_cmd.command, "build")
cli.add_command(completion)


def _render_error(ctx: click.Context, exc: DevcRemoteError) -> None:
    root = ctx.find_root()
    app = root.obj if isinstance(root.obj, AppContext) else None
    json_mode = app.json_mode if app is not None else bool(ctx.params.get("json_mode"))
    if json_mode:
        payload = {"ok": False, "error": exc.to_dict()}
        click.echo(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        click.echo(f"error: {exc.message}", err=True)

    if app is not None and app.verbose and isinstance(exc, RemoteCommandError):
        if exc.stderr:
            click.echo("--- remote stderr (tail) ---", err=True)
            click.echo(exc.stderr[-4000:], err=True)


def _json_requested() -> bool:
    return "--json" in sys.argv or any(arg.startswith("--json=") for arg in sys.argv)


def main() -> None:
    try:
        cli.main(prog_name="devc-remote")
    except KeyboardInterrupt:  # pragma: no cover
        sys.exit(130)
    except SystemExit:
        raise
    except Exception as exc:  # unexpected: map to exit code 10
        if _json_requested():
            click.echo(
                json.dumps(
                    {
                        "ok": False,
                        "error": {"code": "INTERNAL_ERROR", "message": str(exc)},
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        else:
            click.echo(f"internal error: {exc}", err=True)
            if "-v" in sys.argv or "--verbose" in sys.argv:
                traceback.print_exc()
        sys.exit(10)


if __name__ == "__main__":  # pragma: no cover
    main()
