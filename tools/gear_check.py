from __future__ import annotations

"""SetGear (0x0104000B) check against a running, logged-in simulator with a scenario open.

Checks the refusals (MISSING_FIELD, OUT_OF_RANGE for gears other than -1/0/1 - 2 and above are kept
for manual gears -, NOT_RUNNING, ENTITY_NOT_FOUND, WRONG_MODE for a kinematic vehicle and for one not
driven from outside), then drives a temporary DYNAMICS EXTERNAL_AD vehicle facing east: reverse with
throttle until it backs up, drive with throttle until it moves faster than 5 km/h, reverse refused
there (WRONG_MODE), brake to a stop, reverse taken again. The vehicles are temporary (created while
playing) and gone after the stop; nothing is saved.

    python tools/gear_check.py --vehicle gv_car_hdioniq5_2023 --x 250 --y -300

Pick a free, straight, flat stretch of road for --x/--y (map frame metres) with room to drive about
30 m east and a few metres west.

A vehicle set up to reverse on the brake (bReverseAsBrake) may shift back to drive on the throttle by
itself; then the backing-up step fails and the brake moves it back instead (see SetGearRequest).
"""

import argparse
import sys
import time
from pathlib import Path
from typing import Callable, Optional

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import transport.protocol_defs as proto                       # noqa: E402
from transport.proto_client import ProtoCallError, ProtoClient  # noqa: E402

# Reverse is refused above this forward speed (SetGearRequest).
MAX_REVERSE_KPH = 5.0

failures = 0


def step(label: str, call: Callable[[], dict], expect_reason: Optional[str] = None) -> Optional[dict]:
    """Runs one call. expect_reason: the failure reason name the call must answer with."""
    global failures
    start = time.time()
    try:
        resp = call()
    except ProtoCallError as e:
        ok = expect_reason is not None and e.reason_name == expect_reason
        failures += 0 if ok else 1
        print(f"  {'OK  ' if ok else 'FAIL'} {label}: {e.reason_name} {e.message}  ({time.time() - start:.1f}s)")
        return None
    ok = expect_reason is None
    failures += 0 if ok else 1
    shown = f" {resp}" if resp else ""
    print(f"  {'OK  ' if ok else 'FAIL'} {label}:{shown}  ({time.time() - start:.1f}s)"
          + ("" if ok else f"  expected {expect_reason}"))
    return resp


def check(label: str, ok: bool, detail: str = "") -> None:
    global failures
    failures += 0 if ok else 1
    print(f"  {'OK  ' if ok else 'FAIL'} {label}{f'  ({detail})' if detail else ''}")


def state(client: ProtoClient, name: str) -> dict:
    s = client.call("GetEntityState", entity_id=name)
    loc = s.get("transform", {}).get("location", {})
    return {"x": loc.get("x", 0.0), "y": loc.get("y", 0.0), "kph": s.get("speed_mps", 0.0) * 3.6}


def shown(s: dict) -> str:
    return f"xy ({s['x']:.2f}, {s['y']:.2f})  speed {s['kph']:.1f} km/h"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ip", default=proto.TCP_SERVER_IP)
    ap.add_argument("--port", type=int, default=proto.TCP_SERVER_PORT)
    ap.add_argument("--vehicle", required=True, help="vehicle model name with both driving modes")
    ap.add_argument("--x", type=float, required=True, help="free road, map x (m)")
    ap.add_argument("--y", type=float, required=True, help="free road, map y (m)")
    ap.add_argument("--timeout", type=float, default=310.0)
    args = ap.parse_args()

    with ProtoClient(args.ip, args.port, timeout=args.timeout) as client:
        client.load_schema()
        control = lambda a: (lambda: client.call("ControlScenario", action=f"SCENARIO_ACTION_{a}"))
        gear = lambda name, g: (lambda: client.call("SetGear", entity_id=name, gear=g))
        drive = lambda name, t=0.0, b=0.0: (
            lambda: client.call("ManualControl", entity_id=name, throttle=t, brake=b, steering=0.0))

        print("[1] Refusals before a run")
        step("SetGear without entity_id", gear("", 1), "MISSING_FIELD")
        step("SetGear -2", gear("gr_dyn", -2), "OUT_OF_RANGE")
        step("SetGear 2 (manual gear, kept for later)", gear("gr_dyn", 2), "OUT_OF_RANGE")
        step("SetScenarioMode PLAY", lambda: client.call("SetScenarioMode", mode="SCENARIO_MODE_PLAY"))
        step("SetGear while stopped", gear("gr_dyn", -1), "NOT_RUNNING")

        print("[2] Temporary vehicles facing east, then START")
        pose = lambda dy: {"location": {"x": args.x, "y": args.y + dy}, "rotation": {"z": 0.0}}
        create = lambda name, dy, config: (lambda: client.call(
            "CreateEntity", entity_id=name, model_name=args.vehicle, initial_transform=pose(dy), vehicle_config=config))
        dyn, kin = "VEHICLE_DRIVING_MODE_DYNAMICS", "VEHICLE_DRIVING_MODE_KINEMATICS"
        ext = "VEHICLE_CONTROL_SOURCE_EXTERNAL_AD"
        step("CreateEntity gr_dyn (DYNAMICS, EXTERNAL_AD)", create("gr_dyn", 0, {"driving_mode": dyn, "control_source": ext}))
        step("CreateEntity gr_kin (KINEMATICS, EXTERNAL_AD)", create("gr_kin", 10, {"driving_mode": kin, "control_source": ext}))
        step("CreateEntity gr_none (DYNAMICS, no control source)", create("gr_none", -10, {"driving_mode": dyn}))
        step("ControlScenario START", control("START"))
        time.sleep(1.5)

        print("[3] Refusals while running")
        step("SetGear unknown entity", gear("gr_nobody", 1), "ENTITY_NOT_FOUND")
        step("SetGear kinematic vehicle", gear("gr_kin", -1), "WRONG_MODE")
        step("SetGear vehicle with no control source", gear("gr_none", -1), "WRONG_MODE")

        print("[4] Reverse backs up")
        start = state(client, "gr_dyn")
        print(f"  SEEN start                  {shown(start)}")
        step("SetGear -1", gear("gr_dyn", -1))
        step("ManualControl throttle 0.3", drive("gr_dyn", t=0.3))
        time.sleep(4.0)
        backed = state(client, "gr_dyn")
        print(f"  SEEN after 4 s throttle     {shown(backed)}")
        check("moved west (backed up)", backed["x"] - start["x"] < -0.5, f"dx {backed['x'] - start['x']:+.2f} m")
        step("ManualControl brake 1", drive("gr_dyn", b=1.0))
        time.sleep(3.0)

        print("[5] Reverse refused when fast forward")
        step("SetGear 1", gear("gr_dyn", 1))
        step("ManualControl throttle 0.5", drive("gr_dyn", t=0.5))
        deadline = time.monotonic() + 8.0
        while state(client, "gr_dyn")["kph"] <= MAX_REVERSE_KPH * 2 and time.monotonic() < deadline:
            time.sleep(0.2)
        fast = state(client, "gr_dyn")
        print(f"  SEEN driving                {shown(fast)}")
        check("faster than 10 km/h", fast["kph"] > MAX_REVERSE_KPH * 2, f"{fast['kph']:.1f} km/h")
        step("SetGear -1 while fast", gear("gr_dyn", -1), "WRONG_MODE")

        step("ManualControl brake 1", drive("gr_dyn", b=1.0))
        deadline = time.monotonic() + 8.0
        while state(client, "gr_dyn")["kph"] > 1.0 and time.monotonic() < deadline:
            time.sleep(0.2)
        print(f"  SEEN braked                 {shown(state(client, 'gr_dyn'))}")
        step("SetGear -1 after the stop", gear("gr_dyn", -1))
        step("SetGear 0", gear("gr_dyn", 0))

        step("ControlScenario STOP", control("STOP"))

    print(f"{'all OK' if failures == 0 else f'{failures} failure(s)'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
