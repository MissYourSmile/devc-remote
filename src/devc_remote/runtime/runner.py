"""Command runner abstraction.

Everything goes through :class:`CommandRunner` so tests can inject a fake and
never touch real SSH or Docker.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import IO, Protocol, Sequence


@dataclass
class Result:
    argv: list[str] = field(default_factory=list)
    returncode: int = 0
    stdout: bytes = b""
    stderr: bytes = b""
    timed_out: bool = False

    @property
    def ok(self) -> bool:
        return self.returncode == 0 and not self.timed_out

    def text(self) -> str:
        return self.stdout.decode("utf-8", "replace")

    def error_text(self) -> str:
        return self.stderr.decode("utf-8", "replace")


class CommandRunner(Protocol):
    def run(
        self,
        argv: Sequence[str],
        *,
        input: bytes | None = None,
        timeout: float | None = None,
        capture: bool = True,
        env: Mapping[str, str] | None = None,
    ) -> Result: ...

    def run_stream(
        self,
        argv: Sequence[str],
        *,
        input: bytes | None = None,
        timeout: float | None = None,
        stderr: IO[bytes] | None = None,
        env: Mapping[str, str] | None = None,
    ) -> Result: ...


class SubprocessRunner:
    """Run local processes with ``subprocess`` (no ``shell=True``)."""

    def _env(self, env: Mapping[str, str] | None) -> dict[str, str] | None:
        if not env:
            return None
        return {**os.environ, **env}

    def run(
        self,
        argv: Sequence[str],
        *,
        input: bytes | None = None,
        timeout: float | None = None,
        capture: bool = True,
        env: Mapping[str, str] | None = None,
    ) -> Result:
        args = [str(a) for a in argv]
        try:
            completed = subprocess.run(
                args,
                input=input,
                stdout=subprocess.PIPE if capture else None,
                stderr=subprocess.PIPE if capture else None,
                timeout=timeout,
                check=False,
                env=self._env(env),
            )
        except FileNotFoundError as exc:
            return Result(argv=args, returncode=127, stderr=str(exc).encode())
        except subprocess.TimeoutExpired:
            return Result(argv=args, returncode=-1, stderr=b"command timed out", timed_out=True)
        return Result(
            argv=args,
            returncode=completed.returncode,
            stdout=completed.stdout or b"",
            stderr=completed.stderr or b"",
        )

    def run_stream(
        self,
        argv: Sequence[str],
        *,
        input: bytes | None = None,
        timeout: float | None = None,
        stderr: IO[bytes] | None = None,
        env: Mapping[str, str] | None = None,
    ) -> Result:
        """Run while forwarding the child's stderr incrementally.

        ``timeout`` is accepted for interface compatibility; streaming commands
        (``devcontainer up/build``) intentionally do not have a deadline.
        """
        args = [str(a) for a in argv]
        try:
            proc = subprocess.Popen(
                args,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=self._env(env),
            )
        except FileNotFoundError as exc:
            return Result(argv=args, returncode=127, stderr=str(exc).encode())

        assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
        try:
            if input is not None:
                proc.stdin.write(input)
            proc.stdin.close()
        except (BrokenPipeError, OSError):
            pass

        stdout_chunks: list[bytes] = []

        def read_stdout() -> None:
            stdout_chunks.append(proc.stdout.read())

        reader = threading.Thread(target=read_stdout, daemon=True)
        reader.start()

        err_chunks: list[bytes] = []
        for line in iter(proc.stderr.readline, b""):
            err_chunks.append(line)
            if stderr is not None:
                try:
                    stderr.write(line)
                    stderr.flush()
                except (BrokenPipeError, OSError):
                    pass
        proc.wait()
        reader.join()
        return Result(
            argv=args,
            returncode=proc.returncode or 0,
            stdout=stdout_chunks[0] if stdout_chunks else b"",
            stderr=b"".join(err_chunks),
        )


class VerboseRunner:
    """Wrap a runner and log every argv to stderr when verbose."""

    def __init__(self, inner: CommandRunner, stream: IO[str] | None = None) -> None:
        self.inner = inner
        self.stream = stream or sys.stderr

    def run(
        self,
        argv,
        *,
        input=None,
        timeout=None,
        capture=True,
        env: Mapping[str, str] | None = None,
    ) -> Result:
        self._log(argv, env)
        return self.inner.run(
            argv, input=input, timeout=timeout, capture=capture, env=env
        )

    def run_stream(
        self,
        argv,
        *,
        input=None,
        timeout=None,
        stderr=None,
        env: Mapping[str, str] | None = None,
    ) -> Result:
        self._log(argv, env)
        return self.inner.run_stream(
            argv, input=input, timeout=timeout, stderr=stderr, env=env
        )

    def _log(self, argv: Sequence[str], env: Mapping[str, str] | None = None) -> None:
        import shlex

        prefix = ""
        if env:
            prefix = " ".join(f"{key}={value}" for key, value in env.items()) + " "
        try:
            self.stream.write("+ " + prefix + shlex.join([str(a) for a in argv]) + "\n")
            self.stream.flush()
        except OSError:
            pass
