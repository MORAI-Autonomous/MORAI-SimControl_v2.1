"""Recording, from anywhere: top bar [●] opens this window.

What to record is a list of kinds so more can be added later; for now one kind, 궤적 (trajectory):
the pose and speed of the chosen entities from GetEntityState, saved per entity to
recordings/<time>_<entity>.csv in the format the replay area plays back.
"""
from __future__ import annotations

import csv
import io
import os
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

import dearpygui.dearpygui as dpg

from simcontrol_app import log_store
from simcontrol_app.sim_checks import prepare_run
from utils import ui_queue

C_TEXT = (231, 232, 238)
C_MUTED = (160, 162, 175)
C_FAINT = (120, 122, 135)
C_PASS = (80, 200, 120)
C_FAIL = (235, 90, 90)
W, H = 480, 560
RECORD_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                          "recordings")
KINDS = [("trajectory", "궤적 (위치 · 자세 · 속도)")]
POSE_HEADER = ["Time [sec]", "location.x", "location.y", "location.z", "rotation.x", "rotation.y", "rotation.z",
               "speed_mps"]


class Recorder:
    def __init__(self, call: Callable[..., Dict[str, Any]], is_connected: Callable[[], bool],
                 on_saved: Optional[Callable[[List[Tuple[str, str]]], None]] = None) -> None:
        self._call = call
        self._is_connected = is_connected
        self._on_saved = on_saved   # (entity, path) pairs, e.g. to fill the replay tracks
        self.entities: List[Dict[str, Any]] = []
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._rows: Dict[str, List[list]] = {}
        self._started = 0.0
        self.last_saved: List[Tuple[str, str]] = []

    @property
    def recording(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    # ---- window ------------------------------------------------------------------------

    def build(self) -> None:
        with dpg.window(tag="rec_win", label="기록", show=False, width=W, height=H, no_collapse=True,
                        on_close=lambda: dpg.configure_item("rec_win", show=False)):
            dpg.add_text("무엇을", color=C_TEXT)
            for key, label in KINDS:
                dpg.add_checkbox(tag=f"rec_kind_{key}", label=label, default_value=True)
            dpg.add_spacer(height=6)
            with dpg.group(horizontal=True):
                dpg.add_text("대상", color=C_TEXT)
                dpg.add_button(label="새로 고침", callback=self.refresh)
            dpg.add_child_window(tag="rec_entities", height=180, border=True)
            with dpg.group(horizontal=True):
                dpg.add_text("주기", color=C_MUTED)
                dpg.add_input_int(tag="rec_hz", default_value=20, width=120, min_value=1, max_value=60,
                                  min_clamped=True, max_clamped=True)
                dpg.add_text("Hz", color=C_MUTED)
            dpg.add_text(f"저장: {RECORD_DIR}", color=C_FAINT, wrap=W - 30)
            dpg.add_spacer(height=6)
            dpg.add_button(tag="rec_btn", label="● 기록 시작", width=-1, height=40, callback=self.toggle)
            dpg.add_text("", tag="rec_state", color=C_MUTED, wrap=W - 30)
            dpg.add_group(tag="rec_saved")

    def open(self) -> None:
        vw = dpg.get_viewport_client_width()
        dpg.configure_item("rec_win", show=True, pos=(max(0, vw - W - 20), 70))
        if self._is_connected() and not self.entities:
            self.refresh()

    def refresh(self, *_: Any) -> None:
        if not self._is_connected():
            return

        def worker() -> None:
            try:
                ents = self._call("ListEntities").get("entities", [])
            except Exception as exc:
                ui_queue.post(lambda m=str(exc): log_store.error("기록", f"객체 목록 실패: {m}"))
                return
            ents = [e for e in ents if e.get("entity_id") and e.get("type") != "ENTITY_TYPE_SENSOR"]
            ui_queue.post(lambda: self._fill(ents))
        threading.Thread(target=worker, daemon=True).start()

    def _fill(self, ents: List[Dict[str, Any]]) -> None:
        checked = {e["entity_id"] for e in self.entities
                   if dpg.does_item_exist(f"rec_e_{e['entity_id']}") and dpg.get_value(f"rec_e_{e['entity_id']}")}
        self.entities = ents
        dpg.delete_item("rec_entities", children_only=True)
        if not ents:
            dpg.add_text("객체가 없습니다", parent="rec_entities", color=C_FAINT)
            return
        for e in ents:
            eid = e["entity_id"]
            kind = str(e.get("type", "")).replace("ENTITY_TYPE_", "").lower()
            with dpg.group(horizontal=True, parent="rec_entities"):
                dpg.add_checkbox(tag=f"rec_e_{eid}", label=eid, enabled=not self.recording,
                                 default_value=eid in checked or (not checked and e.get("type") == "ENTITY_TYPE_VEHICLE"))
                dpg.add_text(kind, color=C_FAINT)

    # ---- record -----------------------------------------------------------------------

    def toggle(self, *_: Any) -> None:
        if self.recording:
            self._stop.set()
            return
        if not self._is_connected():
            log_store.warn("기록", "시뮬레이터에 연결되어 있지 않습니다")
            return
        if not any(dpg.get_value(f"rec_kind_{k}") for k, _ in KINDS):
            log_store.warn("기록", "기록할 것을 고르세요")
            return
        ids = [e["entity_id"] for e in self.entities
               if dpg.does_item_exist(f"rec_e_{e['entity_id']}") and dpg.get_value(f"rec_e_{e['entity_id']}")]
        if not ids:
            log_store.warn("기록", "기록할 대상을 고르세요 (상단 [●] 창)")
            self.open()
            return
        prepare_run(self._call, "기록")
        period = 1.0 / int(dpg.get_value("rec_hz"))
        stamp = time.strftime("%Y%m%d_%H%M%S")
        self._rows = {eid: [] for eid in ids}
        self._stop = threading.Event()
        stop, rows = self._stop, self._rows

        def worker() -> None:
            t0 = time.monotonic()
            error = ""
            try:
                while not stop.is_set():
                    tick = time.perf_counter()
                    for eid in ids:
                        st = self._call("GetEntityState", entity_id=eid)
                        tf = st.get("transform", {})
                        loc, rot = tf.get("location", {}), tf.get("rotation", {})
                        rows[eid].append([f"{time.monotonic() - t0:.3f}", loc.get("x", 0.0), loc.get("y", 0.0),
                                          loc.get("z", 0.0), rot.get("x", 0.0), rot.get("y", 0.0),
                                          rot.get("z", 0.0), st.get("speed_mps", 0.0)])
                    stop.wait(max(0.0, period - (time.perf_counter() - tick)))
            except Exception as exc:
                error = str(exc)
            saved = []
            os.makedirs(RECORD_DIR, exist_ok=True)
            for eid in ids:
                if not rows[eid]:
                    continue
                path = os.path.join(RECORD_DIR, f"{stamp}_{eid}.csv")
                with io.open(path, "w", newline="", encoding="utf-8") as f:
                    w = csv.writer(f)
                    w.writerow(POSE_HEADER)
                    w.writerows(rows[eid])
                saved.append((eid, path))
            ui_queue.post(lambda: self._saved(saved, error))

        self._started = time.monotonic()
        self._thread = threading.Thread(target=worker, daemon=True, name="recorder")
        self._thread.start()
        for e in self.entities:
            if dpg.does_item_exist(f"rec_e_{e['entity_id']}"):
                dpg.configure_item(f"rec_e_{e['entity_id']}", enabled=False)
        log_store.info("기록", "기록 시작: " + ", ".join(ids))

    def _saved(self, saved: List[Tuple[str, str]], error: str) -> None:
        self.last_saved = saved
        for e in self.entities:
            if dpg.does_item_exist(f"rec_e_{e['entity_id']}"):
                dpg.configure_item(f"rec_e_{e['entity_id']}", enabled=True)
        for eid, path in saved:
            log_store.info("기록", f"저장 {eid}: {len(self._rows.get(eid, []))}행 · {path}")
        if error and "NOT_RUNNING" not in error:
            log_store.warn("기록", f"기록이 멈췄습니다: {error}")
        dpg.set_value("rec_state", f"저장 {len(saved)}개" + (f" · 멈춘 이유: {error}" if error else ""))
        dpg.delete_item("rec_saved", children_only=True)
        for eid, path in saved:
            dpg.add_text(os.path.basename(path), parent="rec_saved", color=C_MUTED)
        if saved and self._on_saved is not None:
            dpg.add_button(label="궤적 재생에 넣기", parent="rec_saved", width=-1,
                           callback=lambda: self._on_saved(list(saved)))

    def stop(self) -> None:
        self._stop.set()

    def elapsed(self) -> float:
        return time.monotonic() - self._started if self.recording else 0.0

    def tick(self) -> None:
        if not dpg.does_item_exist("rec_btn"):
            return
        rec = self.recording
        if rec != getattr(self, "_shown", None):
            self._shown = rec
            dpg.configure_item("rec_btn", label="■ 기록 정지" if rec else "● 기록 시작")
            dpg.bind_item_theme("rec_btn", "th_danger" if rec else 0)
        if rec:
            counts = ", ".join(f"{e} {len(r)}행" for e, r in self._rows.items())
            dpg.set_value("rec_state", f"기록 중 {self.elapsed():.0f} s · {counts}")
