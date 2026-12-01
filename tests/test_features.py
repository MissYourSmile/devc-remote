from __future__ import annotations

import subprocess
from importlib import resources

from devc_remote.runtime import user_feature


def test_feature_ref_for_up_is_below_devcontainer():
    assert (
        user_feature.feature_ref_for_up("/home/alice/code/myproj")
        == "./.devc-remote-features/user"
    )


def test_feature_ref_for_build_is_relative_to_generated_config():
    ref = user_feature.feature_ref_for_build(
        "/home/alice/code/myproj",
        "/home/alice/.devc-remote/tmp/alice/remote1-myproj-hash.json",
    )
    assert ref.startswith("../")
    assert ref.endswith(".devc-remote-features/user")
    assert "\\" not in ref


def test_bundled_feature_files_are_available():
    root = resources.files("devc_remote.features").joinpath("user")
    assert root.joinpath("devcontainer-feature.json").is_file()
    assert root.joinpath("install.sh").is_file()


def test_bundled_install_script_uses_lf():
    source = resources.files("devc_remote.features").joinpath("user", "install.sh")
    data = source.read_bytes()
    assert b"\r" not in data
    assert data.startswith(b"#!/bin/sh\n")


def test_install_script_has_valid_shell_syntax(tmp_path):
    source = resources.files("devc_remote.features").joinpath("user", "install.sh")
    script = tmp_path / "install.sh"
    script.write_bytes(source.read_bytes())
    subprocess.run(["sh", "-n", str(script)], check=True)
