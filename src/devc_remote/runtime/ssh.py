"""SSH command construction and execution.

Important constraints baked in here:

* ``ssh -- host command``: ``--`` comes *before* the host.
* ``BatchMode=yes`` and ``ConnectTimeout=10``; never ControlMaster.
* the remote command is built with :func:`shlex.join` (no ``shell=True``).
* Docker connection info is injected explicitly as ``DOCKER_CONTEXT`` *or*
  ``DOCKER_HOST`` because non-login SSH shells do not read the user's profile.
"""

from __future__ import annotations

import os
import posixpath
import shlex
import sys
from typing import IO, Mapping, Sequence

from ..config.models import DockerConfig, SshConfig
from ..errors import PrerequisiteError
from .runner import CommandRunner, Result

CONNECT_TIMEOUT = 10

_SSH_FAILURE_MARKERS = (
    "ssh: connect to host",
    "connection timed out",
    "connection refused",
    "could not resolve hostname",
    "host key verification failed",
    "permission denied (publickey",
)


def resolve_ssh_client(ssh: SshConfig) -> str:
    if ssh.client_path:
        return ssh.client_path
    if os.name == "nt" or sys.platform.startswith("win"):
        system_root = os.environ.get("SystemRoot", r"C:\Windows")
        candidate = os.path.join(system_root, "System32", "OpenSSH", "ssh.exe")
        if os.path.exists(candidate):
            return candidate
        return "ssh.exe"
    return "ssh"


def resolve_ssh_add(ssh: SshConfig) -> str:
    if ssh.add_path:
        return ssh.add_path
    if os.name == "nt" or sys.platform.startswith("win"):
        system_root = os.environ.get("SystemRoot", r"C:\Windows")
        candidate = os.path.join(system_root, "System32", "OpenSSH", "ssh-add.exe")
        if os.path.exists(candidate):
            return candidate
        return "ssh-add.exe"
    return "ssh-add"


def docker_env(docker: DockerConfig) -> dict[str, str]:
    """Return the one Docker environment variable that should be injected.

    ``DOCKER_CONTEXT`` wins over ``DOCKER_HOST`` in the Docker CLI, so we never
    set both.
    """
    if docker.context:
        return {"DOCKER_CONTEXT": docker.context}
    if docker.host:
        return {"DOCKER_HOST": docker.host}
    return {}


def remote_command(argv: Sequence[str], env: Mapping[str, str] | None = None) -> str:
    command = [str(a) for a in argv]
    if env:
        command = ["env", *[f"{key}={value}" for key, value in env.items()], *command]
    return shlex.join(command)


def build_ssh_argv(
    ssh: SshConfig,
    argv: Sequence[str],
    env: Mapping[str, str] | None = None,
) -> list[str]:
    client = resolve_ssh_client(ssh)
    args: list[str] = [
        client,
        "-o",
        "BatchMode=yes",
        "-o",
        f"ConnectTimeout={CONNECT_TIMEOUT}",
    ]
    if ssh.port and ssh.port != 22:
        args += ["-p", str(ssh.port)]
    if ssh.user:
        args += ["-l", ssh.user]
    # ``--`` must precede the host, never follow it.
    args += ["--", ssh.host, remote_command(argv, env)]
    return args


def proxy_jump_target(ssh: SshConfig) -> str:
    host = ssh.host
    if ssh.user and "@" not in host:
        host = f"{ssh.user}@{host}"
    if ssh.port and ssh.port != 22:
        host = f"{host}:{ssh.port}"
    return host


class SshExecutor:
    """Execute argv on an SSH target and optionally forward stderr."""

    is_local = False
    path_module = posixpath

    def __init__(
        self,
        ssh: SshConfig,
        docker: DockerConfig,
        runner: CommandRunner,
        *,
        default_timeout: float | None = 30,
    ) -> None:
        self.ssh = ssh
        self.docker = docker
        self.runner = runner
        self.default_timeout = default_timeout
        self._home: str | None = None

    def with_docker(self, docker: DockerConfig) -> "SshExecutor":
        return SshExecutor(
            self.ssh,
            docker,
            self.runner,
            default_timeout=self.default_timeout,
        )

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
        effective_timeout = self.default_timeout if timeout is ... else timeout  # type: ignore[assignment]
        docker_vars = docker_env(self.docker) if env is None else dict(env)
        full_argv = build_ssh_argv(self.ssh, argv, docker_vars)
        if stream:
            result = self.runner.run_stream(
                full_argv,
                input=input,
                timeout=effective_timeout,  # type: ignore[arg-type]
                stderr=stderr,
            )
            _raise_on_ssh_failure(self.ssh, result)
            return result
        try:
            result = self.runner.run(
                full_argv,
                input=input,
                timeout=effective_timeout,  # type: ignore[arg-type]
                capture=True,
            )
        except TypeError:
            # Runners written against the minimal ``run(argv)`` interface.
            result = self.runner.run(full_argv)  # type: ignore[call-arg]
        _raise_on_ssh_failure(self.ssh, result)
        return result

    def docker(self, *args: str, timeout: float | None | object = ...) -> Result:
        return self.run(["docker", *args], timeout=timeout)

    def sh(self, script: str, *args: str, env: Mapping[str, str] | None = None) -> Result:
        return self.run(["sh", "-c", script, "devc-remote-sh", *args], env=env)


def _raise_on_ssh_failure(ssh: SshConfig, result: Result) -> None:
    if result.returncode != 255:
        return
    text = result.error_text().lower()
    if any(marker in text for marker in _SSH_FAILURE_MARKERS):
        raise PrerequisiteError(
            f"cannot connect to SSH target {ssh.host!r}: {result.error_text().strip()[:300]}",
            code="SSH_CONNECTION_FAILED",
        )
