"""Direct local execution (``mode: "local"``).

This is the one exception to "all contexts go through SSH": it runs
``docker`` / ``devcontainer`` directly on the local machine. Docker connection
information is still injected explicitly, never read from shell profiles.
"""

from __future__ import annotations

import os
from typing import IO, Mapping, Sequence

from ..config.models import DockerConfig
from .runner import CommandRunner, Result
from .ssh import docker_env


class LocalExecutor:
    is_local = True
    path_module = os.path
    ssh = None

    def __init__(
        self,
        docker: DockerConfig,
        runner: CommandRunner,
        *,
        default_timeout: float | None = 30,
    ) -> None:
        self.docker = docker
        self.runner = runner
        self.default_timeout = default_timeout

    def with_docker(self, docker: DockerConfig) -> "LocalExecutor":
        return LocalExecutor(docker, self.runner, default_timeout=self.default_timeout)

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
        if stream:
            return self.runner.run_stream(
                [str(a) for a in argv],
                input=input,
                timeout=effective_timeout,  # type: ignore[arg-type]
                stderr=stderr,
                env=docker_vars or None,
            )
        return self.runner.run(
            [str(a) for a in argv],
            input=input,
            timeout=effective_timeout,  # type: ignore[arg-type]
            capture=True,
            env=docker_vars or None,
        )

    def docker(self, *args: str, timeout: float | None | object = ...) -> Result:
        return self.run(["docker", *args], timeout=timeout)

    def sh(self, script: str, *args: str, env: Mapping[str, str] | None = None) -> Result:
        return self.run(
            ["sh", "-c", script, "devc-remote-sh", *args],
            env=env,
        )
