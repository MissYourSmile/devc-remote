"""Docker CLI queries executed through SSH."""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from ..config import defaults
from ..config.models import DockerConfig
from ..errors import PrerequisiteError, RemoteCommandError
from .remote_fs import Remote


@dataclass(frozen=True)
class ContainerRow:
    id: str
    name: str
    image: str
    state: str
    status: str
    ports: str
    labels: dict[str, str]
    created: str
    raw: dict = field(default_factory=dict)

    def label(self, key: str, default: str | None = None) -> str | None:
        return self.labels.get(key, default)

    @property
    def project(self) -> str | None:
        return self.labels.get(defaults.LABEL_PROJECT)

    @property
    def owner(self) -> str | None:
        return self.labels.get(defaults.LABEL_OWNER)

    @property
    def context_name(self) -> str | None:
        return self.labels.get(defaults.LABEL_CONTEXT)

    @property
    def workspace(self) -> str | None:
        return self.labels.get(defaults.LABEL_WORKSPACE)

    @property
    def container_user(self) -> str | None:
        return self.labels.get(defaults.LABEL_CONTAINER_USER)

    @property
    def config_hash(self) -> str | None:
        return self.labels.get(defaults.LABEL_CONFIG_HASH)

    @property
    def ssh_port(self) -> int | None:
        value = self.labels.get(defaults.LABEL_SSH_PORT)
        if value and value.isdigit():
            return int(value)
        return None

    @property
    def running(self) -> bool:
        return self.state.lower() == "running"


@dataclass
class DockerInfo:
    version: str | None
    rootless: bool
    endpoint: str | None
    docker: DockerConfig


def parse_labels(value: str | None) -> dict[str, str]:
    result: dict[str, str] = {}
    if not value:
        return result
    for part in value.split(","):
        if not part:
            continue
        key, sep, val = part.partition("=")
        if not sep:
            continue
        result[key] = val
    return result


def parse_ps_json(text: str) -> list[ContainerRow]:
    rows: list[ContainerRow] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(item, dict):
            continue
        rows.append(
            ContainerRow(
                id=str(item.get("ID") or item.get("Id") or ""),
                name=str(item.get("Names") or item.get("Name") or ""),
                image=str(item.get("Image") or ""),
                state=str(item.get("State") or ""),
                status=str(item.get("Status") or ""),
                ports=str(item.get("Ports") or ""),
                labels=parse_labels(item.get("Labels")),
                created=str(item.get("CreatedAt") or item.get("Created") or ""),
                raw=item,
            )
        )
    return rows


def list_containers(
    remote: Remote,
    owner: str,
    *,
    context_name: str | None = None,
    project: str | None = None,
    all: bool = False,
    image: str | None = None,
) -> list[ContainerRow]:
    argv = ["docker", "ps"]
    if all:
        argv.append("-a")
    if owner:
        argv += ["--filter", f"label={defaults.LABEL_OWNER}={owner}"]
    if context_name is not None:
        argv += ["--filter", f"label={defaults.LABEL_CONTEXT}={context_name}"]
    if project is not None:
        argv += ["--filter", f"label={defaults.LABEL_PROJECT}={project}"]
    if image:
        argv += ["--filter", f"ancestor={image}"]
    argv += ["--format", "{{json .}}"]

    result = remote.run(argv, timeout=30)
    if not result.ok:
        _raise_docker_failure(result, "failed to list Docker containers")
    return parse_ps_json(result.text())


def inspect_container(remote: Remote, container_id: str) -> dict:
    result = remote.run(["docker", "inspect", container_id], timeout=30)
    if not result.ok:
        _raise_docker_failure(result, f"failed to inspect container {container_id}")
    try:
        data = json.loads(result.text())
    except json.JSONDecodeError as exc:
        raise RemoteCommandError(
            f"docker inspect returned invalid JSON for {container_id}: {exc}",
            argv=result.argv,
            stderr=result.stderr,
        ) from exc
    if isinstance(data, list):
        return data[0] if data else {}
    return data if isinstance(data, dict) else {}


def container_port(remote: Remote, container_id: str, container_port: int = 2222) -> int | None:
    result = remote.run(
        ["docker", "port", container_id, f"{container_port}/tcp"], timeout=30
    )
    if not result.ok:
        return None
    for line in result.text().splitlines():
        line = line.strip()
        if not line:
            continue
        _, _, port = line.rpartition(":")
        if port.isdigit():
            return int(port)
    return None


def remove_container(remote: Remote, container_id: str) -> None:
    result = remote.run(["docker", "rm", "-f", container_id], timeout=120)
    if not result.ok:
        _raise_docker_failure(result, f"failed to remove container {container_id}")


def stop_container(remote: Remote, container_id: str) -> None:
    result = remote.run(["docker", "stop", container_id], timeout=120)
    if not result.ok:
        _raise_docker_failure(result, f"failed to stop container {container_id}")


def image_in_use(remote: Remote, image: str) -> bool:
    result = remote.run(
        ["docker", "ps", "-a", "--filter", f"ancestor={image}", "--format", "{{.ID}}"],
        timeout=30,
    )
    if not result.ok:
        return True
    return bool(result.text().strip())


def remove_image(remote: Remote, image: str) -> bool:
    result = remote.run(["docker", "rmi", image], timeout=120)
    return result.ok


def logs(remote: Remote, container_id: str, tail: int) -> str:
    result = remote.run(["docker", "logs", "--tail", str(tail), container_id], timeout=30)
    if not result.ok:
        _raise_docker_failure(result, f"failed to read logs for {container_id}")
    return result.text()


def preflight(remote: Remote, cfg: DockerConfig) -> DockerInfo:
    version_result = remote.run(
        ["docker", "version", "--format", "{{.Server.Version}}"], timeout=30
    )
    if not version_result.ok:
        probed = _diagnose(remote, cfg, version_result)
        if probed is None:
            raise _docker_unavailable(cfg, version_result)
        remote = remote.with_docker(probed)
        cfg = probed
        version_result = remote.run(
            ["docker", "version", "--format", "{{.Server.Version}}"], timeout=30
        )
        if not version_result.ok:
            raise _docker_unavailable(cfg, version_result)

    version = _last_line(version_result.text()) or None
    rootless = False
    info_result = remote.run(
        ["docker", "info", "--format", "{{json .SecurityOptions}}"], timeout=30
    )
    if info_result.ok:
        security = _parse_security_options(info_result.text())
        rootless = any("rootless" in option.lower() for option in security)
    endpoint = cfg.host or (f"context:{cfg.context}" if cfg.context else None)
    return DockerInfo(version=version, rootless=rootless, endpoint=endpoint, docker=cfg)


def _diagnose(remote: Remote, cfg: DockerConfig, result) -> DockerConfig | None:
    stderr = result.error_text()
    lowered = stderr.lower()
    if "permission denied" in lowered:
        raise PrerequisiteError(
            "permission denied while talking to Docker. For rootful Docker, add the "
            "remote user to the 'docker' group (then log in again); for rootless Docker "
            "configure docker.context or docker.host. devc-remote never uses sudo.",
            code="DOCKER_PERMISSION_DENIED",
        )
    if any(
        marker in lowered
        for marker in (
            "cannot connect to the docker daemon",
            "is the docker daemon running",
            "connection refused",
            "no such file or directory",
            "docker.sock",
        )
    ):
        if not cfg.context and not cfg.host:
            probed = _probe_rootless(remote)
            if probed is not None:
                return probed
        raise PrerequisiteError(
            "cannot reach the Docker daemon "
            f"{'on this machine' if remote.is_local else 'on the SSH target'}. "
            "If you use rootless Docker, set docker.context (e.g. \"rootless\") or "
            "docker.host (e.g. unix:///run/user/<uid>/docker.sock), start it with "
            "`systemctl --user start docker`, and consider "
            "`loginctl enable-linger <user>`. No sudo is attempted.",
            code="DOCKER_UNAVAILABLE",
        )
    return None


def _probe_rootless(remote: Remote) -> DockerConfig | None:
    contexts = remote.run(
        ["docker", "context", "ls", "--format", "{{.Name}}"], timeout=30, env={}
    )
    if contexts.ok and "rootless" in [line.strip() for line in contexts.text().splitlines()]:
        candidate = DockerConfig(context="rootless", buildkit="auto")
        if remote.with_docker(candidate).run(
            ["docker", "version", "--format", "{{.Server.Version}}"], timeout=30
        ).ok:
            return candidate

    uid_result = remote.sh("id -u", env={})
    if uid_result.ok and uid_result.text().strip().isdigit():
        uid = uid_result.text().strip()
        socket = f"/run/user/{uid}/docker.sock"
        if remote.sh('test -S "$1"', socket, env={}).returncode == 0:
            candidate = DockerConfig(host=f"unix://{socket}", buildkit="auto")
            if remote.with_docker(candidate).run(
                ["docker", "version", "--format", "{{.Server.Version}}"], timeout=30
            ).ok:
                return candidate
    return None


def _raise_docker_failure(result, message: str) -> None:
    stderr = result.error_text()
    lowered = stderr.lower()
    if "permission denied" in lowered:
        raise PrerequisiteError(
            "permission denied while talking to Docker. For rootful Docker, add the "
            "remote user to the 'docker' group; for rootless Docker configure "
            "docker.context or docker.host. devc-remote never uses sudo.",
            code="DOCKER_PERMISSION_DENIED",
        )
    if any(
        marker in lowered
        for marker in (
            "cannot connect to the docker daemon",
            "is the docker daemon running",
            "connection refused",
            "no such file or directory",
            "docker.sock",
        )
    ):
        raise PrerequisiteError(
            "cannot reach the Docker daemon. Check Docker, or configure "
            "docker.context/docker.host for rootless Docker.",
            code="DOCKER_UNAVAILABLE",
        )
    raise RemoteCommandError(
        message,
        argv=result.argv,
        returncode=result.returncode,
        stderr=result.stderr,
    )


def _docker_unavailable(cfg: DockerConfig, result) -> PrerequisiteError:
    detail = result.error_text().strip()
    return PrerequisiteError(
        "docker is not usable on the SSH target" + (f": {detail[:400]}" if detail else ""),
        code="DOCKER_UNAVAILABLE",
    )


def _parse_security_options(text: str) -> list[str]:
    text = text.strip()
    if not text:
        return []
    try:
        value = json.loads(_last_line(text) or text)
    except json.JSONDecodeError:
        return []
    if isinstance(value, list):
        return [str(v) for v in value]
    if isinstance(value, str):
        return [value]
    return []


def _last_line(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[-1] if lines else ""
