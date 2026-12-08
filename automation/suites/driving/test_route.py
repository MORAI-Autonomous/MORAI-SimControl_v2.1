"""Routes and trajectories: SetRoute (0x0104000A) and the legacy opcode 0x1304 (MSVM-3120).

Rules from SetRouteRequest in entity_control.proto and AutomationApi.md. The routing action that runs a
SetRoute is the one the editor's routes use, so these tests check what the vehicle does, not only the answer.
The vehicles are made while playing (temporary). The trajectory tests need about 40 m of free, flat
ground east of the spot; the route test needs a lane near the spot (GetRoadsNearby) and is skipped without one.

Why the refusals are tested: a client (a person or an LLM script) fixes its request from the reason and
the message, so each one is part of the contract. Each guards against a request that would otherwise
run wrong without a word:
- not running: a route given before START is dropped at start
- times not growing, relative time 0, time and speed together: the vehicle teleports or runs off time
  (the editor shows such a leg as speed inf)
- a field of the other routing type: it would be ignored silently
- a route with no waypoint on a road: answered OK but the vehicle would not move
- DISTANCE without or with an unknown target, DURATION 0: the route would stop or pass the waypoint
- a vehicle the agent does not drive: the route would be ignored
"""

from __future__ import annotations

import math
import struct
import time

import pytest

from common.helpers import expect_error

# Synced to the public SimControl repository (tools/sync_to_simcontrol.py).
pytestmark = pytest.mark.public

KIN = "VEHICLE_DRIVING_MODE_KINEMATICS"
AGENT = "VEHICLE_CONTROL_SOURCE_INTERNAL_AI"
EXTERNAL = "VEHICLE_CONTROL_SOURCE_EXTERNAL_AD"
ROUTE, TRAJECTORY = "ROUTING_TYPE_ROUTE", "ROUTING_TYPE_TRAJECTORY"
ABSOLUTE, RELATIVE = "ROUTE_TIME_MODE_ABSOLUTE", "ROUTE_TIME_MODE_RELATIVE"
DURATION, DISTANCE = "ROUTE_WAYPOINT_TRIGGER_DURATION", "ROUTE_WAYPOINT_TRIGGER_DISTANCE"
LEGACY_SET_ROUTE = 0x00001304


@pytest.fixture
def realtime(client):
    """Skips when the time mode waits for StepSimulation: the vehicle would not move by itself."""
    if client.call("GetTimeMode").get("config", {}).get("client_stepping"):
        pytest.skip("time mode uses client stepping; a route needs the simulation to run by itself")


@pytest.fixture
def running(client, play_mode, realtime, make_vehicle):
    """START, then temporary vehicles facing east: rt_agent (KINEMATICS, INTERNAL_AI) and rt_external
    (KINEMATICS, EXTERNAL_AD, 10 m north)."""
    client.call("ControlScenario", action="SCENARIO_ACTION_START")
    make_vehicle("rt_agent", vehicle_config={"driving_mode": KIN, "control_source": AGENT})
    make_vehicle("rt_external", dy=10, vehicle_config={"driving_mode": KIN, "control_source": EXTERNAL})
    time.sleep(1.0)


def where(client, name="rt_agent"):
    s = client.call("GetEntityState", entity_id=name)
    loc = s.get("transform", {}).get("location", {})
    return float(loc.get("x", 0)), float(loc.get("y", 0)), float(s.get("speed_mps", 0))


def wp(x, y, **fields):
    return dict(location={"x": x, "y": y, "z": 0.0}, **fields)


def set_route(client, name="rt_agent", **fields):
    return client.call("SetRoute", entity_id=name, **fields)


def wait_stopped(client, timeout, name="rt_agent"):
    """Waits until the vehicle has moved and stands still again; returns its (x, y)."""
    end = time.time() + timeout
    moved = False
    while time.time() < end:
        x, y, v = where(client, name)
        moved = moved or v > 0.5
        if moved and v < 0.05:
            return x, y
        time.sleep(0.2)
    pytest.fail(f"{name} did not stop within {timeout} s")


def near(a, b, tolerance):
    return math.dist(a[:2], b[:2]) <= tolerance


def legacy_payload(entity_id, routing_type, waypoints, following_mode=0, time_mode=0, closed_loop=False,
                   target_speed=0.0, extra=b""):
    """0x1304 layout (see DecodeSetRouteLegacy): enums are the entity_control.proto values."""
    def text(s):
        b = s.encode("utf-8")
        return struct.pack("<I", len(b)) + b
    out = text(entity_id) + struct.pack("<iiiBdI", routing_type, following_mode, time_mode, int(closed_loop),
                                        target_speed, len(waypoints))
    for x, y, t in waypoints:
        out += struct.pack("<dddddid", x, y, 0.0, t, 0.0, 0, 0.0) + text("")
    return out + extra


def test_refused_while_stopped(client, play_mode, make_vehicle):
    """플레이 모드에서 정지 중이면 SetRoute 는 NOT_RUNNING 으로 거절한다 (START 때 사라질 경로)."""
    make_vehicle("rt_agent", vehicle_config={"driving_mode": KIN, "control_source": AGENT})
    x, y, _ = where(client)
    expect_error(lambda: set_route(client, routing_type=TRAJECTORY, waypoints=[wp(x + 10, y, time=3)]), "NOT_RUNNING")


@pytest.mark.parametrize("fields, reason", [
    ({"waypoints": "east10"}, "MISSING_FIELD"),
    ({"routing_type": TRAJECTORY}, "MISSING_FIELD"),
    ({"routing_type": TRAJECTORY, "waypoints": "abs_back"}, "OUT_OF_RANGE"),
    ({"routing_type": TRAJECTORY, "time_mode": RELATIVE, "waypoints": "rel_zero"}, "MISSING_FIELD"),
    ({"routing_type": TRAJECTORY, "waypoints": "time_and_speed"}, "MALFORMED_REQUEST"),
    ({"routing_type": TRAJECTORY, "target_speed": 5, "waypoints": "east10"}, "MALFORMED_REQUEST"),
    ({"routing_type": ROUTE, "waypoints": "east10"}, "MALFORMED_REQUEST"),
    ({"routing_type": ROUTE, "waypoints": "far_off_road"}, "OUT_OF_RANGE"),
    ({"routing_type": TRAJECTORY, "waypoints": "distance_no_target"}, "MISSING_FIELD"),
    ({"routing_type": TRAJECTORY, "waypoints": "distance_unknown_target"}, "ENTITY_NOT_FOUND"),
    ({"routing_type": TRAJECTORY, "waypoints": "duration_zero"}, "OUT_OF_RANGE"),
], ids=["no routing_type", "no waypoints", "absolute time going back", "relative time 0",
        "time and speed", "target_speed on trajectory", "time on route", "route off the road",
        "distance without target", "distance unknown target", "duration 0"])
def test_refused(client, running, fields, reason):
    """실행 중 잘못된 SetRoute({fields})는 {reason} 으로 거절한다."""
    x, y, _ = where(client)
    sets = {
        "east10": [wp(x + 10, y, time=3)],
        "abs_back": [wp(x + 10, y, time=5), wp(x + 20, y, time=3)],
        "rel_zero": [wp(x + 10, y)],
        "time_and_speed": [wp(x + 10, y, time=3, speed=2)],
        "far_off_road": [wp(x, y + 5000)],
        "distance_no_target": [wp(x + 10, y, time=3, trigger=DISTANCE, trigger_value=5)],
        "distance_unknown_target": [wp(x + 10, y, time=3, trigger=DISTANCE, trigger_value=5, trigger_target="rt_nobody")],
        "duration_zero": [wp(x + 10, y, time=3, trigger=DURATION, trigger_value=0)],
    }
    request = dict(fields)
    if "waypoints" in request:
        request["waypoints"] = sets[request["waypoints"]]
    expect_error(lambda: set_route(client, **request), reason)


def test_refused_for_other_drivers(client, running):
    """제어 주체가 INTERNAL_AI 가 아닌 차량, 없는 차량은 거절한다."""
    x, y, _ = where(client, "rt_external")
    expect_error(lambda: set_route(client, "rt_external", routing_type=TRAJECTORY, waypoints=[wp(x + 10, y, time=3)]),
                 "WRONG_MODE")
    expect_error(lambda: set_route(client, "rt_nobody", routing_type=TRAJECTORY, waypoints=[wp(x + 10, y, time=3)]),
                 "ENTITY_NOT_FOUND")


def test_trajectory_absolute(client, running):
    """TRAJECTORY ABSOLUTE: 4 초에 첫 점, 8 초에 둘째 점에 도착해 멈춘다 (도로 없이도)."""
    x, y, _ = where(client)
    first, last = (x + 15, y), (x + 30, y)
    set_route(client, routing_type=TRAJECTORY, time_mode=ABSOLUTE,
              waypoints=[wp(*first, time=4), wp(*last, time=8)])
    start = time.time()
    with client.step("4 초 뒤 첫 점 근처"):
        time.sleep(4.0)
        assert near(where(client), first, 2.5)
    with client.step("둘째 점에서 정지"):
        stop = wait_stopped(client, 10)
        assert near(stop, last, 1.5)
        assert 7.0 <= time.time() - start <= 10.5


def test_trajectory_relative_and_speed(client, running):
    """TRAJECTORY RELATIVE: 구간 시간 4 초와 구간 속도 3.75 m/s(15 m → 4 초)로 ABSOLUTE 4·8 초와 같이 달린다."""
    x, y, _ = where(client)
    last = (x + 30, y)
    set_route(client, routing_type=TRAJECTORY, time_mode=RELATIVE,
              waypoints=[wp(x + 15, y, time=4), wp(*last, speed=3.75)])
    start = time.time()
    stop = wait_stopped(client, 12)
    assert near(stop, last, 1.5)
    assert 7.0 <= time.time() - start <= 10.5


def test_duration_trigger(client, running):
    """DURATION 트리거: 첫 점에서 3 초 서 있다가 다음 점으로 간다."""
    x, y, _ = where(client)
    first, last = (x + 10, y), (x + 20, y)
    set_route(client, routing_type=TRAJECTORY, time_mode=RELATIVE,
              waypoints=[wp(*first, time=2.5, trigger=DURATION, trigger_value=3), wp(*last, time=2.5)])
    with client.step("첫 점에서 정지"):
        assert near(wait_stopped(client, 6), first, 1.5)
        held_from = time.time()
    with client.step("3 초 정지 후 출발"):
        time.sleep(2.0)
        assert near(where(client), first, 0.5)
        stop = wait_stopped(client, 8)
        assert time.time() - held_from >= 3.0
        assert near(stop, last, 1.5)


def test_closed_loop_and_replace(client, running):
    """closed_loop: 마지막 점 뒤 시작점으로 돌아온다. 새 SetRoute 는 진행 중인 경로를 대체한다."""
    x, y, _ = where(client)
    start = (x, y)
    set_route(client, routing_type=TRAJECTORY, time_mode=RELATIVE, closed_loop=True,
              waypoints=[wp(x + 15, y, speed=5), wp(x + 15, y + 15, speed=5)])
    with client.step("한 바퀴 뒤 시작점 근처를 지난다"):
        end = time.time() + 20
        left, back = False, False
        while time.time() < end and not back:
            here = where(client)
            left = left or not near(here, start, 5)
            back = left and near(here, start, 3)
            time.sleep(0.2)
        assert back
    with client.step("새 경로로 대체되어 그 끝에서 멈춘다"):
        cx, cy, _ = where(client)
        target = (cx + 10, cy)
        set_route(client, routing_type=TRAJECTORY, time_mode=RELATIVE, waypoints=[wp(*target, time=3)])
        assert near(wait_stopped(client, 10), target, 1.5)


def test_route_on_lane(client, running):
    """ROUTE: 차선 위 점을 target_speed 로 따라가 마지막 점에서 멈춘다."""
    x, y, _ = where(client)
    lanes = client.call("GetRoadsNearby", location={"x": x, "y": y, "z": 0}, radius_m=30, max_lanes=8).get("lanes", [])
    lane = next((l for l in lanes if float(l.get("length_m", 0)) > 60 and len(l.get("center_line", [])) >= 2), None)
    if lane is None:
        pytest.skip("no lane of 60 m near the spot")
    a, b = lane["center_line"][0], lane["center_line"][-1]
    length = math.dist((a["x"], a["y"]), (b["x"], b["y"]))
    along = lambda d: (a["x"] + (b["x"] - a["x"]) * d / length, a["y"] + (b["y"] - a["y"]) * d / length)
    yaw = math.degrees(math.atan2(b["y"] - a["y"], b["x"] - a["x"]))
    # Put the vehicle on the lane, facing along it.
    sx, sy = along(10)
    client.call("SetEntityTransform", entity_id="rt_agent",
                transform={"location": {"x": sx, "y": sy, "z": 0}, "rotation": {"z": yaw}})
    time.sleep(0.5)
    last = along(40)
    set_route(client, routing_type=ROUTE, target_speed=6, waypoints=[wp(*along(25)), wp(*last)])
    stop = wait_stopped(client, 15)
    assert near(stop, last, 3.0)


def test_legacy_opcode(client, running):
    """0x1304 는 같은 요청을 바이트 배치로 받아 SetRoute 와 같이 동작하고, 레거시 응답(결과 코드)을 준다."""
    x, y, _ = where(client)
    last = (x + 20, y)
    with client.step("TRAJECTORY ABSOLUTE 3·6 초"):
        code, detail, _ = client.request_legacy(LEGACY_SET_ROUTE, legacy_payload(
            "rt_agent", 2, [(x + 10, y, 3.0), (last[0], last[1], 6.0)], time_mode=2))
        assert (code, detail) == (0, 0)
        assert near(wait_stopped(client, 10), last, 1.5)
    with client.step("같은 검사: 시간 역행은 OUT_OF_RANGE"):
        code, detail, _ = client.request_legacy(LEGACY_SET_ROUTE, legacy_payload(
            "rt_agent", 2, [(x + 10, y, 5.0), (x + 20, y, 3.0)], time_mode=2))
        assert code != 0 and client.reason_name(detail) == "OUT_OF_RANGE"
    with client.step("바이트 배치가 맞지 않으면 MALFORMED_REQUEST"):
        code, detail, _ = client.request_legacy(LEGACY_SET_ROUTE, legacy_payload(
            "rt_agent", 2, [(x + 10, y, 3.0)], time_mode=2, extra=b"\x00"))
        assert code != 0 and client.reason_name(detail) == "MALFORMED_REQUEST"


def test_edit_mode_keeps_route(client, edit_mode, realtime, make_vehicle):
    """편집 모드의 SetRoute 는 차량의 경로(에디터 경로)로 들어가고, 플레이를 시작하면 그 경로로 달린다."""
    make_vehicle("rt_agent", vehicle_config={"driving_mode": KIN, "control_source": AGENT})
    x, y, _ = where(client)
    last = (x + 20, y)
    with client.step("편집 모드에서 SetRoute (TRAJECTORY ABSOLUTE 3·6 초)"):
        set_route(client, routing_type=TRAJECTORY, time_mode=ABSOLUTE,
                  waypoints=[wp(x + 10, y, time=3), wp(*last, time=6)])
        assert near(where(client), (x, y), 0.5)  # nothing moves while editing
    with client.step("플레이 시작 → 경로대로 달려 멈춤"):
        client.call("SetScenarioMode", mode="SCENARIO_MODE_PLAY")
        client.call("ControlScenario", action="SCENARIO_ACTION_START")
        assert near(wait_stopped(client, 12), last, 1.5)
