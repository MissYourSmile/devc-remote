"""Exceptions and exit codes for devc-remote.

Exit codes (see design §14.2):

===== ==========================================
0     success
2     configuration error / unsupported config
3     prerequisite failure (ssh/docker/devcontainer)
4     not found (context/project/container)
5     resource conflict (port range exhausted)
6     remote command failed
10    internal error
===== ==========================================
"""

from __future__ import annotations

from typing import Sequence


class DevcRemoteError(Exception):
    code = "ERROR"
    exit_code = 10

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        exit_code: int | None = None,
        context: str | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code
        if exit_code is not None:
            self.exit_code = exit_code
        self.context = context

    def to_dict(self) -> dict:
        payload: dict = {"code": self.code, "message": self.message}
        if self.context is not None:
            payload["context"] = self.context
        return payload


class ConfigError(DevcRemoteError):
    code = "CONFIG_ERROR"
    exit_code = 2


class PrerequisiteError(DevcRemoteError):
    code = "PREREQUISITE_FAILED"
    exit_code = 3


class NotFoundError(DevcRemoteError):
    code = "NOT_FOUND"
    exit_code = 4


class ConflictError(DevcRemoteError):
    code = "CONFLICT"
    exit_code = 5


class RemoteCommandError(DevcRemoteError):
    code = "REMOTE_COMMAND_FAILED"
    exit_code = 6

    def __init__(
        self,
        message: str,
        *,
        argv: Sequence[str] | None = None,
        returncode: int | None = None,
        stderr: str | bytes | None = None,
        stdout: str | bytes | None = None,
        context: str | None = None,
        code: str | None = None,
        exit_code: int | None = None,
    ) -> None:
        super().__init__(message, code=code, exit_code=exit_code, context=context)
        self.argv = list(argv or [])
        self.returncode = returncode
        self.stderr = _as_text(stderr)
        self.stdout = _as_text(stdout)


class InternalError(DevcRemoteError):
    code = "INTERNAL_ERROR"
    exit_code = 10


def _as_text(value: str | bytes | None) -> str | None:
    if value is None:
        return None
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return value
