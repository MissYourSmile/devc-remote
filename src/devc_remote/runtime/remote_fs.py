"""Remote (or local) filesystem helpers and the ``Remote`` façade.

For SSH targets, files are written with stdin (``cat > "$1"``) so remote paths
never get concatenated into a shell string. For ``mode: "local"`` the same
operations use ``pathlib`` directly, so no shell or sshd is involved.
Newlines are always LF.
"""

from __future__ import annotations

import getpass
import os
from pathlib import Path
from typing import IO, Any, Mapping, Sequence

from ..errors import RemoteCommandError
from .runner import Result


class Remote:
    def __init__(self, executor: Any) -> None:
        self.executor = executor
        self.path_module = executor.path_module
        self._home: str | None = None

    # -- construction -------------------------------------------------------

    @property
    def ssh(self):
        return self.executor.ssh

    @property
    def docker(self):
        return self.executor.docker

    @property
    def is_local(self) -> bool:
        return bool(self.executor.is_local)

    def with_docker(self, docker) -> "Remote":
        return Remote(self.executor.with_docker(docker))

    # -- generic execution --------------------------------------------------

    def run(
        self,
        argv: Sequence[str],
        *,
        input: bytes | None = None,
        timeout: float | None | object = ...,
        env: Mapping[str, str] | None = None,
        stream: bool = False,
        stderr: IO[bytes] | None = None,
    ) -> Result:
        return self.executor.run(
            argv,
            input=input,
            timeout=timeout,
            env=env,
            stream=stream,
            stderr=stderr,
        )

    def sh(
        self,
        script: str,
        *args: str,
        env: Mapping[str, str] | None = None,
        input: bytes | None = None,
    ) -> Result:
        return self.executor.run(
            ["sh", "-c", script, "devc-remote-sh", *args],
            input=input,
            env=env,
        )

    # -- identity -----------------------------------------------------------

    def home(self) -> str:
        if self._home is None:
            if self.is_local:
                self._home = str(Path.home())
            else:
                result = self.sh('printf %s "$HOME"', env={})
                if not result.ok or not result.text().strip():
                    raise RemoteCommandError(
                        "failed to resolve remote $HOME",
                        argv=result.argv,
                        returncode=result.returncode,
                        stderr=result.stderr,
                    )
                self._home = result.text().strip()
        return self._home

    def login_user(self) -> str:
        if self.is_local:
            return getpass.getuser()
        result = self.sh("id -un", env={})
        if not result.ok or not result.text().strip():
            raise RemoteCommandError(
                "failed to resolve remote login user",
                argv=result.argv,
                returncode=result.returncode,
                stderr=result.stderr,
            )
        return result.text().strip()

    def expand_path(self, path: str) -> str:
        """Expand a leading ``~`` against the login home."""
        if path == "~":
            return self.home()
        if path.startswith(("~/", "~\\")):
            return self.path_module.normpath(
                self.path_module.join(self.home(), path[2:])
            )
        return path

    # -- files --------------------------------------------------------------

    def read_file(self, path: str) -> bytes:
        target = self.expand_path(path)
        if self.is_local:
            try:
                return Path(target).read_bytes()
            except OSError as exc:
                raise RemoteCommandError(
                    f"failed to read local file {path}: {exc}"
                ) from exc
        result = self.sh('cat "$1"', target, env={})
        if not result.ok:
            raise RemoteCommandError(
                f"failed to read remote file {path}",
                argv=result.argv,
                returncode=result.returncode,
                stderr=result.stderr,
            )
        return result.stdout

    def write_file(self, path: str, data: bytes, mode: int = 0o600) -> None:
        target = self.expand_path(path)
        if self.is_local:
            destination = Path(target)
            try:
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(data)
                try:
                    os.chmod(destination, mode)
                except OSError:
                    pass
            except OSError as exc:
                raise RemoteCommandError(
                    f"failed to write local file {path}: {exc}"
                ) from exc
            return

        umask = 0o777 & ~mode
        script = (
            f"umask {umask:o}; "
            'd=$(dirname "$1"); '
            'mkdir -p "$d"; '
            'chmod 755 "$d" 2>/dev/null || true; '
            'cat > "$1"; '
            f'chmod {mode:o} "$1"'
        )
        result = self.sh(script, target, env={}, input=data)
        if result.returncode != 0:
            raise RemoteCommandError(
                f"failed to write remote file {path}",
                argv=result.argv,
                returncode=result.returncode,
                stderr=result.stderr,
            )

    def mkdir(self, path: str) -> None:
        target = self.expand_path(path)
        if self.is_local:
            try:
                Path(target).mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise RemoteCommandError(
                    f"failed to create local directory {path}: {exc}"
                ) from exc
            return
        result = self.run(["mkdir", "-p", target], env={})
        if not result.ok:
            raise RemoteCommandError(
                f"failed to create remote directory {path}",
                argv=result.argv,
                returncode=result.returncode,
                stderr=result.stderr,
            )

    def exists(self, path: str) -> bool:
        target = self.expand_path(path)
        if self.is_local:
            return Path(target).exists()
        result = self.sh('test -e "$1"', target, env={})
        return result.returncode == 0

    def is_file(self, path: str) -> bool:
        target = self.expand_path(path)
        if self.is_local:
            return Path(target).is_file()
        result = self.sh('test -f "$1"', target, env={})
        return result.returncode == 0

    def remove_file(self, path: str) -> None:
        target = self.expand_path(path)
        if self.is_local:
            try:
                Path(target).unlink(missing_ok=True)
            except OSError as exc:
                raise RemoteCommandError(
                    f"failed to remove local file {path}: {exc}"
                ) from exc
            return
        result = self.run(["rm", "-f", target], env={})
        if not result.ok:
            raise RemoteCommandError(
                f"failed to remove remote file {path}",
                argv=result.argv,
                returncode=result.returncode,
                stderr=result.stderr,
            )
