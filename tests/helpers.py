from __future__ import annotations

from devc_remote.config.models import (
    BaselineConfig,
    Context,
    DockerConfig,
    Project,
    SshConfig,
)


def make_context(**overrides) -> Context:
    baseline = overrides.pop(
        "baseline",
        BaselineConfig(
            features={},
            run_args=[],
            mounts=[],
            post_start=[],
            container_env={},
            remote_env={},
            image=None,
        ),
    )
    values = {
        "name": "remote1",
        "inherit": True,
        "ssh": SshConfig(host="dev-01", user="alice"),
        "docker": DockerConfig(context="rootless"),
        "workspace_root": "~/code",
        "owner": "alice",
        "container_user": "vscode",
        "port_range": (22100, 22199),
        "remote_state_dir": "~/.devc-remote",
        "devcontainer_cli": None,
        "projects": {},
        "baseline": baseline,
    }
    values.update(overrides)
    return Context(**values)


def make_project(**overrides) -> Project:
    baseline = overrides.pop(
        "baseline",
        BaselineConfig(
            features={},
            run_args=[],
            mounts=[],
            post_start=[],
            container_env={},
            remote_env={},
            image=None,
        ),
    )
    values = {
        "name": "myproj",
        "path": "~/code/myproj",
        "config": None,
        "container_user": None,
        "image": None,
        "baseline": baseline,
    }
    values.update(overrides)
    return Project(**values)
