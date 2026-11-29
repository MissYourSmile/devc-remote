from __future__ import annotations

from helpers import make_context, make_project

from devc_remote.config import defaults
from devc_remote.runtime import identity


class FakeRemote:
    def __init__(self, user: str = "carol", fail: bool = False) -> None:
        self.user = user
        self.fail = fail
        self.calls = 0

    def login_user(self) -> str:
        self.calls += 1
        if self.fail:
            from devc_remote.errors import RemoteCommandError

            raise RemoteCommandError("no ssh")
        return self.user


def test_owner_priority():
    remote = FakeRemote("carol")
    assert identity.resolve_owner(make_context(owner="explicit"), remote) == "explicit"
    assert identity.resolve_owner(make_context(owner=None, ssh=make_context().ssh), remote) == "alice"
    context = make_context(owner=None)
    context = context.__class__(**{**context.__dict__, "ssh": context.ssh.__class__(host="dev-01")})
    assert identity.resolve_owner(context, remote) == "carol"


def test_owner_cache():
    remote = FakeRemote("carol")
    context = make_context(owner=None)
    context = context.__class__(**{**context.__dict__, "ssh": context.ssh.__class__(host="dev-01")})
    cache: dict[str, str] = {}
    identity.resolve_owner(context, remote, cache=cache)
    identity.resolve_owner(context, remote, cache=cache)
    assert remote.calls == 1
    assert cache


def test_owner_falls_back_to_local_user(monkeypatch):
    monkeypatch.setattr("getpass.getuser", lambda: "local user")
    context = make_context(owner=None)
    context = context.__class__(**{**context.__dict__, "ssh": context.ssh.__class__(host="dev-01")})
    warnings: list[str] = []
    owner = identity.resolve_owner(context, FakeRemote(fail=True), warn=warnings.append)
    assert owner == "local_user"
    assert warnings


def test_sanitize_owner():
    assert identity.sanitize_owner("a/b c") == "a_b_c"
    assert identity.sanitize_owner("") == "unknown"


def test_container_labels():
    context = make_context()
    project = make_project()
    labels = identity.container_labels(
        context,
        project,
        owner="alice",
        workspace="/home/alice/code/myproj",
        container_user="vscode",
        config_hash="abc123",
        ssh_port=22100,
    )
    assert labels == {
        defaults.LABEL_VERSION: "1",
        defaults.LABEL_OWNER: "alice",
        defaults.LABEL_CONTEXT: "remote1",
        defaults.LABEL_PROJECT: "myproj",
        defaults.LABEL_WORKSPACE: "/home/alice/code/myproj",
        defaults.LABEL_CONTAINER_USER: "vscode",
        defaults.LABEL_CONFIG_HASH: "abc123",
        defaults.LABEL_SSH_PORT: "22100",
    }
    dynamic = identity.container_labels(
        context,
        project,
        owner="alice",
        workspace="/w",
        container_user="auto",
        config_hash="h",
        ssh_port=None,
    )
    assert defaults.LABEL_SSH_PORT not in dynamic


def test_label_filters_always_include_owner_and_context():
    args = identity.label_filters("alice", "remote1", "myproj")
    assert args == [
        "--filter",
        "label=devc-remote.owner=alice",
        "--filter",
        "label=devc-remote.context=remote1",
        "--filter",
        "label=devc-remote.project=myproj",
    ]


def test_ssh_host_alias():
    assert identity.ssh_host_alias("remote1", "myproj") == "devc-remote-remote1-myproj"
    assert identity.ssh_host_alias("a b", "c/d") == "devc-remote-a-b-c-d"
    long = identity.ssh_host_alias("c" * 50, "p" * 50)
    assert len(long) <= 60
    assert long.startswith("devc-remote-")


def test_zed_url():
    assert identity.zed_url("alias", "/workspaces/my proj") == (
        "ssh://alias/workspaces/my%20proj"
    )
    assert identity.zed_url("alias", "C:\\work\\proj") == (
        "ssh://alias/C:/work/proj"
    )


def test_owner_in_local_mode_ignores_ssh_user():
    context = make_context(mode="local", owner=None)
    context = context.__class__(**{**context.__dict__, "ssh": context.ssh.__class__(host="localhost", user="alice")})
    assert identity.resolve_owner(context, FakeRemote("localuser")) == "localuser"
