"""Entity API: CreateEntity, SetEntityTransform, ListEntities, GetEntityState, DeleteEntity,
ClearEntities (0x0104xxxx) in the editing and the playing mode.

Ported from SimControl tools/entity_check.py (MSVM-3116); rules from entity_control.proto and
AutomationApi.md 5.3 / 5.6. Edits stay in memory; every entity made here is deleted again.
"""

from __future__ import annotations

import pytest

from common.helpers import expect_error, stop_scenario, transform
from morai_client import ApiError

# Synced to the public SimControl repository (tools/sync_to_simcontrol.py).
pytestmark = pytest.mark.public


def listed(client):
    """entity_id -> ListEntities row."""
    return {e.get("entity_id"): e for e in client.call("ListEntities").get("entities", [])}


@pytest.fixture
def edit_vehicle(client, vehicle_model, spot, edit_mode):
    """Factory like make_vehicle for vehicles made in the editing mode. The teardown goes back to
    the editing mode first, so a test that switched to PLAY still removes them from the scenario."""
    made = []

    def make(entity_id: str, dx: float = 0.0, dy: float = 0.0, **fields):
        x, y, z = spot
        answer = client.call("CreateEntity", entity_id=entity_id, model_name=fields.pop("model_name", vehicle_model),
                             initial_transform=transform(x + dx, y + dy, z), **fields)
        made.append(answer.get("entity_id", entity_id))
        return answer

    yield make
    stop_scenario(client)
    client.call("SetScenarioMode", mode="SCENARIO_MODE_EDIT")
    for entity_id in reversed(made):
        try:
            client.call("DeleteEntity", entity_id=entity_id)
        except ApiError as e:
            if e.reason_name != "ENTITY_NOT_FOUND":
                raise


@pytest.fixture(scope="module")
def obstacle_model(client):
    objects = client.call("GetObjectCatalog", types=["ENTITY_TYPE_OBSTACLE"]).get("objects", [])
    if not objects:
        pytest.skip("no obstacle model in GetObjectCatalog")
    return objects[0]["name"]


def test_create_in_edit(client, edit_vehicle):
    """편집 모드에서 이름을 준 차량을 만들면 그 이름으로 시나리오에 속하는(persistent) 엔티티가 된다."""
    answer = edit_vehicle("et_car")
    assert answer.get("entity_id") == "et_car"
    assert answer.get("persistent") is True
    assert "et_car" in listed(client)


def test_create_same_name_refused(client, edit_vehicle, vehicle_model, spot):
    """이미 쓰는 이름으로 CreateEntity 하면 NAME_IN_USE 로 거절한다."""
    edit_vehicle("et_car")
    x, y, z = spot
    expect_error(lambda: client.call("CreateEntity", entity_id="et_car", model_name=vehicle_model,
                                     initial_transform=transform(x + 10, y, z)), "NAME_IN_USE")


def test_create_unknown_model_refused(client, edit_mode, spot):
    """카탈로그에 없는 모델로 CreateEntity 하면 MODEL_NOT_FOUND 로 거절한다."""
    x, y, z = spot
    expect_error(lambda: client.call("CreateEntity", model_name="__no_such_model__",
                                     initial_transform=transform(x, y, z)), "MODEL_NOT_FOUND")


# Listed vehicles without a Dynamics table row as of 2026-12 (MSVM-3125). When the data is filled in, the test skips.
INCOMPLETE_VEHICLES = ["gv_car_unke8suv", "gv_van_unke8van", "gv_bus_unke8largebus", "gv_trk_unke8truck_1ton",
                       "gv_trk_unke8truck_15ton", "gv_trk_unke8truck_dump", "gv_trl_unke8trailer",
                       "gv_mtc_unkmotorcycle"]


def test_create_incomplete_model_refused(client, edit_mode, spot):
    """목록에 있어도 Dynamics 테이블 행이 없는 차량은 MODEL_NOT_FOUND 로 거절하고 아무것도 만들지 않는다 (목록에는 남는다)."""
    listed = {o["name"] for o in client.call("GetObjectCatalog", types=["ENTITY_TYPE_VEHICLE"]).get("objects", [])}
    candidates = [m for m in INCOMPLETE_VEHICLES if m in listed]
    if not candidates:
        pytest.skip("none of the known incomplete vehicles is listed")
    x, y, z = spot
    refused = []
    for model in candidates:
        try:
            client.call("CreateEntity", entity_id="et_incomplete", model_name=model, initial_transform=transform(x, y, z))
        except ApiError as e:
            assert e.reason_name == "MODEL_NOT_FOUND", f"{model}: {e.reason_name}"
            assert "Dynamics" in str(e), f"{model}: {e}"
            refused.append(model)
            continue
        client.call("DeleteEntity", entity_id="et_incomplete")   # its data was filled in since
    if not refused:
        pytest.skip("every known incomplete vehicle has its data now")
    expect_error(lambda: client.call("GetEntityState", entity_id="et_incomplete"), "ENTITY_NOT_FOUND")


def test_create_obstacle_auto_name(client, edit_vehicle, obstacle_model):
    """편집 모드에서 이름 없이 장애물을 만들면 시뮬레이터가 이름을 붙여 준다."""
    answer = edit_vehicle("", dx=10, dy=5, model_name=obstacle_model)
    assert answer.get("entity_id")
    assert answer.get("entity_type") == "ENTITY_TYPE_OBSTACLE"


def test_move_and_read_state(client, edit_vehicle, spot):
    """SetEntityTransform 로 5 m 옮기고 yaw 90 으로 돌리면 GetEntityState 에 그 위치와 yaw 가 나온다."""
    edit_vehicle("et_car")
    x, y, z = spot
    with client.step("5 m 옮기고 yaw 90"):
        client.call("SetEntityTransform", entity_id="et_car", transform=transform(x + 5, y, z, 90.0))
    with client.step("상태 조회"):
        state = client.call("GetEntityState", entity_id="et_car").get("transform", {})
        loc, rot = state.get("location", {}), state.get("rotation", {})
        assert float(loc.get("x", 0)) == pytest.approx(x + 5, abs=0.1)
        assert float(loc.get("y", 0)) == pytest.approx(y, abs=0.1)
        assert float(rot.get("z", 0)) == pytest.approx(90.0, abs=1.0)


def test_state_of_unknown_entity(client, suite):
    """없는 엔티티의 GetEntityState 는 ENTITY_NOT_FOUND 로 거절한다."""
    expect_error(lambda: client.call("GetEntityState", entity_id="__nobody__"), "ENTITY_NOT_FOUND")


def test_delete_twice(client, edit_vehicle):
    """DeleteEntity 로 지운 엔티티는 목록에서 사라지고, 다시 지우면 ENTITY_NOT_FOUND 로 거절한다."""
    edit_vehicle("et_car")
    with client.step("삭제"):
        client.call("DeleteEntity", entity_id="et_car")
        assert "et_car" not in listed(client)
    with client.step("다시 삭제는 거절"):
        expect_error(lambda: client.call("DeleteEntity", entity_id="et_car"), "ENTITY_NOT_FOUND")


def test_deleted_in_edit_stays_deleted_in_play(client, edit_vehicle):
    """편집 모드에서 지운 차량은 PLAY 로 바꿔도 다시 나타나지 않는다."""
    edit_vehicle("et_car")
    with client.step("편집 모드에서 삭제"):
        client.call("DeleteEntity", entity_id="et_car")
    with client.step("PLAY 로 전환 후 목록 확인"):
        client.call("SetScenarioMode", mode="SCENARIO_MODE_PLAY")
        assert "et_car" not in listed(client)


def test_temporary_vehicle_in_play(client, play_mode, make_vehicle):
    """PLAY 에서 만든 차량은 이번 실행에만 있는 임시 엔티티(persistent false)다."""
    answer = make_vehicle("et_tmp", dy=10)
    assert not answer.get("persistent", False)
    row = listed(client).get("et_tmp")
    assert row is not None and not row.get("persistent", False)


def test_clear_refused_in_play(client, play_mode):
    """PLAY 에서 ClearEntities 는 WRONG_MODE 로 거절한다."""
    expect_error(lambda: client.call("ClearEntities"), "WRONG_MODE")


def test_temporary_obstacle_in_play(client, play_mode, make_vehicle, obstacle_model):
    """PLAY 에서는 장애물도 이번 실행에만 있는 임시 엔티티(persistent false)로 만든다 (MSVM-3225)."""
    answer = make_vehicle("et_tmp_obstacle", dx=10, model_name=obstacle_model)
    assert not answer.get("persistent", False)
    row = listed(client).get("et_tmp_obstacle")
    assert row is not None and not row.get("persistent", False)


def test_clear_entities(client, edit_vehicle):
    """편집 모드에서 ClearEntities 는 시나리오의 엔티티를 모두 지우고 지운 개수를 돌려준다 (열린 시나리오의 엔티티도 메모리에서 지워진다)."""
    edit_vehicle("et_a")
    edit_vehicle("et_b", dy=10)
    with client.step("모두 삭제"):
        answer = client.call("ClearEntities")
        assert answer.get("deleted_count", 0) >= 2
    with client.step("목록이 비었음"):
        assert listed(client) == {}
