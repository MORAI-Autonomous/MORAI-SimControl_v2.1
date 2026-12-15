"""Path Follow: drive a vehicle along a path with Pure Pursuit (steering) and PID (pedals).

Everything goes through the simulator API: GetEntityState for the pose and speed, ManualControl for the
pedals and the steering (the vehicle's control source must be EXTERNAL_AD). The path is either read
from a CSV file (x, y columns) or built from the map: the lane under the vehicle, then its successors,
taking the straightest one at a fork, extended while the vehicle drives.
"""
from __future__ import annotations

import io
import math
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np

from transport.proto_client import ProtoCallError

from autonomous_driving.control.pid import Pid
from autonomous_driving.control.pure_pursuit import PurePursuit
from autonomous_driving.localization.path_manager import PathManager
from autonomous_driving.localization.point import Point
from autonomous_driving.vehicle_state import VehicleState

RATE_HZ = 30.0
MAX_STEER_RAD = 0.5         # steering 1.0 = this wheel angle (as the old runner)
WHEELBASE = 2.35
SPACING_M = 1.0             # path points are resampled to this spacing
AHEAD_M = 1500.0            # map path: build this far ahead ...
EXTEND_LEFT_M = 400.0       # ... and extend when less than this is left
LOCAL_PATH = 50
LAT_ACCEL = 2.5             # m/s2 allowed in curves: v = sqrt(LAT_ACCEL / curvature)
DECEL = 2.0                 # m/s2 planned braking, so the speed drops before a curve, not in it
CURVE_SPAN_M = 6.0          # curvature from points this far either side
MIN_CURVE_KPH = 10.0
# Gap keeping: the nearest vehicle on the path ahead (simulator ground truth, not sensors)
LEAD_POLL_S = 0.2           # ListEntities rate
LEAD_RANGE_M = 80.0         # look this far along the path
LEAD_LANE_HALF_M = 2.0      # a vehicle counts when this close to the path
VEHICLE_LENGTH_M = 4.8      # centre-to-centre distance minus this = bumper gap
STOP_GAP_M = 5.0            # gap kept when stopped behind
TIME_GAP_S = 1.5            # extra gap per m/s of own speed
GAP_GAIN = 0.3              # m/s of speed per m of gap error
MIN_LFD_M = 5.0            # Pure Pursuit look-ahead floor

Call = Callable[..., Dict[str, Any]]


def _resample(points: List[Tuple[float, float]], spacing: float = SPACING_M) -> List[Tuple[float, float]]:
    out: List[Tuple[float, float]] = []
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        seg = math.hypot(x1 - x0, y1 - y0)
        n = max(1, int(seg / spacing))
        for k in range(n):
            t = k / n
            out.append((x0 + (x1 - x0) * t, y0 + (y1 - y0) * t))
    if points:
        out.append(points[-1])
    return out


def speed_profile(points: List[Tuple[float, float]], max_mps: float, closed: bool) -> List[float]:
    """Speed per point: curve limit from the lateral acceleration, then a backward pass so the
    vehicle brakes at DECEL ahead of each curve (and ahead of the end of an open path)."""
    n = len(points)
    if n == 0:
        return []
    k = max(1, int(round(CURVE_SPAN_M / SPACING_M)))
    floor = min(max_mps, MIN_CURVE_KPH / 3.6)
    v = [max_mps] * n
    for i in range(n):
        a, c = i - k, i + k
        if closed:
            a, c = a % n, c % n
        elif a < 0 or c >= n:
            continue
        (x0, y0), (x1, y1), (x2, y2) = points[a], points[i], points[c]
        # curvature of the circle through three points: 4 * area / (product of the sides)
        cross = (x1 - x0) * (y2 - y0) - (y1 - y0) * (x2 - x0)
        sides = math.hypot(x1 - x0, y1 - y0) * math.hypot(x2 - x1, y2 - y1) * math.hypot(x2 - x0, y2 - y0)
        if sides <= 1e-9:
            continue
        curv = 2.0 * abs(cross) / sides
        if curv > 1e-6:
            v[i] = max(floor, min(max_mps, math.sqrt(LAT_ACCEL / curv)))
    if not closed:
        for i in range(max(0, n - 10), n):
            v[i] = 0.0
    # backward pass (twice round a closed path so the wrap is covered)
    passes = 2 if closed else 1
    for _ in range(passes):
        for i in range(n - 2, -1, -1) if not closed else range(n - 1, -1, -1):
            j = (i + 1) % n
            v[i] = min(v[i], math.sqrt(v[j] * v[j] + 2.0 * DECEL * SPACING_M))
    return v


def _heading(points: List[Tuple[float, float]], at_end: bool) -> float:
    if len(points) < 2:
        return 0.0
    (x0, y0), (x1, y1) = (points[-2], points[-1]) if at_end else (points[0], points[1])
    return math.atan2(y1 - y0, x1 - x0)


def _angle_diff(a: float, b: float) -> float:
    return abs((a - b + math.pi) % (2 * math.pi) - math.pi)


def load_csv(path: str) -> List[Tuple[float, float]]:
    import csv
    with io.open(path, encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    if not rows or "x" not in rows[0] or "y" not in rows[0]:
        raise ValueError("CSV 에 x, y 열이 필요합니다")
    return [(float(r["x"]), float(r["y"])) for r in rows]


class MapRoute:
    """Lane chain from the map, grown on demand."""

    def __init__(self, call: Call) -> None:
        self._call = call
        self.points: List[Tuple[float, float]] = []
        self.links: List[str] = []
        self._next: List[str] = []
        self.dead_end = False

    def start(self, x: float, y: float, z: float, yaw: float) -> None:
        lanes = self._call("GetRoadsNearby", location={"x": x, "y": y, "z": z}, radius_m=6.0,
                           max_lanes=8).get("lanes", [])
        best, best_score = None, 1e9
        for lane in lanes:
            pts = [(p.get("x", 0.0), p.get("y", 0.0)) for p in lane.get("center_line", [])]
            if len(pts) < 2:
                continue
            # the lane under the vehicle that runs its way
            seg = self._nearest_heading(pts, x, y)
            score = float(lane.get("distance_m", 0.0)) + 10.0 * _angle_diff(seg, yaw)
            if score < best_score:
                best, best_score = lane, score
        if best is None:
            raise RuntimeError("차량 아래에서 차로를 찾지 못했습니다")
        pts = _resample([(p.get("x", 0.0), p.get("y", 0.0)) for p in best["center_line"]])
        i = min(range(len(pts)), key=lambda k: (pts[k][0] - x) ** 2 + (pts[k][1] - y) ** 2)
        self.points = pts[i:]
        self.links = [best.get("link_id", "")]
        self._next = list(best.get("successor_ids", []))
        self.extend(AHEAD_M)

    @staticmethod
    def _nearest_heading(pts: List[Tuple[float, float]], x: float, y: float) -> float:
        i = min(range(len(pts) - 1), key=lambda k: (pts[k][0] - x) ** 2 + (pts[k][1] - y) ** 2)
        return math.atan2(pts[i + 1][1] - pts[i][1], pts[i + 1][0] - pts[i][0])

    def extend(self, metres: float) -> bool:
        """Append successor lanes until `metres` more are added. False when nothing could be added."""
        added = 0.0
        while added < metres and not self.dead_end:
            if not self._next:
                self.dead_end = True
                break
            end_heading = _heading(self.points, at_end=True)
            best, best_diff = None, 1e9
            for link_id in self._next:
                lane = self._call("GetLinkConnections", link_id=link_id).get("lane", {})
                pts = [(p.get("x", 0.0), p.get("y", 0.0)) for p in lane.get("center_line", [])]
                if len(pts) < 2:
                    continue
                diff = _angle_diff(_heading(pts, at_end=False), end_heading)
                if diff < best_diff:
                    best, best_diff = (lane, pts), diff
            if best is None:
                self.dead_end = True
                break
            lane, pts = best
            pts = _resample(pts)
            if self.points and math.hypot(pts[0][0] - self.points[-1][0], pts[0][1] - self.points[-1][1]) < 0.5:
                pts = pts[1:]
            self.points.extend(pts)
            self.links.append(lane.get("link_id", ""))
            self._next = list(lane.get("successor_ids", []))
            added += float(lane.get("length_m", 0.0)) or len(pts) * SPACING_M
        return added > 0


class PathFollower:
    """One vehicle, one thread at RATE_HZ."""

    def __init__(self, call: Call, entity_id: str, max_kph: float, csv_points: Optional[List] = None,
                 closed: bool = False) -> None:
        self._call = call
        self.entity_id = entity_id
        self.max_kph = max_kph
        self._csv = csv_points
        self._closed = closed
        self._route: Optional[MapRoute] = None
        self._manager: Optional[PathManager] = None
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.lock = threading.Lock()
        # read by the UI
        self.state = "준비"
        self.error = ""
        self.speed_kph = 0.0
        self.throttle = self.brake = self.steer = 0.0
        self.progress_m = 0.0
        self.path_m = 0.0
        self.path_xy: List[Tuple[float, float]] = []
        self.lead_id = ""
        self.lead_gap_m: Optional[float] = None
        self._lead: Optional[Tuple[str, float, float]] = None   # id, gap, speed
        self._lead_at = 0.0

    # ---- lifecycle --------------------------------------------------------------

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, daemon=True, name=f"pathfollow-{self.entity_id}")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def set_max_kph(self, kph: float) -> None:
        self.max_kph = kph
        if self._manager is not None:
            self._rebuild_profile()

    # ---- path ---------------------------------------------------------------------

    def _make_manager(self, points: List[Tuple[float, float]], keep_wp: int = 0) -> None:
        manager = PathManager([Point(x, y) for x, y in points], self._closed, LOCAL_PATH)
        manager._last_wp = keep_wp
        self._manager = manager
        self._rebuild_profile()
        with self.lock:
            self.path_xy = points
            self.path_m = len(points) * SPACING_M

    def _rebuild_profile(self) -> None:
        manager = self._manager
        if manager is None:
            return
        manager.velocity_profile = speed_profile([(p.x, p.y) for p in manager.path], self.max_kph / 3.6,
                                                 self._closed)

    def _build_path(self, st: Dict[str, Any]) -> None:
        loc = st.get("transform", {}).get("location", {})
        yaw = math.radians(st.get("transform", {}).get("rotation", {}).get("z", 0.0))
        if self._csv is not None:
            pts = _resample(self._csv) if len(self._csv) > 1 else self._csv
            x, y = loc.get("x", 0.0), loc.get("y", 0.0)
            i = min(range(len(pts)), key=lambda k: (pts[k][0] - x) ** 2 + (pts[k][1] - y) ** 2)
            self._make_manager(pts, keep_wp=i)
            return
        self._route = MapRoute(self._call)
        self._route.start(loc.get("x", 0.0), loc.get("y", 0.0), loc.get("z", 0.0), yaw)
        self._make_manager(self._route.points)

    def _maybe_extend(self) -> None:
        route, manager = self._route, self._manager
        if route is None or manager is None or route.dead_end:
            return
        left = (len(manager.path) - manager._last_wp) * SPACING_M
        if left > EXTEND_LEFT_M:
            return
        # Drop what is far behind so the path stays short
        cut = max(0, manager._last_wp - 50)
        route.points = route.points[cut:]
        if route.extend(AHEAD_M):
            self._make_manager(route.points, keep_wp=manager._last_wp - cut)

    # ---- lead vehicle -------------------------------------------------------------

    def _find_lead(self, speed: float) -> Optional[Tuple[str, float, float]]:
        """(id, bumper gap m, speed m/s) of the nearest vehicle on the path ahead, refreshed at LEAD_POLL_S."""
        now = time.monotonic()
        if now - self._lead_at < LEAD_POLL_S:
            return self._lead
        self._lead_at = now
        manager = self._manager
        path = manager.path
        n = len(path)
        start = manager._last_wp
        steps = int(LEAD_RANGE_M / SPACING_M)
        best: Optional[Tuple[str, float]] = None
        for ent in self._call("ListEntities").get("entities", []):
            eid = ent.get("entity_id", "")
            if eid == self.entity_id or ent.get("type") != "ENTITY_TYPE_VEHICLE":
                continue
            loc = ent.get("transform", {}).get("location", {})
            ex, ey = loc.get("x", 0.0), loc.get("y", 0.0)
            near_i, near_d = -1, LEAD_LANE_HALF_M * LEAD_LANE_HALF_M
            for k in range(1, steps + 1):
                i = start + k
                if self._closed:
                    i %= n
                elif i >= n:
                    break
                d = (path[i].x - ex) ** 2 + (path[i].y - ey) ** 2
                if d < near_d:
                    near_i, near_d = k, d
            if near_i < 0:
                continue
            gap = near_i * SPACING_M - VEHICLE_LENGTH_M
            if best is None or gap < best[1]:
                best = (eid, gap)
        if best is None:
            self._lead = None
        else:
            lead_speed = float(self._call("GetEntityState", entity_id=best[0]).get("speed_mps", 0.0))
            self._lead = (best[0], best[1], lead_speed)
        return self._lead

    @staticmethod
    def _gap_speed(own: float, gap: float, lead_speed: float) -> float:
        want = STOP_GAP_M + TIME_GAP_S * own
        if gap <= STOP_GAP_M:
            return 0.0
        return max(0.0, lead_speed + GAP_GAIN * (gap - want))

    # ---- loop ---------------------------------------------------------------------

    def _run(self) -> None:
        period = 1.0 / RATE_HZ
        pid = Pid(p_gain=0.075, i_gain=0.0001, d_gain=0.025, sampling_time=period)
        # Short look-ahead at low speed, or the vehicle cuts inside the curves it slows down for
        pursuit = PurePursuit(lfd_gain=0.65, wheelbase=WHEELBASE, min_lfd=MIN_LFD_M, max_lfd=30)
        try:
            from simcontrol_app.sim_checks import wait_until_playing
            if not wait_until_playing(self._call, self._stop, lambda: setattr(self, "state", "시나리오 재생 대기")):
                self.state = "정지"
                return
            self.state = "경로 만드는 중"
            self._build_path(self._call("GetEntityState", entity_id=self.entity_id))
            self.state = "주행 중"
            while not self._stop.is_set():
                t0 = time.perf_counter()
                st = self._call("GetEntityState", entity_id=self.entity_id)
                tf = st.get("transform", {})
                loc, rot = tf.get("location", {}), tf.get("rotation", {})
                speed = float(st.get("speed_mps", 0.0))
                vs = VehicleState(loc.get("x", 0.0), loc.get("y", 0.0), math.radians(rot.get("z", 0.0)), speed)
                self._maybe_extend()
                manager = self._manager
                local, target = manager.get_local_path(vs)
                target = min(target, self.max_kph / 3.6)
                lead = self._find_lead(speed)
                if lead is not None:
                    target = min(target, self._gap_speed(speed, lead[1], lead[2]))
                acc = pid.get_output(target, speed)
                pursuit.path = local
                pursuit.vehicle_state = vs
                steer = float(np.clip(pursuit.calculate_steering_angle() / MAX_STEER_RAD, -1.0, 1.0))
                throttle, brake = (min(acc, 1.0), 0.0) if acc > 0 else (0.0, min(-acc, 1.0))
                at_end = not self._closed and manager._last_wp >= len(manager.path) - 2 and \
                    (self._route is None or self._route.dead_end)
                if at_end:
                    throttle, brake = 0.0, 1.0
                self._call("ManualControl", entity_id=self.entity_id, throttle=throttle, brake=brake,
                           steering=steer)
                with self.lock:
                    self.speed_kph = speed * 3.6
                    self.throttle, self.brake, self.steer = throttle, brake, steer
                    self.progress_m = manager._last_wp * SPACING_M
                    self.lead_id, self.lead_gap_m = (lead[0], lead[1]) if lead else ("", None)
                    if at_end:
                        self.state = "경로 끝 (정지)"
                self._stop.wait(max(0.0, period - (time.perf_counter() - t0)))
            self.state = "정지"
        except Exception as exc:
            text = str(exc)
            if "NOT_RUNNING" in text:
                # The scenario stopped (or was never playing): a normal end, not a failure
                self.state = "시나리오 정지로 멈춤" if self.state == "주행 중" else "시나리오가 재생 중이 아님"
                return
            if self._stop.is_set() or not isinstance(exc, ProtoCallError):
                # Connection gone (simulator closed) or stopped while a call was in flight
                self.state = "정지" if self._stop.is_set() else "연결 끊김으로 멈춤"
                return
            if "WRONG_MODE" in text:
                text += " · Control Source 가 EXTERNAL_AD 이고 DYNAMICS 인 차량이어야 합니다"
            self.error = text
            self.state = "오류"
        finally:
            try:
                self._call("ManualControl", entity_id=self.entity_id, throttle=0.0, brake=1.0, steering=0.0)
            except Exception:
                pass
