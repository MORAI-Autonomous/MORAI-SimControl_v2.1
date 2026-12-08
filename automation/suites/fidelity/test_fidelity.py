"""Precision/flow regions: GetFidelityConfig, SetFidelityConfig, GetFidelityState, GetOverlapStats
(0x01010005-8).

Opens the test suite (fixtures/) first. Each test leaves the setting as it found it and no
scenario running. Ported from SimControl tools/fidelity_check.py (MSVM-3116); rules from
FidelityConfig in simulator.proto and AutomationApi.md 6.5.
"""

from __future__ import annotations

import pytest

from common.helpers import expect_error, stop_scenario

# Synced to the public SimControl repository (tools/sync_to_simcontrol.py).
pytestmark = pytest.mark.public


@pytest.fixture
def fidelity(client, suite, scenario_stopped):
    """The setting before the test; restored afterwards."""
    original = client.call("GetFidelityConfig").get("config", {})
    yield original
    stop_scenario(client)  # SetFidelityConfig is refused while running; runs before scenario_stopped's teardown
    client.call("SetFidelityConfig", config=original)


def test_read_config(client, fidelity):
    """현재 정밀/흐름 영역 설정을 읽을 수 있다 (GetFidelityConfig)."""
    assert isinstance(fidelity, dict)


def test_read_state(client, fidelity):
    """판정 상태를 읽을 수 있고, 엔티티마다 entity_id 가 있다 (GetFidelityState)."""
    entities = client.call("GetFidelityState").get("entities", [])
    missing = [e for e in entities if not e.get("entity_id")]
    assert not missing, f"FidelityEntityState without entity_id: {missing}"


def test_read_overlap_stats(client, fidelity):
    """겹침 통계를 읽을 수 있다 (GetOverlapStats)."""
    client.call("GetOverlapStats")


def test_set_same_setting(client, fidelity):
    """읽은 설정을 그대로 다시 저장하면 받아들인다."""
    client.call("SetFidelityConfig", config=fidelity)


@pytest.mark.parametrize("change", [
    {"precision_radius": 10.0, "release_radius": 5.0},
    {"precision_radius": 0.0},
    {"hold_time": -1.0},
    {"max_precision_vehicles": 0},
    {"overlap_resolve_time": 0.0},
    {"stuck_time": 0.0},
], ids=["release < precision", "precision 0", "hold_time -1", "max_precision_vehicles 0",
        "overlap_resolve_time 0", "stuck_time 0"])
def test_set_refuses_out_of_range(client, fidelity, change):
    """범위를 벗어난 값 {change} 은 OUT_OF_RANGE 로 거절하고 설정은 바뀌지 않는다."""
    expect_error(lambda: client.call("SetFidelityConfig", config=dict(fidelity, **change)), "OUT_OF_RANGE")
    assert client.call("GetFidelityConfig").get("config", {}) == fidelity


def test_set_while_running(client, fidelity):
    """시나리오 실행 중 SetFidelityConfig 는 BUSY 로 거절한다."""
    with client.step("시나리오 실행"):
        client.call("SetScenarioMode", mode="SCENARIO_MODE_PLAY")
        client.call("ControlScenario", action="SCENARIO_ACTION_START")

    with client.step("실행 중 설정 변경은 거절"):
        expect_error(lambda: client.call("SetFidelityConfig", config=fidelity), "BUSY")
