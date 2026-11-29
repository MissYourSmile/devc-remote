from __future__ import annotations

import shlex

from conftest import FakeRunner
from helpers import make_context

from devc_remote.runtime.remote_fs import Remote
from devc_remote.runtime.ssh import SshExecutor


def make_remote(target):
    context = make_context()
    runner = FakeRunner(target)
    return Remote(SshExecutor(context.ssh, context.docker, runner)), runner


def test_home_and_login_user(fake_target):
    remote, _ = make_remote(fake_target)
    assert remote.home() == "/home/alice"
    assert remote.home() == "/home/alice"
    assert remote.login_user() == "alice"


def test_expand_path(fake_target):
    remote, _ = make_remote(fake_target)
    assert remote.expand_path("~/code/x") == "/home/alice/code/x"
    assert remote.expand_path("~") == "/home/alice"
    assert remote.expand_path("/abs/path") == "/abs/path"


def test_write_file_uses_stdin_and_path_argument(fake_target):
    remote, runner = make_remote(fake_target)
    remote.write_file("/home/alice/.devc-remote/alice/authorized_keys", b"ssh-ed25519 AAAA\n", 0o644)
    assert fake_target.files["/home/alice/.devc-remote/alice/authorized_keys"] == b"ssh-ed25519 AAAA\n"

    command = runner.calls[-1].argv[-1]
    tokens = shlex.split(command)
    assert tokens[0] == "sh"
    assert tokens[1] == "-c"
    script = tokens[2]
    # The path is passed as an argument, not concatenated into the script.
    assert "/home/alice/.devc-remote" not in script
    assert tokens[-1] == "/home/alice/.devc-remote/alice/authorized_keys"
    assert "chmod 644" in script
    assert runner.calls[-1].input == b"ssh-ed25519 AAAA\n"


def test_write_file_mode_0600_umask(fake_target):
    remote, runner = make_remote(fake_target)
    remote.write_file("/tmp/config.json", b"{}", 0o600)
    script = shlex.split(runner.calls[-1].argv[-1])[2]
    assert "umask 177" in script
    assert "chmod 600" in script


def test_read_file_and_exists(fake_target):
    fake_target.files["/tmp/x"] = b"hello\n"
    remote, _ = make_remote(fake_target)
    assert remote.exists("/tmp/x") is True
    assert remote.exists("/tmp/missing") is False
    assert remote.read_file("/tmp/x") == b"hello\n"


def test_remove_file(fake_target):
    fake_target.files["/tmp/x"] = b"hello"
    remote, _ = make_remote(fake_target)
    remote.remove_file("/tmp/x")
    assert "/tmp/x" not in fake_target.files
