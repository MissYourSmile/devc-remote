from __future__ import annotations

import pytest
from helpers import make_context

from devc_remote.errors import ConflictError
from devc_remote.runtime import ports


def test_parse_ps_ports():
    text = (
        "0.0.0.0:22100->2222/tcp, [::]:22100->2222/tcp\n"
        "127.0.0.1:8080->80/tcp\n"
    )
    assert ports.parse_ps_ports(text) == {22100, 8080}


def test_parse_ss_ports():
    text = (
        "LISTEN 0 4096 127.0.0.1:22100 0.0.0.0:*\n"
        "LISTEN 0 4096 [::]:22222 [::]:*\n"
    )
    assert ports.parse_ss_ports(text) == {22100, 22222}


@pytest.mark.parametrize(
    "spec, expected",
    [
        ("2222", (None, 2222)),
        ("8080:80", (8080, 80)),
        ("127.0.0.1:22100:2222", (22100, 2222)),
        ("127.0.0.1::2222", (None, 2222)),
        ("[::1]:22100:2222", (22100, 2222)),
        ("22100:2222/tcp", (22100, 2222)),
    ],
)
def test_parse_publish_spec(spec, expected):
    mapping = ports.parse_publish_spec(spec)
    assert (mapping.host_port, mapping.container_port) == expected


def test_run_args_host_ports():
    assert ports.run_args_host_ports(
        ["-p", "127.0.0.1:22100:2222", "--publish=8080:80", "-p", "2222"]
    ) == {22100, 8080}


def test_find_ssh_mapping():
    mapping = ports.find_ssh_mapping(["-p", "127.0.0.1:22100:2222"], 2222)
    assert mapping is not None
    assert mapping.host_port == 22100
    assert ports.find_ssh_mapping(["-p", "8080:80"], 2222) is None


def test_app_port_hosts():
    assert ports.app_port_hosts({"appPort": 8080}) == {8080}
    assert ports.app_port_hosts({"appPort": "8080:80"}) == {8080}
    assert ports.app_port_hosts({"appPort": [3000, "4000:4000"]}) == {3000, 4000}


def test_select_port_minimum_free():
    assert ports.select_port((22100, 22102), {22100, 22102}) == 22101


def test_select_port_exhausted():
    with pytest.raises(ConflictError) as exc:
        ports.select_port((22100, 22101), {22100, 22101})
    assert exc.value.code == "PORT_EXHAUSTED"


def test_candidate_ports():
    assert ports.candidate_ports((22100, 22105), {22100, 22101}, limit=3) == [
        22102,
        22103,
        22104,
    ]


def test_plan_selects_minimum_and_injects_mapping():
    context = make_context()
    plan = ports.plan_ssh_port(context, {"image": "x"}, used={22100})
    assert plan.host_port == 22101
    assert plan.run_args == ["-p", "127.0.0.1:22101:2222"]
    assert plan.fixed is False


def test_plan_reuses_existing_mapping():
    context = make_context()
    intent = {"image": "x", "runArgs": ["-p", "127.0.0.1:22105:2222"]}
    plan = ports.plan_ssh_port(context, intent, used=set())
    assert plan.host_port == 22105
    assert plan.run_args == []
    assert plan.fixed is True


def test_plan_reuses_mapping_outside_range_with_warning():
    context = make_context()
    warnings: list[str] = []
    intent = {"image": "x", "runArgs": ["-p", "127.0.0.1:30000:2222"]}
    plan = ports.plan_ssh_port(context, intent, used=set(), warn=warnings.append)
    assert plan.host_port == 30000
    assert warnings


def test_plan_dynamic_mapping_is_kept():
    context = make_context()
    intent = {"image": "x", "runArgs": ["-p", "127.0.0.1::2222"]}
    plan = ports.plan_ssh_port(context, intent, used=set())
    assert plan.host_port is None
    assert plan.run_args == []


def test_plan_without_port_range_uses_dynamic_port():
    context = make_context(port_range=None)
    plan = ports.plan_ssh_port(context, {"image": "x"}, used=set())
    assert plan.host_port is None
    assert plan.run_args == ["-p", "127.0.0.1::2222"]


def test_plan_treats_app_port_as_used():
    context = make_context()
    plan = ports.plan_ssh_port(context, {"image": "x", "appPort": 22100}, used=set())
    assert plan.host_port == 22101
