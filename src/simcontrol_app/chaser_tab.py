"""Examples > Chaser: one vehicle drives at another entity (collision / cut-in tests).

The chaser (EXTERNAL_AD) steers straight at the target's current position (pure pursuit on one point)
and keeps a speed: the target's speed times a factor, or a fixed speed. It can wait until the target
moves faster than a trigger speed. Both states come from GetEntityState; the chaser is driven with
ManualControl. It stops on request, when the run ends, or (optional) when it gets close enough.
"""
from __future__ import annotations

import math
import threading
import time
from typing import Any, Callable, Dict, List, Optional

import dearpygui.dearpygui as dpg
import numpy as np

from autonomous_driving.control.pid import Pid
from simcontrol_app import log_store
from simcontrol_app.sim_checks import prepare_run, wait_until_playing
from transport.proto_client import ProtoCallError
from utils import ui_queue

C_TEXT = (231, 232, 238)
C_MUTED = (160, 162, 175)
C_FAINT = (120, 122, 135)
C_PASS = (80, 200, 120)
C_WARN = (240, 170, 60)
C_FAIL = (235, 90, 90)
LEFT_W = 360
RATE_HZ = 30.0
MAX_STEER_RAD = 0.5
WHEELBASE = 2.35
LFD_MIN, LFD_MAX, STEER_GAIN = 3.0, 15.0, 1.35
SPEED_MODES = ["대상 속도 × 배율", "고정 속도"]


class Chaser:
    def __init__(self, call: Callable[..., Dict[str, Any]], chaser: str, target: str, cfg: Dict[str, Any]) -> None:
        self._call = call
        self.chaser, self.target, self.cfg = chaser, target, cfg
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True, name=f"chaser-{chaser}")
        self.lock = threading.Lock()
        self.state = "준비"
        self.error = ""
        self.distance = self.speed_kph = self.target_kph = self.goal_kph = 0.0
        self.throttle = self.brake = self.steer = 0.0
        self.min_distance = float("inf")

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    @property
    def running(self) -> bool:
        return self._thread.is_alive()

    def _pose(self, eid: str):
        st = self._call("GetEntityState", entity_id=eid)
        tf = st.get("transform", {})
        loc, rot = tf.get("location", {}), tf.get("rotation", {})
        return loc.get("x", 0.0), loc.get("y", 0.0), math.radians(rot.get("z", 0.0)), float(st.get("speed_mps", 0.0))

    def _run(self) -> None:
        period = 1.0 / RATE_HZ
        pid = Pid(p_gain=0.075, i_gain=0.0001, d_gain=0.025, sampling_time=period)
        cfg = self.cfg
        armed = cfg["trigger_kph"] <= 0
        try:
            if not wait_until_playing(self._call, self._stop, lambda: setattr(self, "state", "시나리오 재생 대기")):
                self.state = "정지"
                return
            self.state = "대상 출발 대기" if not armed else "추격 중"
            while not self._stop.is_set():
                t0 = time.perf_counter()
                cx, cy, cyaw, cv = self._pose(self.chaser)
                tx, ty, _tyaw, tv = self._pose(self.target)
                dx, dy = tx - cx, ty - cy
                dist = math.hypot(dx, dy)
                if not armed and tv * 3.6 >= cfg["trigger_kph"]:
                    armed = True
                    self.state = "추격 중"
                if not armed:
                    throttle, brake, steer, goal = 0.0, 0.5, 0.0, 0.0
                else:
                    goal = tv * 3.6 * cfg["factor"] if cfg["mode"] == SPEED_MODES[0] else cfg["fixed_kph"]
                    goal = min(goal, cfg["max_kph"])
                    acc = pid.get_output(goal / 3.6, cv)
                    throttle, brake = (min(acc, 1.0), 0.0) if acc > 0 else (0.0, min(-acc, 1.0))
                    local_x = math.cos(-cyaw) * dx - math.sin(-cyaw) * dy
                    local_y = math.sin(-cyaw) * dx + math.cos(-cyaw) * dy
                    theta = math.atan2(local_y, local_x)
                    lfd = float(np.clip(dist, LFD_MIN, LFD_MAX))
                    steer_rad = math.atan2(2.0 * WHEELBASE * math.sin(theta), lfd) * STEER_GAIN
                    steer = float(np.clip(steer_rad / MAX_STEER_RAD, -1.0, 1.0))
                done = cfg["stop_m"] > 0 and dist <= cfg["stop_m"]
                if done:
                    throttle, brake, steer = 0.0, 1.0, 0.0
                self._call("ManualControl", entity_id=self.chaser, throttle=throttle, brake=brake, steering=steer)
                with self.lock:
                    self.distance, self.speed_kph, self.target_kph, self.goal_kph = dist, cv * 3.6, tv * 3.6, goal
                    self.throttle, self.brake, self.steer = throttle, brake, steer
                    self.min_distance = min(self.min_distance, dist)
                if done:
                    self.state = f"도착 ({dist:.1f} m 이내)"
                    return
                self._stop.wait(max(0.0, period - (time.perf_counter() - t0)))
            self.state = "정지"
        except Exception as exc:
            text = str(exc)
            if "NOT_RUNNING" in text:
                self.state = "시나리오 정지로 멈춤"
                return
            if self._stop.is_set() or not isinstance(exc, ProtoCallError):
                self.state = "정지" if self._stop.is_set() else "연결 끊김으로 멈춤"
                return
            if "WRONG_MODE" in text:
                text += " · 추격 차량의 Control Source 가 EXTERNAL_AD 이고 DYNAMICS 여야 합니다"
            self.error, self.state = text, "오류"
        finally:
            try:
                self._call("ManualControl", entity_id=self.chaser, throttle=0.0, brake=1.0, steering=0.0)
            except Exception:
                pass


class ChaserTab:
    def __init__(self, call: Callable[..., Dict[str, Any]], is_connected: Callable[[], bool]) -> None:
        self._call = call
        self._is_connected = is_connected
        self.runner: Optional[Chaser] = None
        self._shown_running: Optional[bool] = None

    def build(self, parent: int | str) -> None:
        with dpg.group(horizontal=True, tag="cs_body", parent=parent, show=False):
            with dpg.child_window(tag="cs_left", width=LEFT_W, border=True):
                with dpg.group(horizontal=True):
                    dpg.add_text("누가 · 누구를", color=C_TEXT)
                    dpg.add_button(label="새로 고침", callback=self.refresh)
                with dpg.group(horizontal=True):
                    dpg.add_text("추격 차량", color=C_MUTED)
                    dpg.add_combo([], tag="cs_chaser", width=-1)
                dpg.add_text("EXTERNAL_AD 차량이어야 합니다.", color=C_FAINT)
                with dpg.group(horizontal=True):
                    dpg.add_text("대상      ", color=C_MUTED)
                    dpg.add_combo([], tag="cs_target", width=-1)
                dpg.add_text("차량 · 보행자 · 장애물 무엇이든 됩니다.", color=C_FAINT)
                dpg.add_spacer(height=8)
                dpg.add_text("속도", color=C_TEXT)
                dpg.add_radio_button(SPEED_MODES, tag="cs_mode", default_value=SPEED_MODES[0],
                                     callback=lambda: self._show_mode())
                with dpg.group(horizontal=True, tag="cs_factor_row"):
                    dpg.add_text("배율", color=C_MUTED)
                    dpg.add_input_float(tag="cs_factor", default_value=1.2, width=140, step=0.1, format="x%.1f",
                                        min_value=0.1, max_value=5.0, min_clamped=True, max_clamped=True)
                with dpg.group(horizontal=True, tag="cs_fixed_row", show=False):
                    dpg.add_text("속도", color=C_MUTED)
                    dpg.add_input_float(tag="cs_fixed", default_value=40.0, width=140, step=5.0, format="%.0f km/h",
                                        min_value=1.0, min_clamped=True)
                with dpg.group(horizontal=True):
                    dpg.add_text("최고", color=C_MUTED)
                    dpg.add_input_float(tag="cs_max", default_value=100.0, width=140, step=10.0, format="%.0f km/h",
                                        min_value=5.0, min_clamped=True)
                dpg.add_spacer(height=8)
                dpg.add_text("시작 · 끝", color=C_TEXT)
                with dpg.group(horizontal=True):
                    dpg.add_text("대상이", color=C_MUTED)
                    dpg.add_input_float(tag="cs_trigger", default_value=5.0, width=120, step=1.0, format="%.0f km/h",
                                        min_value=0.0, min_clamped=True)
                    dpg.add_text("넘으면 출발", color=C_MUTED)
                dpg.add_text("0 이면 바로 출발합니다. 그 전까지는 브레이크를 밟고 기다립니다.", color=C_FAINT,
                             wrap=LEFT_W - 20)
                with dpg.group(horizontal=True):
                    dpg.add_text("거리", color=C_MUTED)
                    dpg.add_input_float(tag="cs_stop", default_value=0.0, width=120, step=1.0, format="%.1f m",
                                        min_value=0.0, min_clamped=True)
                    dpg.add_text("이내면 멈춤 (0 = 안 멈춤)", color=C_MUTED)
                dpg.add_spacer(height=10)
                dpg.add_button(tag="cs_btn", label="▶ 시작", width=-1, height=40, callback=self._toggle)
                dpg.bind_item_theme("cs_btn", "th_primary")
            with dpg.child_window(tag="cs_right", border=True):
                dpg.add_text("추격 상태", color=C_TEXT)
                dpg.add_text("", tag="cs_state", color=C_MUTED)
                with dpg.table(header_row=True, row_background=True, policy=dpg.mvTable_SizingStretchProp):
                    dpg.add_table_column(label="항목", init_width_or_weight=1.0)
                    dpg.add_table_column(label="값", init_width_or_weight=2.0)
                    for key, label in (("dist", "거리"), ("min", "최소 거리"), ("speed", "추격 차량 속도"),
                                       ("tspeed", "대상 속도"), ("goal", "목표 속도"), ("thr", "Throttle"),
                                       ("brk", "Brake"), ("steer", "Steer")):
                        with dpg.table_row():
                            dpg.add_text(label, color=C_MUTED)
                            dpg.add_text("-", tag=f"cs_v_{key}")
                dpg.add_text("", tag="cs_error", color=C_FAIL, wrap=800)

    def _show_mode(self) -> None:
        fixed = dpg.get_value("cs_mode") == SPEED_MODES[1]
        dpg.configure_item("cs_factor_row", show=not fixed)
        dpg.configure_item("cs_fixed_row", show=fixed)

    def show(self, visible: bool) -> None:
        dpg.configure_item("cs_body", show=visible)
        if visible and self._is_connected() and not dpg.get_item_configuration("cs_target").get("items"):
            self.refresh()

    def set_size(self, width: int, height: int) -> None:
        dpg.configure_item("cs_left", height=height - 40)
        dpg.configure_item("cs_right", width=width - LEFT_W - 16, height=height - 40)

    def refresh(self, *_: Any) -> None:
        if not self._is_connected():
            return

        def worker() -> None:
            try:
                ents = self._call("ListEntities").get("entities", [])
            except Exception as exc:
                ui_queue.post(lambda m=str(exc): log_store.error("예제", f"객체 목록 실패: {m}"))
                return
            ents = [e for e in ents if e.get("entity_id") and e.get("type") != "ENTITY_TYPE_SENSOR"]
            cars = [e["entity_id"] for e in ents if e.get("type") == "ENTITY_TYPE_VEHICLE"]
            ui_queue.post(lambda: self._fill(cars, [e["entity_id"] for e in ents]))
        threading.Thread(target=worker, daemon=True).start()

    def _fill(self, cars: List[str], targets: List[str]) -> None:
        dpg.configure_item("cs_chaser", items=cars)
        dpg.configure_item("cs_target", items=targets)
        if cars and dpg.get_value("cs_chaser") not in cars:
            dpg.set_value("cs_chaser", cars[0])
        if targets and dpg.get_value("cs_target") not in targets:
            others = [t for t in targets if t != dpg.get_value("cs_chaser")]
            dpg.set_value("cs_target", (others or targets)[0])

    def _toggle(self) -> None:
        if self.runner is not None and self.runner.running:
            self.runner.stop()
            return
        chaser, target = dpg.get_value("cs_chaser"), dpg.get_value("cs_target")
        if not self._is_connected() or not chaser or not target:
            log_store.warn("예제", "추격 차량과 대상을 고르세요")
            return
        if chaser == target:
            log_store.warn("예제", "추격 차량과 대상이 같습니다")
            return
        cfg = {"mode": dpg.get_value("cs_mode"), "factor": float(dpg.get_value("cs_factor")),
               "fixed_kph": float(dpg.get_value("cs_fixed")), "max_kph": float(dpg.get_value("cs_max")),
               "trigger_kph": float(dpg.get_value("cs_trigger")), "stop_m": float(dpg.get_value("cs_stop"))}
        prepare_run(self._call, "Chaser")
        self.runner = Chaser(self._call, chaser, target, cfg)
        self.runner.start()
        log_store.info("예제", f"Chaser 시작 {chaser} → {target}")

    def stop(self) -> None:
        if self.runner is not None and self.runner.running:
            self.runner.stop()

    def tick(self) -> None:
        r = self.runner
        running = r is not None and r.running
        if running != self._shown_running:
            self._shown_running = running
            dpg.configure_item("cs_btn", label="■ 정지" if running else "▶ 시작")
            dpg.bind_item_theme("cs_btn", "th_danger" if running else "th_primary")
            if r is not None and not running:
                ui_queue.post(lambda s=r.state, d=r.min_distance: log_store.info(
                    "예제", f"Chaser {s} · 최소 거리 {d:.1f} m" if d != float("inf") else f"Chaser {s}"))
        if r is None:
            return
        with r.lock:
            dpg.set_value("cs_state", f"{r.chaser} → {r.target} · {r.state}")
            dpg.configure_item("cs_state", color=C_PASS if running else (C_FAIL if r.error else C_MUTED))
            dpg.set_value("cs_v_dist", f"{r.distance:.1f} m")
            dpg.set_value("cs_v_min", "-" if r.min_distance == float("inf") else f"{r.min_distance:.1f} m")
            dpg.set_value("cs_v_speed", f"{r.speed_kph:.1f} km/h")
            dpg.set_value("cs_v_tspeed", f"{r.target_kph:.1f} km/h")
            dpg.set_value("cs_v_goal", f"{r.goal_kph:.1f} km/h")
            dpg.set_value("cs_v_thr", f"{r.throttle:.2f}")
            dpg.set_value("cs_v_brk", f"{r.brake:.2f}")
            dpg.set_value("cs_v_steer", f"{r.steer:+.2f}")
            dpg.set_value("cs_error", r.error)
