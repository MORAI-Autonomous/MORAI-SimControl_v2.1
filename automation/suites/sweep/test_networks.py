"""Sweep: every network template in GetNetworkTemplates (marker `networks`; run with `run_all.py networks`).

For each template: create a network from it in the editing mode, linked to an entity that provides its
data (a test vehicle, or one of the sensors mounted on it), play a few seconds and stop, then remove
it. A UDP send network is also received here: its packets must arrive at the address it reports.
ROS 2 traffic is not received (that would need a ROS 2 client); those networks are created, run and
removed. A receive network is linked to the test vehicle; nothing is sent to it.
"""

from __future__ import annotations

import socket
import time
from typing import Any, Dict, List

import pytest

from common.helpers import stop_scenario, transform, wait_ready
from morai_client import ApiError

pytestmark = [pytest.mark.sweep, pytest.mark.public, pytest.mark.networks]

PLAY_SECONDS = 3.0
NETWORK_NAME = "sweep_net"
UDP = "NETWORK_PROTOCOL_UDP"
SEND = "NETWORK_DIRECTION_SEND"


def _edit(client) -> None:
    stop_scenario(client)
    client.call("SetScenarioMode", mode="SCENARIO_MODE_EDIT")
    wait_ready(client)


def _quiet(call, reason: str) -> None:
    try:
        call()
    except ApiError as e:
        if e.reason_name != reason:
            raise


@pytest.fixture(scope="module")
def rig(client, suite, spot, vehicle_model) -> List[str]:
    """A test vehicle with one sensor of each kind in the catalog mounted on it: the entities the
    templates are linked to. Vehicle first. Deleted after the sweep."""
    _edit(client)
    x, y, z = spot
    vehicle = client.call("CreateEntity", entity_id="sweep_net_car", model_name=vehicle_model,
                          initial_transform=transform(x, y, z)).get("entity_id", "sweep_net_car")
    entities = [vehicle]
    kinds = set()
    for item in client.call("GetObjectCatalog", types=["ENTITY_TYPE_SENSOR"]).get("objects", []):
        kind = item.get("sub_category", "") or item.get("name", "")
        if kind in kinds:
            continue
        kinds.add(kind)
        try:
            entities.append(client.call("CreateEntity", entity_id=f"sweep_net_{len(entities)}",
                                        model_name=item["name"],
                                        sensor_config={"parent_entity_id": vehicle}).get("entity_id"))
        except ApiError:
            pass  # a sensor that cannot be mounted is the object sweep's finding, not this one's
    yield entities
    _edit(client)
    _quiet(lambda: client.call("DeleteEntity", entity_id=vehicle), "ENTITY_NOT_FOUND")


@pytest.fixture
def clean(client, rig):
    """Editing mode, no network left from an earlier run; the network is removed afterwards."""
    _edit(client)
    _quiet(lambda: client.call("RemoveNetwork", name=NETWORK_NAME), "NETWORK_NOT_FOUND")
    yield
    _edit(client)
    _quiet(lambda: client.call("RemoveNetwork", name=NETWORK_NAME), "NETWORK_NOT_FOUND")


def _create(client, template: Dict[str, Any], rig: List[str]) -> Dict[str, Any]:
    """Creates the network linked to the first rig entity the simulator accepts for the template."""
    needs_entity = any(t.endswith("Entity") or t.endswith("Control") for t in template.get("data_types", []))
    candidates = rig if needs_entity else [None]
    last = None
    for entity in candidates:
        try:
            return client.call("CreateNetwork", network={
                "name": NETWORK_NAME, "template_name": template["name"], "hz": 10,
                "entity_ids": [entity] if entity else []})
        except ApiError as e:
            if e.reason_name != "ENTITY_NOT_FOUND":
                raise
            last = e
    pytest.fail(f"no test entity provides the data of {template['name']}: {last}")


def _receive(port: int, seconds: float) -> List[int]:
    """Sizes of the UDP packets that arrive on 127.0.0.1:port within `seconds`."""
    sizes = []
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind(("0.0.0.0", port))
        sock.settimeout(0.2)
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            try:
                data, _ = sock.recvfrom(65535)
                sizes.append(len(data))
            except socket.timeout:
                pass
    return sizes


def test_network_template(client, clean, rig, template_item):
    """템플릿 '{template_item[_id]}' 으로 네트워크를 만들어 재생하면 동작하고(UDP 송신은 패킷 수신까지 확인), 삭제할 수 있다."""
    with client.step("네트워크 생성"):
        network = _create(client, template_item, rig).get("network", {})
        assert network.get("template_name") == template_item["name"]

    udp_send = template_item.get("protocol") == UDP and template_item.get("direction") == SEND
    label = "패킷 수신" if udp_send else "동작 (수신 확인 없음)"
    with client.step(f"{PLAY_SECONDS:.0f}초 재생 — {label}"):
        stop_scenario(client)
        client.call("SetScenarioMode", mode="SCENARIO_MODE_PLAY")
        wait_ready(client)
        client.call("ControlScenario", action="SCENARIO_ACTION_START")
        if udp_send:
            port = int(network.get("address", {}).get("port", 0))
            sizes = _receive(port, PLAY_SECONDS)
            assert sizes, f"no packet arrived on port {port} in {PLAY_SECONDS:.0f} s"
        else:
            time.sleep(PLAY_SECONDS)
        assert client.call("GetScenarioStatus").get("state") == "SCENARIO_STATE_PLAYING"

    with client.step("정지 후 삭제"):
        _edit(client)
        client.call("RemoveNetwork", name=NETWORK_NAME)
        names = [n.get("name") for n in client.call("ListNetworks").get("networks", [])]
        assert NETWORK_NAME not in names
