"""Object catalog: GetObjectCatalog (0x01070002).

Needs login only; no suite is opened. Ported from SimControl tools/catalog_check.py (MSVM-3116);
the details case per type comes from ObjectCatalogItem in catalog.proto.
"""

from __future__ import annotations

import pytest

# Synced to the public SimControl repository (tools/sync_to_simcontrol.py).
pytestmark = pytest.mark.public

# The details case each type carries (oneof details in ObjectCatalogItem).
DETAILS_BY_TYPE = {
    "ENTITY_TYPE_VEHICLE": "vehicle",
    "ENTITY_TYPE_AERIAL_VEHICLE": "aerial_vehicle",
    "ENTITY_TYPE_ROBOT": "robot",
    "ENTITY_TYPE_PEDESTRIAN": "pedestrian",
    "ENTITY_TYPE_OBSTACLE": "obstacle",
    "ENTITY_TYPE_SENSOR": "sensor",
}
DETAILS_CASES = set(DETAILS_BY_TYPE.values())


@pytest.fixture(scope="module")
def catalog(client):
    """Every object model (no type filter)."""
    return client.call("GetObjectCatalog").get("objects", [])


def test_lists_models(client, catalog):
    """타입 필터 없이 조회하면 모델이 하나 이상 나온다."""
    assert catalog, "GetObjectCatalog listed no model"


def test_items_have_name(client, catalog):
    """모든 항목에 이름(name)이 있다."""
    nameless = [i for i, item in enumerate(catalog) if not item.get("name")]
    assert not nameless, f"items without a name at {nameless}"


def test_items_have_known_type(client, catalog):
    """모든 항목의 type 이 알려진 EntityType 이다."""
    unknown = {item.get("name"): item.get("type") for item in catalog if item.get("type") not in DETAILS_BY_TYPE}
    assert not unknown, f"unexpected types: {unknown}"


def test_details_match_type(client, catalog):
    """항목의 details 가 그 type 에 맞는 것이다 (값이 모두 기본값이면 생략될 수 있음)."""
    wrong = {}
    for item in catalog:
        expected = DETAILS_BY_TYPE.get(item.get("type"))
        # MessageToDict drops a details message whose fields are all default, so a missing case is fine.
        cases = [case for case in DETAILS_CASES if case in item]
        if any(case != expected for case in cases):
            wrong[item.get("name")] = (item.get("type"), cases)
    assert not wrong, f"details do not match the type: {wrong}"


def test_filter_vehicles(client, catalog):
    """types=[VEHICLE] 로 조회하면 차량만, 전체 목록의 차량 수와 같은 개수로 나온다."""
    vehicles = client.call("GetObjectCatalog", types=["ENTITY_TYPE_VEHICLE"]).get("objects", [])
    others = [item.get("name") for item in vehicles if item.get("type") != "ENTITY_TYPE_VEHICLE"]
    assert not others, f"not vehicles: {others}"
    assert len(vehicles) == sum(1 for item in catalog if item.get("type") == "ENTITY_TYPE_VEHICLE")
