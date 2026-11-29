from __future__ import annotations

from devc_remote.runtime import ssh_config


def test_render_block():
    block = ssh_config.render_block(
        key="remote1/myproj",
        alias="devc-remote-remote1-myproj",
        hostname="127.0.0.1",
        port=22100,
        user="vscode",
        proxy_jump="alice@dev-01",
        forward_agent=True,
    )
    assert block.startswith("# >>> devc-remote:remote1/myproj >>>\n")
    assert block.endswith("# <<< devc-remote:remote1/myproj <<<\n")
    assert "Host devc-remote-remote1-myproj" in block
    assert "    HostName 127.0.0.1\n" in block
    assert "    Port 22100\n" in block
    assert "    User vscode\n" in block
    assert "    ProxyJump alice@dev-01\n" in block
    assert "    ForwardAgent yes\n" in block
    assert "    StrictHostKeyChecking accept-new\n" in block
    assert "    UserKnownHostsFile ~/.ssh/devc-remote/known_hosts\n" in block
    assert "ControlMaster" not in block
    assert "\r" not in block


def test_render_block_without_user_and_no_agent():
    block = ssh_config.render_block(
        key="a/b",
        alias="devc-remote-a-b",
        hostname="127.0.0.1",
        port=22101,
        user=None,
        proxy_jump="localhost",
        forward_agent=False,
    )
    assert "    User " not in block
    assert "    ForwardAgent no\n" in block


def test_upsert_block_is_idempotent(tmp_path):
    path = tmp_path / "config"
    block = ssh_config.render_block(
        key="c/p",
        alias="devc-remote-c-p",
        hostname="127.0.0.1",
        port=22100,
        user="vscode",
        proxy_jump="host",
        forward_agent=True,
    )
    ssh_config.upsert_block(path, key="c/p", block=block)
    first = path.read_text()
    ssh_config.upsert_block(path, key="c/p", block=block)
    assert path.read_text() == first
    assert first.count("# >>> devc-remote:c/p >>>") == 1


def test_upsert_block_replaces_existing(tmp_path):
    path = tmp_path / "config"
    block = ssh_config.render_block(
        key="c/p",
        alias="alias",
        hostname="127.0.0.1",
        port=22100,
        user="vscode",
        proxy_jump="host",
        forward_agent=True,
    )
    ssh_config.upsert_block(path, key="c/p", block=block)
    new_block = ssh_config.render_block(
        key="c/p",
        alias="alias",
        hostname="127.0.0.1",
        port=22200,
        user="root",
        proxy_jump="host",
        forward_agent=False,
    )
    ssh_config.upsert_block(path, key="c/p", block=new_block)
    text = path.read_text()
    assert text.count("# >>> devc-remote:c/p >>>") == 1
    assert "Port 22200" in text
    assert "Port 22100" not in text


def test_multiple_blocks_are_kept(tmp_path):
    path = tmp_path / "config"
    for key, port in [("c/a", 22100), ("c/b", 22101)]:
        block = ssh_config.render_block(
            key=key,
            alias=f"alias-{key}",
            hostname="127.0.0.1",
            port=port,
            user="vscode",
            proxy_jump="host",
            forward_agent=True,
        )
        ssh_config.upsert_block(path, key=key, block=block)
    text = path.read_text()
    assert "# >>> devc-remote:c/a >>>" in text
    assert "# >>> devc-remote:c/b >>>" in text


def test_remove_block(tmp_path):
    path = tmp_path / "config"
    for key, port in [("c/a", 22100), ("c/b", 22101)]:
        block = ssh_config.render_block(
            key=key,
            alias=f"alias-{key}",
            hostname="127.0.0.1",
            port=port,
            user="vscode",
            proxy_jump="host",
            forward_agent=True,
        )
        ssh_config.upsert_block(path, key=key, block=block)
    assert ssh_config.remove_block(path, key="c/a") is True
    assert ssh_config.remove_block(path, key="c/a") is False
    text = path.read_text()
    assert "c/a" not in text
    assert "c/b" in text


def test_ensure_include_is_idempotent(tmp_path):
    path = tmp_path / "config"
    path.write_text("Host existing\n    HostName example.com\n")
    assert ssh_config.ensure_include(path) is True
    text = path.read_text()
    assert text.startswith("Include devc-remote/config\n")
    assert "Host existing" in text
    assert ssh_config.ensure_include(path) is False
    assert path.read_text() == text


def test_ensure_include_recognizes_absolute_variant(tmp_path):
    path = tmp_path / "config"
    path.write_text("Include ~/.ssh/devc-remote/config\n")
    assert ssh_config.ensure_include(path) is False


def test_cleanup_known_hosts_pure(tmp_path):
    path = tmp_path / "known_hosts"
    path.write_text(
        "[127.0.0.1]:22100 ssh-ed25519 AAAA\n"
        "[127.0.0.1]:22101 ssh-ed25519 BBBB\n"
        "example.com ssh-ed25519 CCCC\n"
    )
    ssh_config.cleanup_known_hosts(path, host="127.0.0.1", port=22100)
    text = path.read_text()
    assert "22100" not in text
    assert "22101" in text
    assert "example.com" in text
    assert "\r" not in text


def test_known_hosts_key():
    assert ssh_config.known_hosts_key("127.0.0.1", 22100) == "[127.0.0.1]:22100"


def test_lf_writing_normalizes_crlf(tmp_path):
    path = tmp_path / "config"
    ssh_config.write_lf(path, "a\r\nb\r\n")
    assert path.read_bytes() == b"a\nb\n"


def test_render_block_without_proxy_jump_for_local_mode():
    block = ssh_config.render_block(
        key="local/myproj",
        alias="devc-remote-local-myproj",
        hostname="127.0.0.1",
        port=22100,
        user="vscode",
        proxy_jump=None,
        forward_agent=True,
    )
    assert "ProxyJump" not in block
    assert "HostName 127.0.0.1" in block
    assert "Port 22100" in block
