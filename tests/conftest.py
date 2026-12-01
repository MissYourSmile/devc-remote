from __future__ import annotations

import json
import shlex
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable

import pytest

from devc_remote.runtime.runner import Result

PUBLIC_KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITESTKEY alice@example"


@dataclass
class Call:
    argv: list[str]
    input: bytes | None = None
    timeout: float | None = None
    stream: bool = False
    env: dict[str, str] | None = None


class FakeRunner:
    """Records local argv and delegates to a handler."""

    def __init__(self, handler: Callable[[list[str], bytes | None], Result]) -> None:
        self.handler = handler
        self.calls: list[Call] = []

    def run(self, argv, *, input=None, timeout=None, capture=True, env=None) -> Result:
        args = [str(a) for a in argv]
        self.calls.append(Call(args, input, timeout, False, dict(env) if env else None))
        return self.handler(args, input)

    def run_stream(self, argv, *, input=None, timeout=None, stderr=None, env=None) -> Result:
        args = [str(a) for a in argv]
        self.calls.append(Call(args, input, timeout, True, dict(env) if env else None))
        result = self.handler(args, input)
        if stderr is not None and result.stderr:
            stderr.write(result.stderr)
        return result

    # Convenience accessors for assertions -----------------------------------
    @property
    def remote_commands(self) -> list[str]:
        return [call.argv[-1] for call in self.calls if "--" in call.argv]

    def find_remote(self, needle: str) -> list[str]:
        return [cmd for cmd in self.remote_commands if needle in cmd]

    def local_commands(self) -> list[list[str]]:
        return [call.argv for call in self.calls if "--" not in call.argv]


def _res(argv: list[str], code: int = 0, out: str | bytes = b"", err: str | bytes = b"") -> Result:
    stdout = out.encode() if isinstance(out, str) else out
    stderr = err.encode() if isinstance(err, str) else err
    return Result(argv=list(argv), returncode=code, stdout=stdout, stderr=stderr)


def _remote_tokens(cmd: str) -> tuple[list[str], str | None, list[str]]:
    """Split a shlex-joined remote command into argv (Docker env stripped)."""
    tokens = shlex.split(cmd)
    if tokens and tokens[0] == "env":
        index = 1
        while index < len(tokens) and "=" in tokens[index] and not tokens[index].startswith("-"):
            index += 1
        tokens = tokens[index:]
    if len(tokens) >= 3 and tokens[0] == "sh" and tokens[1] == "-c":
        script = tokens[2]
        args = tokens[4:] if len(tokens) > 3 else []
        return [], script, args
    return tokens, None, []


@dataclass
class FakeTarget:
    home: str = "/home/alice"
    login_user: str = "alice"
    uid: str = "1000"
    docker_version: str = "27.0.0"
    security_options: list[str] = field(default_factory=lambda: ["name=seccomp"])
    devcontainer_cli: str = "/home/alice/.devcontainers/bin/devcontainer"
    devcontainer_version: str = "0.60.0"
    ps_ports: str = ""
    files: dict[str, bytes] = field(default_factory=dict)
    containers: list[dict[str, Any]] = field(default_factory=list)
    public_key: str = PUBLIC_KEY
    bind_address: str = "127.0.0.1"
    docker_fail: Result | None = None
    contexts: list[str] = field(default_factory=lambda: ["default"])
    rootless_context: str | None = None
    devcontainer_up_result: dict[str, Any] | None = None
    devcontainer_build_result: dict[str, Any] | None = None
    build_fail: Result | None = None
    up_fail_times: int = 0
    up_failure: Result | None = None
    up_failure_container: dict[str, Any] | None = None
    log_text: str = "container log line\n"
    calls: list[Call] = field(default_factory=list)

    # -- public ---------------------------------------------------------

    def __call__(self, argv: list[str], input: bytes | None) -> Result:
        self.calls.append(Call(list(argv), input))
        if "--" not in argv:
            return self._local(argv, input)
        return self._remote(argv, argv[-1], input)

    def add_container(
        self,
        *,
        cid: str,
        project: str,
        owner: str = "alice",
        context: str = "remote1",
        workspace: str = "/home/alice/code/myproj",
        state: str = "running",
        image: str = "devc-remote/remote1/myproj:latest",
        ssh_port: int | None = 22100,
        config_hash: str = "hash",
        container_user: str = "vscode",
    ) -> dict[str, Any]:
        labels = {
            "devc-remote.version": "1",
            "devc-remote.owner": owner,
            "devc-remote.context": context,
            "devc-remote.project": project,
            "devc-remote.workspace": workspace,
            "devc-remote.container-user": container_user,
            "devc-remote.config-hash": config_hash,
        }
        if ssh_port is not None:
            labels["devc-remote.ssh-port"] = str(ssh_port)
        container = {
            "id": cid,
            "name": f"devc-{project}",
            "image": image,
            "state": state,
            "status": "Up 1 minute" if state == "running" else "Exited (0) 1 minute ago",
            "ports": f"127.0.0.1:{ssh_port}->2222/tcp" if ssh_port else "",
            "labels": labels,
            "ssh_port": ssh_port,
            "container_user": container_user,
            "created": "2026-01-01T00:00:00Z",
        }
        self.containers.append(container)
        return container

    # -- local (ssh-add, ssh-keygen) ------------------------------------

    def _local(self, argv: list[str], input: bytes | None) -> Result:
        name = Path(argv[0]).name
        if name.startswith("ssh-add"):
            return _res(argv, 0, self.public_key + "\n")
        if name.startswith("ssh-keygen"):
            return _res(argv, 0, "")
        if argv[0] == "docker":
            return self._docker(argv, argv[1:])
        if argv[0] == self.devcontainer_cli or argv[0].endswith("/devcontainer"):
            return self._devcontainer(argv, argv[1:])
        if argv[0] == "sh" and len(argv) >= 3 and argv[1] == "-c":
            args = argv[4:] if len(argv) > 3 else []
            return self._script(argv, argv[2], args, input)
        return _res(argv)

    # -- remote ----------------------------------------------------------

    def _remote(self, argv: list[str], cmd: str, input: bytes | None) -> Result:
        tokens, script, args = _remote_tokens(cmd)
        if script is not None:
            return self._script(argv, script, args, input)
        return self._argv(argv, tokens, input)

    def _script(self, argv: list[str], script: str, args: list[str], input: bytes | None) -> Result:
        if 'printf %s "$HOME"' in script:
            return _res(argv, 0, self.home)
        if script.strip() == "id -un":
            return _res(argv, 0, self.login_user)
        if script.strip() == "id -u":
            return _res(argv, 0, self.uid)
        if script.strip() == "command -v devcontainer":
            return _res(argv, 0, self.devcontainer_cli + "\n")
        if script.startswith("for p in"):
            if self.devcontainer_cli:
                return _res(argv, 0, self.devcontainer_cli)
            return _res(argv, 1, "", "not found")
        if script.startswith("command -v ss"):
            return _res(argv, 0, "")
        if script.startswith("test -e") or script.startswith("test -f"):
            path = args[0] if args else ""
            return _res(argv, 0 if path in self.files else 1)
        if script.startswith("test -S"):
            return _res(argv, 1)
        if script.startswith("cat "):
            path = args[0] if args else ""
            if path in self.files:
                return _res(argv, 0, self.files[path])
            return _res(argv, 1, "", f"cat: {path}: No such file")
        if script.startswith("umask"):
            path = args[0] if args else ""
            self.files[path] = input or b""
            return _res(argv, 0, "")
        return _res(argv, 0, "")

    def _argv(self, argv: list[str], tokens: list[str], input: bytes | None) -> Result:
        if not tokens:
            return _res(argv)
        if tokens[0] == "docker":
            return self._docker(argv, tokens[1:])
        if tokens[0] == self.devcontainer_cli or tokens[0].endswith("/devcontainer"):
            return self._devcontainer(argv, tokens[1:])
        if tokens[0] == "mkdir":
            return _res(argv, 0, "")
        if tokens[0] == "rm":
            recursive = any(
                token in {"-r", "-R", "--recursive"}
                or (token.startswith("-") and not token.startswith("--") and "r" in token)
                or (token.startswith("-") and not token.startswith("--") and "R" in token)
                for token in tokens[1:]
            )
            for token in tokens[1:]:
                if token.startswith("-"):
                    continue
                if recursive:
                    prefix = token.rstrip("/") + "/"
                    for path in list(self.files):
                        if path == token or path.startswith(prefix):
                            self.files.pop(path, None)
                else:
                    self.files.pop(token, None)
            return _res(argv, 0, "")
        return _res(argv, 0, "")

    def _docker(self, argv: list[str], args: list[str]) -> Result:
        if not args:
            return _res(argv, 1, "", "missing docker command")
        sub = args[0]
        if sub == "version":
            if self.docker_fail is not None and not (
                self.rootless_context
                and f"DOCKER_CONTEXT={self.rootless_context}" in argv[-1]
            ):
                return self.docker_fail
            return _res(argv, 0, self.docker_version + "\n")
        if sub == "info":
            return _res(argv, 0, json.dumps(self.security_options))
        if sub == "context" and len(args) > 1 and args[1] == "ls":
            return _res(argv, 0, "\n".join(self.contexts) + "\n")
        if sub == "ps":
            return self._docker_ps(argv, args)
        if sub == "port":
            cid = args[1]
            container = self._find(cid)
            if container is None or container.get("ssh_port") is None:
                return _res(argv, 1, "", "no public port")
            return _res(
                argv,
                0,
                f"{self.bind_address}:{container['ssh_port']}\n",
            )
        if sub == "inspect":
            cid = args[1]
            container = self._find(cid)
            if container is None:
                return _res(argv, 1, "", "No such object")
            payload = [
                {
                    "Id": container["id"],
                    "Created": container["created"],
                    "Config": {"Image": container["image"]},
                    "State": {
                        "Status": container["state"],
                        "StartedAt": container["created"] if container["state"] == "running" else None,
                    },
                }
            ]
            return _res(argv, 0, json.dumps(payload))
        if sub in {"rm", "stop"}:
            cid = args[-1]
            for container in list(self.containers):
                if container["id"] == cid:
                    if sub == "rm":
                        self.containers.remove(container)
                    else:
                        container["state"] = "exited"
                        container["status"] = "Exited (0)"
            return _res(argv, 0, cid + "\n")
        if sub == "rmi":
            return _res(argv, 0, "")
        if sub == "exec":
            return _res(argv, 0, "vscode\n")
        if sub == "logs":
            return _res(argv, 0, self.log_text)
        return _res(argv, 0, "")

    def _docker_ps(self, argv: list[str], args: list[str]) -> Result:
        if self.docker_fail is not None:
            return self.docker_fail
        fmt = ""
        filters: list[str] = []
        ancestor = None
        show_all = "-a" in args or "--all" in args
        index = 0
        while index < len(args):
            arg = args[index]
            if arg == "--format" and index + 1 < len(args):
                fmt = args[index + 1]
                index += 2
                continue
            if arg == "--filter" and index + 1 < len(args):
                value = args[index + 1]
                if value.startswith("ancestor="):
                    ancestor = value.split("=", 1)[1]
                else:
                    filters.append(value)
                index += 2
                continue
            index += 1

        rows = list(self.containers)
        if not show_all:
            rows = [row for row in rows if row["state"] == "running"]
        if ancestor:
            rows = [row for row in rows if row["image"] == ancestor]
        for item in filters:
            key, _, value = item.partition("=")
            if key != "label":
                continue
            label_key, _, label_val = value.partition("=")
            rows = [
                row
                for row in rows
                if row["labels"].get(label_key) == label_val
            ]

        if "{{.Ports}}" in fmt:
            lines = [row["ports"] for row in rows if row["ports"]]
            return _res(argv, 0, "\n".join(lines) + ("\n" if lines else ""))
        if "{{.ID}}" in fmt:
            return _res(argv, 0, "\n".join(row["id"] for row in rows))
        if "{{json .}}" in fmt:
            lines = []
            for row in rows:
                payload = {
                    "ID": row["id"],
                    "Names": row["name"],
                    "Image": row["image"],
                    "State": row["state"],
                    "Status": row["status"],
                    "Ports": row["ports"],
                    "Labels": ",".join(f"{k}={v}" for k, v in row["labels"].items()),
                    "CreatedAt": row["created"],
                }
                lines.append(json.dumps(payload))
            return _res(argv, 0, "\n".join(lines) + ("\n" if lines else ""))
        return _res(argv, 0, "")

    def _devcontainer(self, argv: list[str], args: list[str]) -> Result:
        if args and args[0] == "--version":
            return _res(argv, 0, self.devcontainer_version + "\n")
        if args and args[0] == "up":
            if self.up_fail_times > 0:
                self.up_fail_times -= 1
                failure = self.up_failure or _res(
                    argv,
                    1,
                    "",
                    "Error response from daemon: Ports are not available: "
                    "exposing port TCP 0.0.0.0:22100 -> bind: address already in use",
                )
                if self.up_failure_container is not None:
                    cid = self.up_failure_container.get("id")
                    if not any(row.get("id") == cid for row in self.containers):
                        self.containers.append(self.up_failure_container)
                return failure
            payload = self.devcontainer_up_result or {
                "outcome": "success",
                "containerId": "cid1234567890",
                "remoteUser": "vscode",
                "remoteWorkspaceFolder": "/workspaces/myproj",
            }
            return _res(argv, 0, json.dumps(payload))
        if args and args[0] == "build":
            if self.build_fail is not None:
                return self.build_fail
            requested = None
            if "--image-name" in args:
                index = args.index("--image-name")
                if index + 1 < len(args):
                    requested = args[index + 1]
            payload = self.devcontainer_build_result or {
                "outcome": "success",
                "imageName": requested or "devc-remote/remote1/myproj:latest",
            }
            return _res(argv, 0, json.dumps(payload))
        return _res(argv, 0, "{}")

    def _find(self, cid: str) -> dict[str, Any] | None:
        for container in self.containers:
            if container["id"] == cid or container["id"].startswith(cid):
                return container
        return None


@pytest.fixture
def ssh_isolation(tmp_path, monkeypatch):
    ssh_dir = tmp_path / "ssh"
    monkeypatch.setenv("DEVC_REMOTE_SSH_DIR", str(ssh_dir))
    return ssh_dir


def write_settings(config_dir: Path, payload: dict) -> Path:
    config_dir.mkdir(parents=True, exist_ok=True)
    path = config_dir / "settings.json"
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return path


def base_settings(
    *,
    top_inherit: bool = True,
    context_overrides: dict | None = None,
    extra_contexts: Iterable[dict] = (),
) -> dict:
    remote1 = {
        "context": "remote1",
        "ssh": {"host": "dev-01", "user": "alice"},
        "docker": {"context": "rootless"},
        "workspaceRoot": "~/code",
        "owner": "alice",
        "containerUser": "vscode",
        "portRange": [22100, 22199],
        "projects": {"myproj": "~/code/myproj"},
    }
    if context_overrides:
        remote1.update(context_overrides)
    return {
        "version": 1,
        "inherit": top_inherit,
        "ssh": {
            "containerPort": 2222,
            "portRange": [22000, 22999],
            "bindAddress": "127.0.0.1",
            "forwardAgent": True,
        },
        "containerUser": "auto",
        "remoteStateDir": "~/.devc-remote",
        "contexts": [{"context": "local"}, remote1, *extra_contexts],
    }


@pytest.fixture
def config_dir(tmp_path):
    directory = tmp_path / "config"
    write_settings(directory, base_settings())
    return directory


@pytest.fixture
def fake_target() -> FakeTarget:
    return FakeTarget()


@pytest.fixture
def fake_runner(fake_target: FakeTarget) -> FakeRunner:
    return FakeRunner(fake_target)
