"""Time mode API: GetTimeMode, SetTimeMode, StepSimulation (0x01020001-3).

Opens the test suite (fixtures/) first. Each test leaves the time mode as it found it and
no scenario running. Ported from SimControl tools/time_mode_check.py (MSVM-3116); rules from
TimeModeConfig in simulation.proto.
"""

from __future__ import annotations

import pytest

from common.helpers import expect_error, seconds, stop_scenario

# Synced to the public SimControl repository (tools/sync_to_simcontrol.py).
pytestmark = pytest.mark.public

FIXED = {"mode": "TIME_MODE_FIXED", "target_fps": 50, "physics_delta_time_ms": 10}


@pytest.fixture
def time_mode(client, suite, scenario_stopped):
    """The setting before the test; restored afterwards."""
    original = client.call("GetTimeMode").get("config", {})
    yield original
    stop_scenario(client)  # SetTimeMode is refused while running; runs before scenario_stopped's teardown
    client.call("SetTimeMode", config=original)


def set_mode(client, config):
    return client.call("SetTimeMode", config=config)


def test_read(client, time_mode):
    """현재 시간 모드 설정을 읽을 수 있다 (GetTimeMode)."""
    assert time_mode.get("mode", "").startswith("TIME_MODE_")


def test_set_same_setting(client, time_mode):
    """읽은 설정을 그대로 다시 저장하면 받아들인다."""
    set_mode(client, time_mode)


@pytest.mark.parametrize("change", [
    {"target_fps": 5},
    {"physics_delta_time_ms": 0},
    {"mode": "TIME_MODE_UNSPECIFIED"},
], ids=["target_fps 5", "physics_delta_time_ms 0", "mode UNSPECIFIED"])
def test_set_refuses_out_of_range(client, time_mode, change):
    """범위를 벗어난 값 {change} 은 OUT_OF_RANGE 로 거절한다."""
    expect_error(lambda: set_mode(client, dict(time_mode, **change)), "OUT_OF_RANGE")


@pytest.mark.parametrize("rtf", [0, 0.1, 0.25, 1, 1.5, 3, 8])
def test_target_rtf_in_range(client, time_mode, rtf):
    """고정 스텝에서 범위(0.1~8, 0 은 최대 속도) 안의 배속 {rtf} 을 설정하면 그 값 그대로 저장된다."""
    got = set_mode(client, dict(FIXED, target_rtf=rtf)).get("config", {})
    assert float(got.get("target_rtf", 0)) == pytest.approx(rtf)  # proto3 leaves 0 out; float32


@pytest.mark.parametrize("rtf", [0.05, 8.5, 20, -1])
def test_target_rtf_refuses_out_of_range(client, time_mode, rtf):
    """범위(0.1~8, 0)를 벗어난 배속 {rtf} 은 OUT_OF_RANGE 로 거절한다."""
    expect_error(lambda: set_mode(client, dict(FIXED, target_rtf=rtf)), "OUT_OF_RANGE")


def test_target_rtf_ignored_with_client_stepping(client, time_mode):
    """클라이언트 스텝 진행에서는 배속을 쓰지 않으므로, 범위를 벗어난 배속을 줘도 거절하지 않는다."""
    set_mode(client, dict(FIXED, target_rtf=20, client_stepping=True))


def test_step_while_stopped(client, time_mode):
    """시나리오가 실행 중이 아닐 때 StepSimulation 은 NOT_RUNNING 으로 거절한다."""
    expect_error(lambda: client.call("StepSimulation", step_count=1), "NOT_RUNNING")


def test_fixed_client_stepping(client, time_mode):
    """고정 스텝 + 클라이언트 스텝 진행: 실행 중 설정 변경은 BUSY, 10 스텝 요청 시 step_index 와 시뮬레이션 시간이 정확히 10 스텝(10/50 초)만큼 진행, 0 스텝은 OUT_OF_RANGE."""
    fps = 50
    stepping = dict(FIXED, target_fps=fps, client_stepping=True)
    with client.step("고정 스텝 + 클라이언트 스텝 진행으로 설정"):
        answer = set_mode(client, stepping)
        assert answer.get("config", {}).get("client_stepping")

    with client.step("시나리오 실행"):
        client.call("SetScenarioMode", mode="SCENARIO_MODE_PLAY")
        client.call("ControlScenario", action="SCENARIO_ACTION_START")

    with client.step("실행 중 설정 변경은 거절"):
        expect_error(lambda: set_mode(client, stepping), "BUSY")

    with client.step("1 스텝, 10 스텝 진행"):
        first = client.call("StepSimulation", step_count=1)
        tenth = client.call("StepSimulation", step_count=10)
        assert int(tenth.get("step_index", 0)) - int(first.get("step_index", 0)) == 10
        sim_moved = seconds(tenth.get("sim_time")) - seconds(first.get("sim_time"))
        assert sim_moved == pytest.approx(10 / fps, abs=1e-6)

    with client.step("상태 조회가 마지막 스텝과 일치"):
        state = client.call("GetTimeMode").get("state", {})
        assert state.get("step_index") == tenth.get("step_index")

    with client.step("0 스텝은 거절"):
        expect_error(lambda: client.call("StepSimulation", step_count=0), "OUT_OF_RANGE")


def test_step_refused_in_variable(client, time_mode):
    """가변 스텝(VARIABLE)으로 실행 중일 때 StepSimulation 은 WRONG_MODE 로 거절한다."""
    with client.step("가변 스텝으로 설정하고 실행"):
        set_mode(client, {"mode": "TIME_MODE_VARIABLE", "target_fps": 50, "physics_delta_time_ms": 20})
        client.call("SetScenarioMode", mode="SCENARIO_MODE_PLAY")
        client.call("ControlScenario", action="SCENARIO_ACTION_START")

    with client.step("StepSimulation 은 거절"):
        expect_error(lambda: client.call("StepSimulation", step_count=1), "WRONG_MODE")
