from __future__ import annotations

from helpers import make_context, make_project

from devc_remote.config import merge


def test_hash_is_stable():
    context = make_context()
    project = make_project()
    intent = {"image": "ubuntu:24.04", "runArgs": ["-p", "127.0.0.1:22100:2222"]}
    first = merge.config_hash(intent, context, project)
    second = merge.config_hash(intent, context, project)
    assert first == second
    assert len(first) == 12


def test_dynamic_host_port_does_not_affect_hash():
    context = make_context()
    project = make_project()
    a = merge.config_hash(
        {"image": "ubuntu", "runArgs": ["-p", "127.0.0.1:22100:2222"]}, context, project
    )
    b = merge.config_hash(
        {"image": "ubuntu", "runArgs": ["-p", "127.0.0.1:22999:2222"]}, context, project
    )
    assert a == b


def test_other_published_ports_affect_hash():
    context = make_context()
    project = make_project()
    a = merge.config_hash({"image": "ubuntu", "runArgs": ["-p", "8080:80"]}, context, project)
    b = merge.config_hash({"image": "ubuntu", "runArgs": ["-p", "8081:80"]}, context, project)
    assert a != b


def test_port_range_affects_hash():
    project = make_project()
    intent = {"image": "ubuntu"}
    a = merge.config_hash(intent, make_context(port_range=(22100, 22199)), project)
    b = merge.config_hash(intent, make_context(port_range=(22200, 22299)), project)
    assert a != b


def test_context_and_project_affect_hash():
    context = make_context()
    project = make_project()
    intent = {"image": "ubuntu"}
    base = merge.config_hash(intent, context, project)
    assert base != merge.config_hash(intent, make_context(name="other"), project)
    assert base != merge.config_hash(intent, context, make_project(name="other"))


def test_remote_user_changes_hash():
    project = make_project()
    devcontainer = {"image": "ubuntu"}
    alice = make_context(container_user="alice")
    bob = make_context(container_user="bob")
    h1 = merge.config_hash(
        merge.build_intent(alice, project, devcontainer), alice, project
    )
    h2 = merge.config_hash(
        merge.build_intent(bob, project, devcontainer), bob, project
    )
    assert h1 != h2


def test_ensure_user_toggle_changes_hash():
    project = make_project()
    devcontainer = {"image": "ubuntu"}
    enabled = make_context(container_user="test", ensure_user=True)
    disabled = make_context(container_user="test", ensure_user=False)
    h1 = merge.config_hash(
        merge.build_intent(enabled, project, devcontainer), enabled, project
    )
    h2 = merge.config_hash(
        merge.build_intent(disabled, project, devcontainer), disabled, project
    )
    assert h1 != h2


def test_strip_dynamic_port_forms():
    stripped = merge.strip_dynamic_port(
        {
            "runArgs": [
                "-p",
                "127.0.0.1:22100:2222",
                "--publish=22101:2222",
                "-p",
                "8080:80",
            ]
        }
    )
    assert stripped["runArgs"] == [
        "-p",
        "<dynamic-port>",
        "<dynamic-port>",
        "-p",
        "8080:80",
    ]


def test_strip_dynamic_port_with_port_only_and_protocol():
    stripped = merge.strip_dynamic_port(
        {"runArgs": ["-p", "2222", "--publish=22100:2222/tcp"]}
    )
    assert stripped["runArgs"] == ["-p", "<dynamic-port>", "<dynamic-port>"]


def test_strip_dynamic_port_does_not_mutate_input():
    original = {"runArgs": ["-p", "127.0.0.1:22100:2222"]}
    merge.strip_dynamic_port(original)
    assert original["runArgs"] == ["-p", "127.0.0.1:22100:2222"]
