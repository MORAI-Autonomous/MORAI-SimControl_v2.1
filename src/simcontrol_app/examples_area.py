"""Examples area: samples where SimControl drives vehicles by itself. First tab: Path Follow."""
from __future__ import annotations

import os
import threading
from typing import Any, Callable, Dict, List, Optional

import dearpygui.dearpygui as dpg

from simcontrol_app import log_store
from simcontrol_app.chaser_tab import ChaserTab
from simcontrol_app.sim_checks import prepare_run
from simcontrol_app.path_follow import PathFollower, load_csv
from utils import ui_queue

C_TEXT = (231, 232, 238)
C_MUTED = (160, 162, 175)
C_FAINT = (120, 122, 135)
C_WARN = (240, 170, 60)
C_PASS = (80, 200, 120)
C_FAIL = (235, 90, 90)
LEFT_W = 360
PATH_SOURCES = ["지금 차로 따라가기", "CSV 파일"]


class ExamplesArea:
    def __init__(self, call: Callable[..., Dict[str, Any]], is_connected: Callable[[], bool]) -> None:
        self._call = call
        self._is_connected = is_connected
        self.vehicles: List[Dict[str, Any]] = []
        self.followers: Dict[str, PathFollower] = {}
        self.chaser = ChaserTab(call, is_connected)
        self.tab = "pf"

    # ---- build ----------------------------------------------------------------

    def build(self, parent: int | str) -> None:
        with dpg.group(parent=parent):
            with dpg.group(horizontal=True):
                dpg.add_button(tag="ex_tab_pf", label="Path Follow", callback=lambda: self._set_tab("pf"))
                dpg.add_button(tag="ex_tab_cs", label="Chaser", callback=lambda: self._set_tab("cs"))
            self._ex_parent = dpg.last_container()
            with dpg.group(horizontal=True, tag="pf_body"):
                with dpg.child_window(tag="pf_left", width=LEFT_W, border=True):
                    with dpg.group(horizontal=True):
                        dpg.add_text("차량", color=C_TEXT)
                        dpg.add_button(label="새로 고침", callback=self.refresh)
                    dpg.add_text("Control Source 가 EXTERNAL_AD 인 차량만 움직일 수 있습니다.",
                                 color=C_FAINT, wrap=LEFT_W - 20)
                    dpg.add_group(tag="pf_vehicles")
                    dpg.add_spacer(height=8)
                    dpg.add_text("경로", color=C_TEXT)
                    dpg.add_radio_button(PATH_SOURCES, tag="pf_source", default_value=PATH_SOURCES[0],
                                         callback=lambda: self._show_source())
                    dpg.add_text("차량이 있는 차로에서 시작해 다음 차로를 이어 갑니다. 갈림길에서는 가장 곧은 "
                                 "쪽으로 갑니다.", tag="pf_map_note", color=C_FAINT, wrap=LEFT_W - 20)
                    with dpg.group(tag="pf_csv_opts", show=False):
                        with dpg.group(horizontal=True):
                            dpg.add_input_text(tag="pf_csv", hint="경로 CSV (x, y 열)", width=-70)
                            dpg.add_button(label="찾기", width=-1, callback=self._browse_csv)
                        dpg.add_checkbox(tag="pf_closed", label="닫힌 경로 (끝과 처음을 잇기)")
                    dpg.add_spacer(height=8)
                    with dpg.group(horizontal=True):
                        dpg.add_text("최고 속도", color=C_MUTED)
                        dpg.add_input_float(tag="pf_speed", default_value=60.0, width=140, step=10.0,
                                            format="%.0f km/h", min_value=5.0, max_value=200.0,
                                            min_clamped=True, max_clamped=True, callback=self._on_speed)
                    dpg.add_spacer(height=8)
                    # One button: start when idle, stop while any vehicle drives
                    dpg.add_button(tag="pf_btn_start", label="▶ 시작", width=-1, height=40,
                                   callback=self._toggle)
                    dpg.bind_item_theme("pf_btn_start", "th_primary")
                    dpg.add_text("", tag="pf_run_note", color=C_PASS)
                with dpg.child_window(tag="pf_right", border=True):
                    dpg.add_text("주행 상태", color=C_TEXT)
                    dpg.add_text("시나리오를 재생한 뒤 시작하세요. 정지하면 브레이크를 밟고 멈춥니다.",
                                 color=C_FAINT)
                    dpg.add_group(tag="pf_status")
            self.chaser.build(self._ex_parent)
        self._set_tab("pf")

    def _set_tab(self, key: str) -> None:
        self.tab = key
        dpg.configure_item("pf_body", show=(key == "pf"))
        self.chaser.show(key == "cs")
        for k in ("pf", "cs"):
            dpg.bind_item_theme(f"ex_tab_{k}", "th_selected" if k == key else 0)

    def set_size(self, width: int, height: int) -> None:
        self.chaser.set_size(width, height)
        dpg.configure_item("pf_left", height=height - 40)
        dpg.configure_item("pf_right", width=width - LEFT_W - 16, height=height - 40)

    def show(self, visible: bool) -> None:
        if visible and self._is_connected() and not self.vehicles:
            self.refresh()

    # ---- vehicles -------------------------------------------------------------------

    def refresh(self, *_: Any) -> None:
        if not self._is_connected():
            return

        def worker() -> None:
            try:
                ents = self._call("ListEntities").get("entities", [])
                cars = [e for e in ents if e.get("type") == "ENTITY_TYPE_VEHICLE"]
                for e in cars:
                    try:
                        cfg = self._call("GetEntitySettings", entity_id=e["entity_id"])
                        e["control_source"] = str(cfg.get("vehicle_config", {}).get("control_source", "")) \
                            .replace("VEHICLE_CONTROL_SOURCE_", "")
                    except Exception:
                        e["control_source"] = ""
            except Exception as exc:
                ui_queue.post(lambda m=str(exc): log_store.error("예제", f"차량 목록 실패: {m}"))
                return
            ui_queue.post(lambda: self._fill_vehicles(cars))
        threading.Thread(target=worker, daemon=True).start()

    def _fill_vehicles(self, cars: List[Dict[str, Any]]) -> None:
        checked = {e["entity_id"] for e in self.vehicles if dpg.does_item_exist(f"pf_v_{e['entity_id']}")
                   and dpg.get_value(f"pf_v_{e['entity_id']}")}
        self.vehicles = cars
        dpg.delete_item("pf_vehicles", children_only=True)
        if not cars:
            dpg.add_text("차량이 없습니다", parent="pf_vehicles", color=C_FAINT)
            return
        for e in cars:
            eid, cs = e["entity_id"], e.get("control_source", "")
            with dpg.group(horizontal=True, parent="pf_vehicles"):
                dpg.add_checkbox(tag=f"pf_v_{eid}", label=eid,
                                 default_value=eid in checked or (not checked and cs == "EXTERNAL_AD"))
                dpg.add_text(cs or "-", color=C_PASS if cs == "EXTERNAL_AD" else C_FAINT)

    # ---- path source ----------------------------------------------------------------

    def _show_source(self) -> None:
        csv = dpg.get_value("pf_source") == PATH_SOURCES[1]
        dpg.configure_item("pf_csv_opts", show=csv)
        dpg.configure_item("pf_map_note", show=not csv)

    def _browse_csv(self) -> None:
        current = (dpg.get_value("pf_csv") or "").strip().strip('"')
        start = os.path.dirname(current) if current else ""

        def worker() -> None:
            try:
                import tkinter
                from tkinter import filedialog
                root = tkinter.Tk()
                root.withdraw()
                root.attributes("-topmost", True)
                path = filedialog.askopenfilename(parent=root, title="경로 CSV 열기", initialdir=start or None,
                                                  filetypes=[("CSV", "*.csv"), ("모든 파일", "*.*")])
                root.destroy()
            except Exception as exc:
                ui_queue.post(lambda e=exc: log_store.error("예제", f"파일 대화상자를 열지 못했습니다: {e}"))
                return
            if path:
                ui_queue.post(lambda p=os.path.normpath(path): dpg.set_value("pf_csv", p))
        threading.Thread(target=worker, daemon=True).start()

    # ---- run ------------------------------------------------------------------------

    def _selected(self) -> List[str]:
        return [e["entity_id"] for e in self.vehicles
                if dpg.does_item_exist(f"pf_v_{e['entity_id']}") and dpg.get_value(f"pf_v_{e['entity_id']}")]

    def _start(self) -> None:
        if not self._is_connected():
            log_store.warn("예제", "시뮬레이터에 연결되어 있지 않습니다")
            return
        prepare_run(self._call, "Path Follow")
        ids = [i for i in self._selected() if not (i in self.followers and self.followers[i].running)]
        if not ids:
            log_store.warn("예제", "시작할 차량을 고르세요 (이미 달리는 차량은 그대로 둡니다)")
            return
        csv_points: Optional[list] = None
        if dpg.get_value("pf_source") == PATH_SOURCES[1]:
            try:
                csv_points = load_csv((dpg.get_value("pf_csv") or "").strip().strip('"'))
            except Exception as exc:
                log_store.error("예제", f"경로 CSV 를 읽지 못했습니다: {exc}")
                return
        speed = float(dpg.get_value("pf_speed"))
        for eid in ids:
            f = PathFollower(self._call, eid, speed, csv_points, bool(dpg.get_value("pf_closed")))
            self.followers[eid] = f
            f.start()
            log_store.info("예제", f"Path Follow 시작 {eid} · 최고 {speed:.0f} km/h")

    def _toggle(self) -> None:
        if any(f.running for f in self.followers.values()):
            self.stop_all()
        else:
            self._start()

    def _update_run_ui(self) -> None:
        running = [f.entity_id for f in self.followers.values() if f.running]
        if running == getattr(self, "_running_shown", None):
            return
        self._running_shown = running
        if running:
            dpg.configure_item("pf_btn_start", label=f"■ 정지  ({len(running)}대 주행 중)")
            dpg.bind_item_theme("pf_btn_start", "th_danger")
            dpg.set_value("pf_run_note", "주행 중: " + ", ".join(running) + " · 최고 속도는 달리는 중에도 바뀝니다")
        else:
            dpg.configure_item("pf_btn_start", label="▶ 시작")
            dpg.bind_item_theme("pf_btn_start", "th_primary")
            dpg.set_value("pf_run_note", "")
        # Vehicles and the path are fixed while driving
        for e in self.vehicles:
            tag = f"pf_v_{e['entity_id']}"
            if dpg.does_item_exist(tag):
                dpg.configure_item(tag, enabled=not running)
        for tag in ("pf_source", "pf_csv", "pf_closed"):
            dpg.configure_item(tag, enabled=not running)

    def _on_speed(self) -> None:
        speed = float(dpg.get_value("pf_speed"))
        for f in self.followers.values():
            if f.running:
                f.set_max_kph(speed)

    def stop_all(self, *_: Any) -> None:
        for f in self.followers.values():
            if f.running:
                f.stop()
                log_store.info("예제", f"Path Follow 정지 {f.entity_id}")

    def shutdown(self) -> None:
        self.stop_all()
        self.chaser.stop()

    def on_status(self, status: Dict[str, Any]) -> None:
        # Nothing to drive once the run ends (a function armed before the run waits for it instead)
        running = status.get("state") in ("SCENARIO_STATE_PLAYING", "SCENARIO_STATE_PAUSED")
        was, self._was_running = getattr(self, "_was_running", running), running
        if was and not running:
            if any(f.running for f in self.followers.values()):
                self.stop_all()
            self.chaser.stop()

    # ---- status ---------------------------------------------------------------------

    def tick(self, shown: bool) -> None:
        if not shown or not dpg.does_item_exist("pf_status"):
            return
        if self.tab == "cs":
            self.chaser.tick()
            return
        self._update_run_ui()
        sig = tuple(sorted(self.followers))
        if getattr(self, "_drawn", None) != sig:
            self._drawn = sig
            dpg.delete_item("pf_status", children_only=True)
            if not self.followers:
                dpg.add_text("아직 없습니다", parent="pf_status", color=C_FAINT)
                return
            with dpg.table(parent="pf_status", header_row=True, row_background=True,
                           policy=dpg.mvTable_SizingStretchProp):
                for label, w in (("차량", 1.0), ("상태", 1.0), ("속도", 0.6), ("Throttle", 0.6),
                                 ("Brake", 0.6), ("Steer", 0.6), ("앞차 간격", 1.0), ("진행", 1.0)):
                    dpg.add_table_column(label=label, init_width_or_weight=w)
                for eid in sig:
                    with dpg.table_row():
                        dpg.add_text(eid)
                        for col in ("state", "speed", "thr", "brk", "steer", "lead", "prog"):
                            dpg.add_text("", tag=f"pf_s_{eid}_{col}")
            dpg.add_text("", tag="pf_errors", parent="pf_status", color=C_FAIL, wrap=900)
        if not self.followers:
            return
        errors = []
        for eid, f in self.followers.items():
            with f.lock:
                state, color = f.state, (C_PASS if f.running else (C_FAIL if f.error else C_MUTED))
                dpg.set_value(f"pf_s_{eid}_state", state)
                dpg.configure_item(f"pf_s_{eid}_state", color=color)
                dpg.set_value(f"pf_s_{eid}_speed", f"{f.speed_kph:.1f} km/h")
                dpg.set_value(f"pf_s_{eid}_thr", f"{f.throttle:.2f}")
                dpg.set_value(f"pf_s_{eid}_brk", f"{f.brake:.2f}")
                dpg.set_value(f"pf_s_{eid}_steer", f"{f.steer:+.2f}")
                dpg.set_value(f"pf_s_{eid}_lead", f"{f.lead_id} {f.lead_gap_m:.1f} m" if f.lead_id else "-")
                dpg.set_value(f"pf_s_{eid}_prog", f"{f.progress_m:.0f} / {f.path_m:.0f} m")
                if f.error:
                    errors.append(f"{eid}: {f.error}")
        dpg.set_value("pf_errors", "\n".join(errors))
