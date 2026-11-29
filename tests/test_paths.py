from __future__ import annotations

import pytest

from devc_remote.config import jsonc, paths


def test_config_dir_uses_xdg(tmp_path):
    result = paths.config_dir(environ={"XDG_CONFIG_HOME": str(tmp_path)}, home=tmp_path)
    assert result == tmp_path / "devc-remote"


def test_config_dir_falls_back_to_dot_config(tmp_path):
    result = paths.config_dir(environ={}, home=tmp_path)
    assert result == tmp_path / ".config" / "devc-remote"


def test_config_dir_windows_appdata(tmp_path):
    result = paths.config_dir(
        environ={"APPDATA": str(tmp_path), "OS": "Windows_NT"}, home=tmp_path
    )
    assert result == tmp_path / "devc-remote"


def test_config_dir_override(tmp_path):
    assert paths.config_dir(tmp_path / "custom") == tmp_path / "custom"


def test_ssh_dir_override(tmp_path, monkeypatch):
    monkeypatch.setenv("DEVC_REMOTE_SSH_DIR", str(tmp_path / "ssh"))
    assert paths.ssh_dir() == tmp_path / "ssh"
    assert paths.generated_ssh_config_path() == tmp_path / "ssh" / "devc-remote" / "config"
    assert paths.known_hosts_path() == tmp_path / "ssh" / "devc-remote" / "known_hosts"
    assert paths.main_ssh_config_path() == tmp_path / "ssh" / "config"


def test_atomic_write_lf(tmp_path):
    path = tmp_path / "nested" / "file"
    paths.atomic_write_lf(path, "a\r\nb\rc\n")
    assert path.read_bytes() == b"a\nb\nc\n"


def test_read_text_lf_missing(tmp_path):
    assert paths.read_text_lf(tmp_path / "missing") == ""


def test_jsonc_comments_and_trailing_commas():
    data = jsonc.loads(
        """
        {
          // comment
          "a": 1,
          "b": [1, 2,],
        }
        """
    )
    assert data == {"a": 1, "b": [1, 2]}


def test_jsonc_requires_object(tmp_path):
    path = tmp_path / "x.json"
    path.write_text("[]")
    with pytest.raises(Exception):
        jsonc.require_object(jsonc.load_file(path), source=str(path))
