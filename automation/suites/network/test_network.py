"""Networks API: GetNetworkTemplates, CreateNetwork, ListNetworks, UpdateNetwork, RemoveNetwork (0x010A0001-5).

Runs in SCENARIO_MODE_EDIT with the test suite open. Every network made here is removed again,
also when a test fails; nothing is saved. Ported from SimControl tools/network_check.py (MSVM-3116);
rules from NetworkInfo / CreateNetworkRequest in simulator.proto and AutomationApi.md 5.11.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

import pytest

from common.helpers import expect_error
from morai_client import ApiError

# Synced to the public SimControl repository (tools/sync_to_simcontrol.py).
pytestmark = pytest.mark.public

PREFIX = "autotest_net_"
UDP = "NETWORK_PROTOCOL_UDP"
ROS2 = "NETWORK_PROTOCOL_ROS2"
SEND = "NETWORK_DIRECTION_SEND"
RECEIVE = "NETWORK_DIRECTION_RECEIVE"


def remove_quietly(client, name: str) -> None:
    try:
        client.call("RemoveNetwork", name=name)
    except ApiError as e:
        if e.reason_name != "NETWORK_NOT_FOUND":
            raise


@pytest.fixture
def networks(client, edit_mode):
    """Factory: networks(name, template, entity_ids=[]) creates a network and returns the answer.
    Removes every network made (and leftovers with PREFIX from an earlier broken run) afterwards."""
    for left in client.call("ListNetworks").get("networks", []):
        if left.get("name", "").startswith(PREFIX):
            remove_quietly(client, left["name"])
    made: List[str] = []

    def create(name: str, template: Dict[str, Any], entity_ids: Optional[List[str]] = None) -> Dict[str, Any]:
        made.append(name)
        return client.call("CreateNetwork", network={
            "name": name, "template_name": template["name"], "entity_ids": entity_ids or []})

    yield create
    for name in reversed(made):
        remove_quietly(client, name)


@pytest.fixture
def templates(client, edit_mode) -> List[Dict[str, Any]]:
    return client.call("GetNetworkTemplates").get("templates", [])


def first_template(templates, protocol: str, direction: str) -> Dict[str, Any]:
    found = next((t for t in templates if t.get("protocol") == protocol and t.get("direction") == direction), None)
    if found is None:
        pytest.skip(f"no {protocol} {direction} template")
    return found


def carries_entity_data(template: Dict[str, Any]) -> bool:
    return any(t.endswith("Entity") for t in template.get("data_types", []))


def test_templates(client, templates):
    """메시지 템플릿 목록을 읽을 수 있고, 각 템플릿에 이름·프로토콜·방향이 있다."""
    assert templates, "GetNetworkTemplates returned no template"
    for t in templates:
        assert t.get("name")
        assert t.get("protocol", "").startswith("NETWORK_PROTOCOL_")
        assert t.get("direction", "").startswith("NETWORK_DIRECTION_")


@pytest.mark.parametrize("protocol", [UDP, ROS2], ids=["UDP", "ROS2"])
def test_create_send(client, templates, networks, protocol):
    """{protocol} 송신 템플릿으로 네트워크를 만들면 프로토콜은 템플릿을 따르고 주소(9000 번대 포트)나 토픽(/morai/...)과 60 Hz 가 정해진다."""
    template = first_template(templates, protocol, SEND)
    answer = networks(PREFIX + protocol.split("_")[-1].lower(), template)
    net = answer.get("network", {})
    assert net.get("protocol") == protocol
    assert net.get("direction") == SEND
    if protocol == UDP:
        assert net.get("address", {}).get("port", 0) >= 9000, net.get("address")
    else:
        assert net.get("topic", "").startswith("/morai/"), net.get("topic")
    assert net.get("hz") == 60
    assert net.get("active", False) is True


def test_create_without_entity_warns(client, templates, networks):
    """엔티티 데이터를 보내는 템플릿을 엔티티 없이 만들면 받아들이되 경고를 준다."""
    template = next((t for t in templates if t.get("direction") == SEND and carries_entity_data(t)), None)
    if template is None:
        pytest.skip("no send template that carries entity data")
    answer = networks(PREFIX + "unlinked", template)
    assert answer.get("warnings"), "expected a warning that no entity is linked"


@pytest.mark.parametrize("template_name", ["TransformControl", "Vehicle Manual Control", "Vehicle Speed Control"])
def test_receive_warns_without_external_ad(client, templates, networks, make_vehicle, template_name):
    """수신(제어) 네트워크 {template_name} 을 control_source 가 EXTERNAL_AD 가 아닌 차량에 연결하면 받아들이되 경고를 준다."""
    # Any receiving template takes any vehicle, as the interface window offers (MSVM-3116 found the API
    # refusing TransformControl).
    template = next((t for t in templates if t.get("name") == template_name and t.get("direction") == RECEIVE), None)
    if template is None:
        pytest.skip(f"no receive template {template_name}")
    vehicle = make_vehicle("autotest_net_car").get("entity_id")
    answer = networks(PREFIX + "control", template, [vehicle])
    net = answer.get("network", {})
    assert net.get("direction") == RECEIVE
    assert net.get("entity_ids") == [vehicle]
    assert net.get("address", {}).get("port", 0) >= 9100, net.get("address")
    assert answer.get("warnings"), "expected a warning about the control source"


def test_list_and_update(client, templates, networks):
    """만든 네트워크가 목록에 나오고, 끄고 30 Hz 로 바꾸면 그대로 반영된다."""
    template = first_template(templates, UDP, SEND)
    name = PREFIX + "update"
    with client.step("생성 후 목록 확인"):
        networks(name, template)
        names = [n.get("name") for n in client.call("ListNetworks").get("networks", [])]
        assert name in names

    with client.step("끄고 30 Hz 로 변경"):
        net = client.call("UpdateNetwork", name=name, set_active=True, active=False, hz=30).get("network", {})
        assert not net.get("active", False)
        assert net.get("hz") == 30


def test_remove(client, templates, networks):
    """네트워크를 지우면 목록에서 사라진다."""
    template = first_template(templates, UDP, SEND)
    name = PREFIX + "remove"
    networks(name, template)
    client.call("RemoveNetwork", name=name)
    names = [n.get("name") for n in client.call("ListNetworks").get("networks", [])]
    assert name not in names


@pytest.mark.parametrize("network, reason", [
    ({"template_name": "x"}, "MISSING_FIELD"),
    ({"name": "a b", "template_name": "x"}, "OUT_OF_RANGE"),
    ({"name": PREFIX + "x", "template_name": "autotest_no_such_template"}, "TEMPLATE_NOT_FOUND"),
], ids=["no name", "name with space", "unknown template"])
def test_create_refused(client, networks, network, reason):
    """잘못된 생성 요청({network})은 {reason} 으로 거절한다."""
    expect_error(lambda: client.call("CreateNetwork", network=network), reason)


def test_create_same_name(client, templates, networks):
    """이미 있는 이름으로 다시 만들면 NAME_IN_USE 로 거절한다."""
    template = first_template(templates, UDP, SEND)
    name = PREFIX + "twice"
    networks(name, template)
    expect_error(lambda: client.call("CreateNetwork", network={"name": name, "template_name": template["name"]}),
                 "NAME_IN_USE")


def test_update_hz_out_of_range(client, templates, networks):
    """전송 주기 101 Hz(허용 1~100)는 OUT_OF_RANGE 로 거절한다."""
    template = first_template(templates, UDP, SEND)
    name = PREFIX + "hz"
    networks(name, template)
    expect_error(lambda: client.call("UpdateNetwork", name=name, hz=101), "OUT_OF_RANGE")


@pytest.mark.parametrize("op, fields", [
    ("UpdateNetwork", {"hz": 10}),
    ("RemoveNetwork", {}),
], ids=["update", "remove"])
def test_unknown_network(client, networks, op, fields):
    """없는 네트워크를 {op} 하면 NETWORK_NOT_FOUND 로 거절한다."""
    expect_error(lambda: client.call(op, name=PREFIX + "nobody", **fields), "NETWORK_NOT_FOUND")


def test_create_refused_in_play(client, edit_mode):
    """재생 모드(SCENARIO_MODE_PLAY)에서 네트워크를 만들면 WRONG_MODE 로 거절한다."""
    with client.step("편집 모드에서 템플릿을 읽고 재생 모드로 전환"):
        templates = client.call("GetNetworkTemplates").get("templates", [])
        template = first_template(templates, UDP, SEND)
        client.call("SetScenarioMode", mode="SCENARIO_MODE_PLAY")
    name = PREFIX + "play"
    try:
        expect_error(lambda: client.call("CreateNetwork", network={"name": name, "template_name": template["name"]}),
                     "WRONG_MODE")
    finally:
        # Only reached for cleanup if the refusal did not happen; RemoveNetwork itself needs edit mode.
        if any(n.get("name") == name for n in client.call("ListNetworks").get("networks", [])):
            client.call("SetScenarioMode", mode="SCENARIO_MODE_EDIT")
            remove_quietly(client, name)
