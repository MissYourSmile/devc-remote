from __future__ import annotations

import shutil
from pathlib import Path

from devc_remote.config import loader

ROOT = Path(__file__).resolve().parent.parent


def test_example_settings_are_loadable(tmp_path):
    shutil.copy(ROOT / "examples" / "devc-remote.settings.json", tmp_path / "settings.json")
    (tmp_path / "contexts").mkdir()
    shutil.copy(
        ROOT / "examples" / "contexts" / "remote2.json",
        tmp_path / "contexts" / "remote2.json",
    )

    settings = loader.load_settings(tmp_path)
    assert loader.resolve_context_names(settings) == ["local", "remote1", "remote2"]

    local = loader.resolve_context(settings, "local")
    assert local.ssh.host == "localhost"
    assert local.mode == "local"

    remote1 = loader.resolve_context(settings, "remote1")
    assert remote1.ssh.host == "dev-01"
    assert remote1.docker.context == "rootless"
    assert remote1.port_range == (22100, 22199)
    assert remote1.projects["myproj"].path == "~/code/myproj"

    remote2 = loader.resolve_context(settings, "remote2")
    assert remote2.inherit is False
    assert remote2.ssh.host == "dev-02"
    assert remote2.workspace_root == "/srv/work"
    assert remote2.port_range == (23100, 23199)
