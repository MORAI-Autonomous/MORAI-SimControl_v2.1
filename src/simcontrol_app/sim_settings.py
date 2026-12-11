"""Simulation setting window, like the simulator's own (top bar > Timestep): time mode and Flow.

GetTimeMode / SetTimeMode for the timestep (takes effect at the next start, refused while a scenario
runs) and GetFidelityConfig / SetFidelityConfig for Flow. Both settings are read, changed and sent
back whole, so fields this window does not show are kept.
"""
from __future__ import annotations

import threading
from typing import Any, Callable, Dict

import dearpygui.dearpygui as dpg

from simcontrol_app import log_store
from simcontrol_app.widgets import add_switch, get_switch, set_switch
from utils import ui_queue

C_TEXT = (231, 232, 238)
C_MUTED = (160, 162, 175)
C_FAINT = (120, 122, 135)
C_PASS = (80, 200, 120)
C_FAIL = (235, 90, 90)
W = 520


class SimSettingsWindow:
    def __init__(self, call: Callable[..., Dict[str, Any]], is_connected: Callable[[], bool]) -> None:
        self._call = call
        self._is_connected = is_connected
        self._time: Dict[str, Any] = {}
        self._fidelity: Dict[str, Any] = {}

    def build(self) -> None:
        with dpg.window(tag="ss_win", label="시뮬레이션 설정", modal=True, show=False, width=W, height=560,
                        no_resize=True, on_close=lambda: dpg.configure_item("ss_win", show=False)):
            dpg.add_text("Timestep", color=C_TEXT)
            dpg.add_radio_button(["Variable", "Fixed"], tag="ss_mode", horizontal=True,
                                 callback=lambda: self._show_mode())
            with dpg.group(horizontal=True):
                dpg.add_text("Target FPS", color=C_MUTED)
                dpg.add_input_int(tag="ss_fps", width=120, min_value=10, max_value=200,
                                  min_clamped=True, max_clamped=True)
                dpg.add_text("Physics Delta Time (ms)", color=C_MUTED)
                dpg.add_input_int(tag="ss_phys", width=120, min_value=5, max_value=100,
                                  min_clamped=True, max_clamped=True)
            with dpg.group(tag="ss_fixed_opts"):
                dpg.add_checkbox(tag="ss_client", label="Client stepping (StepSimulation 이 올 때만 한 스텝)",
                                 callback=lambda: self._show_mode())
                with dpg.group(horizontal=True, tag="ss_rtf_row"):
                    dpg.add_text("Target RTF", color=C_MUTED)
                    dpg.add_input_float(tag="ss_rtf", width=120, step=0.5, format="%.1f", min_value=0.0,
                                        max_value=8.0, min_clamped=True, max_clamped=True)
                    dpg.add_text("0 = 최대한 빠르게", color=C_FAINT)
            dpg.add_text("", tag="ss_mode_note", color=C_FAINT, wrap=W - 30)
            dpg.add_separator()
            with dpg.group(horizontal=True):
                dpg.add_text("Flow", color=C_TEXT)
                add_switch("ss_flow")
            dpg.add_text("Ego 근처 차량은 Actor, 나머지는 가벼운 흐름 객체로 달립니다.", color=C_FAINT, wrap=W - 30)
            with dpg.group(horizontal=True):
                dpg.add_text("Precision Radius (m)", color=C_MUTED)
                dpg.add_input_float(tag="ss_prec", width=120, step=10.0, format="%.1f")
            with dpg.collapsing_header(label="Advanced", default_open=False):
                with dpg.group(horizontal=True):
                    dpg.add_text("Release Radius (m)", color=C_MUTED)
                    dpg.add_input_float(tag="ss_release", width=120, step=10.0, format="%.1f")
                with dpg.group(horizontal=True):
                    dpg.add_text("Hold Time (s)", color=C_MUTED)
                    dpg.add_input_float(tag="ss_hold", width=120, step=0.5, format="%.1f")
                with dpg.group(horizontal=True):
                    dpg.add_text("Max Precision Vehicles", color=C_MUTED)
                    dpg.add_input_int(tag="ss_maxprec", width=120)
            dpg.add_separator()
            dpg.add_text("", tag="ss_status", color=C_MUTED, wrap=W - 30)
            with dpg.group(horizontal=True):
                dpg.add_button(tag="ss_ok", label="적용", width=120, callback=self._apply)
                dpg.bind_item_theme("ss_ok", "th_primary")
                dpg.add_button(label="닫기", width=120, callback=lambda: dpg.configure_item("ss_win", show=False))

    def _show_mode(self) -> None:
        fixed = dpg.get_value("ss_mode") == "Fixed"
        client = bool(dpg.get_value("ss_client"))
        dpg.configure_item("ss_fixed_opts", show=fixed)
        dpg.configure_item("ss_rtf_row", show=fixed and not client)
        dpg.configure_item("ss_phys", enabled=fixed)
        dpg.set_value("ss_mode_note",
                      "Variable: 시뮬레이션 시간이 실제 시간을 따라갑니다. Physics Delta Time 은 쓰지 않습니다." if not fixed else
                      ("Fixed + client stepping: 클라이언트가 StepSimulation 을 보낼 때마다 한 스텝 진행합니다."
                       if client else "Fixed: 매 프레임 1/FPS 초씩 진행해 같은 결과가 재현됩니다."))

    # ---- open / load ---------------------------------------------------------------------

    def open(self) -> None:
        if not self._is_connected():
            log_store.warn("설정", "시뮬레이터에 연결되어 있지 않습니다")
            return
        vw, vh = dpg.get_viewport_client_width(), dpg.get_viewport_client_height()
        dpg.configure_item("ss_win", show=True, pos=(max(0, (vw - W) // 2), max(0, (vh - 560) // 2)))
        self._status("불러오는 중…", C_MUTED)

        def worker() -> None:
            try:
                tm = self._call("GetTimeMode").get("config", {})
                try:
                    fid = self._call("GetFidelityConfig").get("config", {})
                except Exception:
                    fid = None
            except Exception as exc:
                ui_queue.post(lambda m=str(exc): self._status(f"불러오지 못했습니다: {m}", C_FAIL))
                return
            ui_queue.post(lambda: self._fill(tm, fid))
        threading.Thread(target=worker, daemon=True).start()

    def _fill(self, tm: Dict[str, Any], fid: Any) -> None:
        self._time, self._fidelity = dict(tm), dict(fid or {})
        dpg.set_value("ss_mode", "Fixed" if tm.get("mode") == "TIME_MODE_FIXED" else "Variable")
        dpg.set_value("ss_fps", int(tm.get("target_fps", 50) or 50))
        dpg.set_value("ss_phys", int(tm.get("physics_delta_time_ms", 10) or 10))
        dpg.set_value("ss_client", bool(tm.get("client_stepping", False)))
        dpg.set_value("ss_rtf", float(tm.get("target_rtf", 1.0) or 0.0))
        has_flow = fid is not None
        for tag in ("ss_prec", "ss_release", "ss_hold", "ss_maxprec"):
            dpg.configure_item(tag, enabled=has_flow)
        if has_flow:
            set_switch("ss_flow", bool(fid.get("enabled", False)))
            dpg.set_value("ss_prec", float(fid.get("precision_radius", 0.0)))
            dpg.set_value("ss_release", float(fid.get("release_radius", 0.0)))
            dpg.set_value("ss_hold", float(fid.get("hold_time", 0.0)))
            dpg.set_value("ss_maxprec", int(fid.get("max_precision_vehicles", 0)))
        self._show_mode()
        self._status("Timestep 은 다음 재생부터 적용됩니다 (재생 중에는 바꿀 수 없음)." +
                     ("" if has_flow else " · 이 시뮬레이터는 Flow 설정 API 가 없습니다."), C_MUTED)

    # ---- apply ---------------------------------------------------------------------------

    def _apply(self) -> None:
        fixed = dpg.get_value("ss_mode") == "Fixed"
        # applied_* are read-only results of the simulator; send back only the setting
        tm = {k: v for k, v in self._time.items() if not k.startswith("applied_")}
        tm.update({"mode": "TIME_MODE_FIXED" if fixed else "TIME_MODE_VARIABLE",
                   "target_fps": int(dpg.get_value("ss_fps")),
                   "physics_delta_time_ms": int(dpg.get_value("ss_phys")),
                   "client_stepping": fixed and bool(dpg.get_value("ss_client")),
                   "target_rtf": float(dpg.get_value("ss_rtf"))})
        fid = None
        if self._fidelity or dpg.is_item_enabled("ss_prec"):
            fid = dict(self._fidelity)
            fid.update({"enabled": get_switch("ss_flow"), "precision_radius": float(dpg.get_value("ss_prec")),
                        "release_radius": float(dpg.get_value("ss_release")),
                        "hold_time": float(dpg.get_value("ss_hold")),
                        "max_precision_vehicles": int(dpg.get_value("ss_maxprec"))})
        self._status("적용 중…", C_MUTED)

        def worker() -> None:
            errors = []
            try:
                got = self._call("SetTimeMode", config=tm).get("config", tm)
            except Exception as exc:
                got = None
                text = str(exc)
                if "BUSY" in text:
                    text += " · 시나리오를 정지한 뒤 바꾸세요"
                errors.append(f"Timestep: {text}")
            if fid is not None and fid != self._fidelity:
                try:
                    self._call("SetFidelityConfig", config=fid)
                except Exception as exc:
                    errors.append(f"Flow: {exc}")
            ui_queue.post(lambda: self._applied(got, errors))
        threading.Thread(target=worker, daemon=True).start()

    def _applied(self, got: Any, errors: list) -> None:
        if got is not None:
            self._time = dict(got)
            mode = "Fixed" if got.get("mode") == "TIME_MODE_FIXED" else "Variable"
            extra = " · client stepping" if got.get("client_stepping") else ""
            log_store.info("설정", f"Timestep {mode} {got.get('target_fps')} fps{extra} (다음 재생부터)")
        if errors:
            for e in errors:
                log_store.error("설정", e)
            self._status("\n".join(errors), C_FAIL)
        else:
            self._status("적용했습니다. Timestep 은 다음 재생부터 적용됩니다.", C_PASS)

    def _status(self, text: str, color: tuple) -> None:
        dpg.set_value("ss_status", text)
        dpg.configure_item("ss_status", color=color)
