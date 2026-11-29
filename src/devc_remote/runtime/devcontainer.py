"""``devcontainer`` CLI invocation and result parsing."""

from __future__ import annotations

import json
import sys
from typing import IO, Mapping

from ..errors import PrerequisiteError, RemoteCommandError
from .remote_fs import Remote

_CLI_SEARCH_SCRIPT = (
    'for p in "$HOME/.devcontainers/bin/devcontainer" '
    '"$HOME/.devc-remote/bin/devcontainer"; do '
    'if [ -x "$p" ]; then printf %s "$p"; exit 0; fi; done; exit 1'
)


def resolve_cli(remote: Remote, configured: str | None = None) -> str:
    if configured:
        return configured

    which = remote.sh("command -v devcontainer", env={})
    if which.ok:
        first = next(
            (line.strip() for line in which.text().splitlines() if line.strip()), ""
        )
        if first:
            return first

    fallback = remote.sh(_CLI_SEARCH_SCRIPT, env={})
    if fallback.ok:
        candidate = fallback.text().strip()
        if candidate:
            return candidate

    location = "on this machine" if remote.is_local else "on the SSH target"
    path_hint = "PATH" if remote.is_local else "non-login PATH"
    raise PrerequisiteError(
        f"devcontainer CLI not found {location}. Install it with: "
        "curl -fsSL https://raw.githubusercontent.com/devcontainers/cli/main/"
        f"scripts/install.sh | sh, then set devcontainer.cli if it is not on the {path_hint}.",
        code="DEVCONTAINER_NOT_FOUND",
    )


def version(remote: Remote, cli: str) -> str:
    result = remote.run([cli, "--version"], timeout=30, env={})
    if not result.ok:
        raise PrerequisiteError(
            f"devcontainer CLI at {cli} is not usable: {result.error_text().strip()[:300]}",
            code="DEVCONTAINER_NOT_FOUND",
        )
    return result.text().strip()


def up(
    remote: Remote,
    cli: str,
    *,
    workspace: str,
    config_path: str,
    labels: Mapping[str, str],
    buildkit: str = "auto",
    no_cache: bool = False,
    stderr: IO[bytes] | None = None,
) -> dict:
    argv = [
        cli,
        "up",
        "--workspace-folder",
        workspace,
        "--override-config",
        config_path,
    ]
    for key, value in labels.items():
        argv += ["--id-label", f"{key}={value}"]
    if buildkit == "never":
        argv += ["--buildkit", "never"]
    if no_cache:
        argv += ["--build-no-cache"]

    if stderr is None:
        try:
            stderr = sys.stderr.buffer
        except AttributeError:  # pragma: no cover - unusual stdout replacement
            stderr = None
    result = remote.run(argv, timeout=None, stream=True, stderr=stderr)
    if not result.ok:
        raise RemoteCommandError(
            "devcontainer up failed",
            argv=result.argv,
            returncode=result.returncode,
            stderr=result.stderr,
            stdout=result.stdout,
        )
    payload = parse_last_json(result.text())
    outcome = payload.get("outcome")
    if outcome is not None and outcome != "success":
        raise RemoteCommandError(
            f"devcontainer up returned outcome={outcome!r}: "
            f"{payload.get('message') or payload.get('description') or ''}".strip(),
            argv=result.argv,
            returncode=result.returncode,
            stderr=result.stderr,
            stdout=result.stdout,
        )
    return payload


def build(
    remote: Remote,
    cli: str,
    *,
    workspace: str,
    config_path: str,
    image_name: str,
    buildkit: str = "auto",
    no_cache: bool = False,
    stderr: IO[bytes] | None = None,
) -> dict:
    argv = [
        cli,
        "build",
        "--workspace-folder",
        workspace,
        "--config",
        config_path,
        "--image-name",
        image_name,
    ]
    if no_cache:
        argv += ["--no-cache"]
    if buildkit == "never":
        argv += ["--buildkit", "never"]

    if stderr is None:
        try:
            stderr = sys.stderr.buffer
        except AttributeError:  # pragma: no cover
            stderr = None
    result = remote.run(argv, timeout=None, stream=True, stderr=stderr)
    if not result.ok:
        raise RemoteCommandError(
            "devcontainer build failed",
            argv=result.argv,
            returncode=result.returncode,
            stderr=result.stderr,
            stdout=result.stdout,
        )
    return parse_last_json(result.text())


def parse_last_json(text: str) -> dict:
    text = text.strip()
    if not text:
        raise RemoteCommandError("devcontainer CLI did not return a JSON result")
    try:
        whole = json.loads(text)
        if isinstance(whole, dict):
            return whole
    except json.JSONDecodeError:
        pass
    for line in reversed(text.splitlines()):
        line = line.strip()
        if not line:
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            return value
    raise RemoteCommandError(
        "devcontainer CLI did not return a JSON result on stdout"
    )
