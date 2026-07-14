# panels/commands.py
from __future__ import annotations
from typing import Callable, Optional
import json
import os
import threading
import time

import dearpygui.dearpygui as dpg
import utils.ui_queue as ui_queue
import transport.protocol_defs as proto
import transport.tcp_transport as tcp
import panels.log as log
from utils.project_paths import ROOT_DIR

_STATE_FILE = os.path.join(
    str(ROOT_DIR),
    "config", "commands_state.json"
)

_tcp_sock                           = None
_dispatch:         Optional[Callable] = None
_toggle_auto:      Optional[Callable] = None
_timer_cancel:     threading.Event    = threading.Event()
_timer_thread:     Optional[threading.Thread] = None
_elapsed_cancel:   threading.Event    = threading.Event()
_elapsed_thread:   Optional[threading.Thread] = None
_elapsed_lock:     threading.Lock     = threading.Lock()
_elapsed_accum_sec: float             = 0.0
_elapsed_running_since: Optional[float] = None
_load_suite_lock:  threading.Lock      = threading.Lock()
_load_suite_pending_rid: Optional[int] = None
_load_suite_started_at: float          = 0.0
_load_suite_watchdog: Optional[threading.Thread] = None
_scenario_control_lock: threading.Lock = threading.Lock()
_scenario_play_pending: dict[int, bool] = {}
_scenario_control_pending: dict[int, dict] = {}
_LOAD_SUITE_SOFT_TIMEOUT_SEC           = 10.0
_SIMULATOR_STATE_LABELS = {
    0: "UNSPECIFIED",
    1: "PRE_LOGIN",
    2: "HOME",
    3: "LOADING",
    4: "READY",
}
_SIMULATOR_MODE_ITEMS = [
    "SCENARIO (1)",
    "REPLAY (2)",
    "TRAFFIC (3)",
    "MONITORING (4)",
    "COMPETITION (5)",
]
_SIMULATOR_MODE_VALUES = {
    "SCENARIO (1)": proto.SIMULATOR_MODE_SCENARIO,
    "REPLAY (2)": proto.SIMULATOR_MODE_REPLAY,
    "TRAFFIC (3)": proto.SIMULATOR_MODE_TRAFFIC,
    "MONITORING (4)": proto.SIMULATOR_MODE_MONITORING,
    "COMPETITION (5)": proto.SIMULATOR_MODE_COMPETITION,
}
_SIMULATOR_MAP_ITEMS = list(proto.SIMULATOR_MAP_NAMES)
_SCENARIO_COMMAND_NAMES = {
    1: "Play",
    2: "Pause",
    3: "Stop",
    4: "Prev",
    5: "Next",
}
_RTF_ITEMS = ["Real-Time", "Unlimited"]
_RTF_VALUES = {
    "Real-Time": 1,
    "Unlimited": 2,
}
_SAVE_MODE_ITEMS = (
    "Skip (0)",
    "Default (1)",
    "Force (2)",
)
_SAVE_MODE_VALUES = {
    "Skip (0)": proto.SAVE_MODE_SKIP,
    "Default (1)": proto.SAVE_MODE_DEFAULT,
    "Force (2)": proto.SAVE_MODE_FORCE,
}


def _time_mode_label(mode: int) -> str:
    if mode == proto.TIME_MODE_VARIABLE:
        return "Variable"
    if mode == proto.TIME_MODE_FIXED:
        return "Fixed"
    return f"UNKNOWN({mode})"

def init(
    tcp_sock,
    dispatch_fn: Callable,
    toggle_auto_fn: Callable,
) -> None:
    global _tcp_sock, _dispatch, _toggle_auto
    _tcp_sock    = tcp_sock
    _dispatch    = dispatch_fn
    _toggle_auto = toggle_auto_fn


def build(parent: int | str) -> None:
    with dpg.child_window(parent=parent, width=-1, height=-1, border=False):

        # ── Suite ──────────────────────────────────────────
        _section("SIMULATOR")
        with dpg.group(horizontal=True):
            dpg.add_text("GetSimulatorStatus :", color=(180, 180, 180, 255))
            dpg.add_button(label="Get",
                callback=lambda: _dispatch(
                    proto.MSG_TYPE_GET_SIMULATOR_STATUS,
                    lambda rid: tcp.send_get_simulator_status(_tcp_sock, rid)))
            dpg.add_text("-", tag="simulator_status_text", color=(140, 140, 140, 255))
        with dpg.group(horizontal=True):
            dpg.add_text("GetSimulatorMode   :", color=(180, 180, 180, 255))
            dpg.add_button(label="Get", callback=_on_get_simulator_mode)
            dpg.add_text("-", tag="simulator_mode_text", color=(140, 140, 140, 255))
        with dpg.group(horizontal=True):
            dpg.add_text("SetSimulatorMode   :", color=(180, 180, 180, 255))
            dpg.add_combo(tag="simulator_mode_combo", items=_SIMULATOR_MODE_ITEMS,
                          default_value="SCENARIO (1)", width=145)
            dpg.add_button(label="Set", callback=_on_set_simulator_mode)
        with dpg.group(horizontal=True):
            dpg.add_text("LoadMap            :", color=(180, 180, 180, 255))
            dpg.add_combo(tag="simulator_map_combo", items=_SIMULATOR_MAP_ITEMS,
                          default_value=_SIMULATOR_MAP_ITEMS[0], width=210)
            dpg.add_button(label="Load", callback=_on_load_map)
        with dpg.group(horizontal=True):
            dpg.add_text("API       :", color=(180, 180, 180, 255))
            dpg.add_button(label="Get", callback=_on_get_api_info)
            dpg.add_text("-", tag="api_info_text", color=(140, 140, 140, 255))

        _section("SUITE")

        # Status : [Get]
        with dpg.group(horizontal=True):
            dpg.add_text("Status    :", color=(180, 180, 180, 255))
            dpg.add_button(label="Get",
                callback=lambda: _dispatch(
                    proto.MSG_TYPE_ACTIVE_SUITE_STATUS,
                    lambda rid: tcp.send_active_suite_status(_tcp_sock, rid)))
            dpg.add_text("-", tag="suite_status_text", color=(140, 140, 140, 255))

        # Browse : [파일 선택]
        # Path   : [경로 표시]
        # Load   : [Load]
        with dpg.group(horizontal=True):
            dpg.add_text("Browse    :", color=(180, 180, 180, 255))
            _folder_btn(callback=_browse_suite)
        with dpg.group(horizontal=True):
            dpg.add_text("Path      :", color=(180, 180, 180, 255))
            dpg.add_input_text(tag="suite_path", width=-1, hint="suite file path")
        with dpg.group(horizontal=True):
            dpg.add_text("Load      :", color=(180, 180, 180, 255))
            dpg.add_button(label="Load", callback=_load_suite)
            dpg.add_text("-", tag="suite_load_status", color=(140, 140, 140, 255))

        # ── Simulation Time ────────────────────────────────
        _section("SIMULATION TIME")

        # Sim Status : [Get]
        with dpg.group(horizontal=True):
            dpg.add_text("Sim Status :", color=(180, 180, 180, 255))
            dpg.add_button(label="Get",
                callback=lambda: _dispatch(
                    proto.MSG_TYPE_GET_SIMULATION_TIME_STATUS,
                    lambda rid: tcp.send_get_status(_tcp_sock, rid)))
            dpg.add_text("-", tag="sim_time_status_text", color=(140, 140, 140, 255))

        # Mode : [combo] [Hz / speed input] [Set]
        _MODE_ITEMS = ["Variable", "Fixed"]
        with dpg.group(horizontal=True):
            dpg.add_text("Mode       :", color=(180, 180, 180, 255))
            dpg.add_combo(tag="sim_mode_combo", items=_MODE_ITEMS,
                          default_value="Fixed", width=105,
                          callback=_on_sim_mode_combo)
            dpg.add_button(label="Set", callback=_on_set_sim_mode)

        with dpg.group(horizontal=True):
            dpg.add_text("Target FPS :", color=(180, 180, 180, 255))
            dpg.add_input_int(tag="sim_target_fps", default_value=60,
                              min_value=10, max_value=200,
                              step=0, width=80)
            dpg.add_spacer(width=12)
            dpg.add_text("Physics DT :", color=(180, 180, 180, 255))
            dpg.add_input_int(tag="sim_physics_dt", default_value=10,
                              min_value=5, max_value=100,
                              step=0, width=80)
            dpg.add_text("ms", color=(160, 160, 160, 255))

        with dpg.group(tag="sim_variable_group", show=False):
            dpg.add_text(
                "Variable: simulator-managed timing; RTF and external control are disabled.",
                color=(160, 160, 160, 255),
            )

        with dpg.group(tag="sim_fixed_group", show=True):
            with dpg.group(horizontal=True):
                dpg.add_text("RTF        :", color=(180, 180, 180, 255))
                dpg.add_combo(tag="sim_rtf", items=_RTF_ITEMS,
                              default_value="Real-Time", width=105)
                dpg.add_spacer(width=12)
                dpg.add_checkbox(
                    tag="sim_user_control",
                    label="Wait for External Control",
                    default_value=False,
                )
                with dpg.tooltip("sim_user_control"):
                    dpg.add_text(
                        "Fixed mode only.\n"
                        "Waits for external vehicle-control input over TCP or UDP.\n"
                        "The simulator may remain paused until the first input arrives."
                    )
            dpg.add_text(
                "External Control can start paused until TCP or UDP control input arrives.",
                color=(160, 160, 160, 255),
            )

        # ── Scenario ───────────────────────────────────────
        _section("SCENARIO")

        # Name : [scenario name input]
        with dpg.group(horizontal=True):
            dpg.add_text("Name      :", color=(180, 180, 180, 255))
            dpg.add_input_text(tag="sc_name", default_value="",
                               width=-1, hint="scenario name")

        # Auto Stop : [checkbox] [min] m [sec] s
        with dpg.group(horizontal=True):
            dpg.add_text("Auto Stop :", color=(180, 180, 180, 255))
            dpg.add_checkbox(tag="sc_timer_enabled", default_value=True)
            dpg.add_input_int(tag="sc_timer_min", default_value=1,
                              min_value=0, max_value=99, step=0, width=45)
            dpg.add_text("m", color=(160, 160, 160, 255))
            dpg.add_input_int(tag="sc_timer_sec", default_value=0,
                              min_value=0, max_value=59, step=0, width=45)
            dpg.add_text("s", color=(160, 160, 160, 255))

        # Elapsed
        with dpg.group(horizontal=True):
            dpg.add_text("Elapsed   :", color=(180, 180, 180, 255))
            dpg.add_text("0:00", tag="sc_elapsed_text", color=(160, 200, 160, 255))

        # Control : [Prev] [Stop] [Play] [Pause] [Next]
        _SC_OTHERS = {"◀◀": 4, "II": 2, "▶▶": 5}
        with dpg.group(horizontal=True):
            dpg.add_text("Control   :", color=(180, 180, 180, 255))
            dpg.add_button(label="◀◀", user_data=4,
                callback=lambda s, a, u: _dispatch(
                    proto.MSG_TYPE_SCENARIO_CONTROL,
                    lambda rid, cc=u: tcp.send_scenario_control(
                        _tcp_sock, rid, command=cc,
                        scenario_name=dpg.get_value("sc_name"))))
            dpg.add_button(label="■", callback=_on_sc_stop)
            dpg.add_button(label="▶", callback=_on_sc_play)
            dpg.add_button(label="II", user_data=2,
                callback=lambda s, a, u: _dispatch(
                    proto.MSG_TYPE_SCENARIO_CONTROL,
                    lambda rid, cc=u: tcp.send_scenario_control(
                        _tcp_sock, rid, command=cc,
                        scenario_name=dpg.get_value("sc_name"))))
            dpg.add_button(label="▶▶", user_data=5,
                callback=lambda s, a, u: _dispatch(
                    proto.MSG_TYPE_SCENARIO_CONTROL,
                    lambda rid, cc=u: tcp.send_scenario_control(
                        _tcp_sock, rid, command=cc,
                        scenario_name=dpg.get_value("sc_name"))))

        # Status : [Get]
        with dpg.group(horizontal=True):
            dpg.add_text("Status    :", color=(180, 180, 180, 255))
            dpg.add_button(label="Get",
                callback=lambda: _dispatch(
                    proto.MSG_TYPE_SCENARIO_STATUS,
                    lambda rid: tcp.send_scenario_status(_tcp_sock, rid)))
            dpg.add_text("-", tag="sc_status_text", color=(140, 140, 140, 255))

        # ── Object Control ─────────────────────────────────
        # ── Manual Control (collapsing) ────────────────────
        # ── Transform Control (collapsing) ─────────────────
        # ── Fixed Step ─────────────────────────────────────
        _section("FIXED STEP")

        with dpg.group(horizontal=True):
            dpg.add_text("Save Mode :", color=(180, 180, 180, 255))
            dpg.add_combo(
                tag="fs_save_mode",
                items=_SAVE_MODE_ITEMS,
                default_value="Default (1)",
                width=120,
            )
            with dpg.tooltip("fs_save_mode"):
                dpg.add_text(
                    "Skip: do not save this step.\n"
                    "Default: respect each interface save option.\n"
                    "Force: save all interfaces."
                )

        # Step : count [input] [FixedStep]
        with dpg.group(horizontal=True):
            dpg.add_text("Step      :", color=(180, 180, 180, 255))
            dpg.add_text("count", color=(160, 160, 160, 255))
            dpg.add_input_int(tag="fs_step_count", default_value=1,
                              min_value=1, max_value=9999, width=60, step=0)
            dpg.add_button(label="▶ FixedStep",
                           callback=_on_fixed_step_once)

        # Auto : [max_calls] [▶▶ AutoCaller]
        with dpg.group(horizontal=True):
            dpg.add_text("Auto      :", color=(180, 180, 180, 255))
            dpg.add_input_int(tag="auto_max_calls",
                              default_value=proto.MAX_CALL_NUM,
                              min_value=1, max_value=999999,
                              step=0, width=80)
            dpg.add_button(label="▶▶ AutoCaller", tag="btn_auto",
                           callback=_on_auto_toggle)

        # Progress bar
        with dpg.group(horizontal=True):
            dpg.add_text("          ", color=(180, 180, 180, 255))
            dpg.add_text("0", tag="auto_progress_text")
            dpg.add_text("/", color=(160, 160, 160, 255))
            dpg.add_text(str(proto.MAX_CALL_NUM), tag="auto_total_text",
                         color=(160, 160, 160, 255))
        dpg.add_progress_bar(tag="auto_progress_bar",
                             default_value=0.0, width=-1, overlay="")

        _load_state()


def update_auto_progress(current: int, total: int) -> None:
    def _apply(c=current, t=total):
        if not dpg.does_item_exist("auto_progress_bar"):
            return
        ratio = c / t if t > 0 else 0.0
        dpg.set_value("auto_progress_bar", ratio)
        dpg.configure_item("auto_progress_bar", overlay=f"{c}/{t}")
        dpg.set_value("auto_progress_text", str(c))
        dpg.set_value("auto_total_text", str(t))
    ui_queue.post(_apply)


def reset_auto_ui() -> None:
    def _apply():
        if not dpg.does_item_exist("btn_auto"):
            return
        dpg.configure_item("btn_auto", label="▶▶ AutoCaller")
        dpg.set_value("auto_progress_bar", 0.0)
        dpg.configure_item("auto_progress_bar", overlay="")
        dpg.set_value("auto_progress_text", "0")
    ui_queue.post(_apply)


def _on_fixed_step_once() -> None:
    step_count = dpg.get_value("fs_step_count")
    save_mode = _SAVE_MODE_VALUES.get(
        dpg.get_value("fs_save_mode"),
        proto.SAVE_MODE_SKIP,
    )

    _dispatch(
        proto.MSG_TYPE_FIXED_STEP,
        lambda rid, count=step_count, mode=save_mode: tcp.send_fixed_step(
            _tcp_sock,
            rid,
            step_count=count,
            save_mode=mode,
        ),
    )


def _on_auto_toggle() -> None:
    if _toggle_auto is None:
        return
    max_calls = dpg.get_value("auto_max_calls")
    save_mode = _SAVE_MODE_VALUES.get(
        dpg.get_value("fs_save_mode"),
        proto.SAVE_MODE_SKIP,
    )
    dpg.set_value("auto_total_text", str(max_calls))
    running = _toggle_auto(max_calls, save_mode)
    label = "■ Stop" if running else "▶▶ AutoCaller"
    dpg.configure_item("btn_auto", label=label)


def _on_sc_play() -> None:
    _save_state()
    with _elapsed_lock:
        resume = (_elapsed_accum_sec > 0.0 and _elapsed_running_since is None)
    scenario_name = dpg.get_value("sc_name")
    _dispatch(
        proto.MSG_TYPE_SCENARIO_CONTROL,
        lambda rid: tcp.send_scenario_control(
            _tcp_sock, rid, command=1, scenario_name=scenario_name),
        on_registered=lambda rid, should_resume=resume:
            _register_scenario_control(rid, 1, scenario_name, should_resume),
    )


def _register_scenario_control(
    request_id: int,
    command: int,
    scenario_name: str,
    resume: bool = False,
) -> None:
    command_name = _SCENARIO_COMMAND_NAMES.get(command, f"Command({command})")
    with _scenario_control_lock:
        if command == 1:
            _scenario_play_pending[request_id] = resume
        _scenario_control_pending[request_id] = {
            "command": command,
            "name": scenario_name,
            "started_at": time.monotonic(),
        }
    log.append(
        f"[Scenario] {command_name} requested rid={request_id} "
        f"name={scenario_name!r} resume={resume}",
        "INFO",
    )


def on_scenario_control_response(
    request_id: int,
    result_code: int,
    detail_code: int,
) -> None:
    with _scenario_control_lock:
        resume = _scenario_play_pending.pop(request_id, None)
        pending = _scenario_control_pending.pop(request_id, None)
    if pending is not None:
        elapsed = max(0.0, time.monotonic() - pending["started_at"])
        command = pending["command"]
        command_name = _SCENARIO_COMMAND_NAMES.get(command, f"Command({command})")
        level = "INFO" if result_code == 0 else "WARN"
        log.append(
            f"[Scenario] {command_name} response rid={request_id} "
            f"elapsed={elapsed:.3f}s result={result_code} detail={detail_code} "
            f"name={pending['name']!r}",
            level,
        )
    if resume is None or result_code != 0:
        return

    _timer_cancel.set()
    if not resume:
        _elapsed_cancel.set()
    _start_elapsed_counter(resume=resume)
    _start_sc_timer()


def _on_sc_stop() -> None:
    _timer_cancel.set()
    _elapsed_cancel.set()
    with _elapsed_lock:
        global _elapsed_accum_sec, _elapsed_running_since
        _elapsed_accum_sec = 0.0
        _elapsed_running_since = None
    ui_queue.post(lambda: dpg.does_item_exist("sc_elapsed_text") and
                  dpg.set_value("sc_elapsed_text", "0:00"))
    scenario_name = dpg.get_value("sc_name")
    _dispatch(
        proto.MSG_TYPE_SCENARIO_CONTROL,
        lambda rid: tcp.send_scenario_control(
            _tcp_sock, rid, command=3, scenario_name=scenario_name),
        on_registered=lambda rid:
            _register_scenario_control(rid, 3, scenario_name),
    )


def _start_sc_timer() -> None:
    global _timer_thread, _timer_cancel
    if not dpg.get_value("sc_timer_enabled"):
        return
    total_sec = dpg.get_value("sc_timer_min") * 60 + dpg.get_value("sc_timer_sec")
    if total_sec <= 0:
        return
    _timer_cancel = threading.Event()
    cancel      = _timer_cancel
    elapsed_ev  = _elapsed_cancel   # 생성 시점의 이벤트를 캡처
    sc_name     = dpg.get_value("sc_name")

    def _run() -> None:
        timed_out = not cancel.wait(timeout=total_sec)
        # 타임아웃 후라도 수동 Stop으로 cancel이 set됐으면 중복 전송 방지
        if timed_out and not cancel.is_set():
            elapsed_ev.set()        # 캡처한 이벤트만 조작
            log.append(f"[Scenario] {total_sec}초 경과 — 자동 정지")
            _dispatch(
                proto.MSG_TYPE_SCENARIO_CONTROL,
                lambda rid: tcp.send_scenario_control(
                    _tcp_sock, rid, command=3, scenario_name=sc_name))

    _timer_thread = threading.Thread(target=_run, daemon=True)
    _timer_thread.start()


def _start_elapsed_counter(resume: bool = False) -> None:
    global _elapsed_thread, _elapsed_cancel, _elapsed_accum_sec, _elapsed_running_since
    auto_stop = dpg.get_value("sc_timer_enabled")
    total_sec = dpg.get_value("sc_timer_min") * 60 + dpg.get_value("sc_timer_sec")
    if not resume:
        _elapsed_cancel = threading.Event()
        with _elapsed_lock:
            _elapsed_accum_sec = 0.0
            _elapsed_running_since = time.monotonic()
    else:
        with _elapsed_lock:
            if _elapsed_running_since is None:
                _elapsed_running_since = time.monotonic()
    cancel = _elapsed_cancel

    def _fmt(s: int) -> str:
        return f"{s // 60}:{s % 60:02d}"

    def _run() -> None:
        while True:
            with _elapsed_lock:
                elapsed = _elapsed_accum_sec
                if _elapsed_running_since is not None:
                    elapsed += max(0.0, time.monotonic() - _elapsed_running_since)
            elapsed_i = int(elapsed)
            text = f"{_fmt(elapsed_i)} / {_fmt(total_sec)}" if (auto_stop and total_sec > 0) else _fmt(elapsed_i)
            ui_queue.post(lambda t=text: dpg.does_item_exist("sc_elapsed_text") and
                          dpg.set_value("sc_elapsed_text", t))
            if cancel.wait(timeout=0.2):
                break

    if _elapsed_thread is None or not _elapsed_thread.is_alive():
        _elapsed_thread = threading.Thread(target=_run, daemon=True)
        _elapsed_thread.start()


def _browse_suite() -> None:
    def _open_dialog():
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        path = filedialog.askopenfilename(
            title="Select Suite File",
            filetypes=[("MORAI Suite", "*.msuite"), ("All files", "*.*")],
        )
        root.destroy()
        if path:
            ui_queue.post(lambda p=path: (dpg.set_value("suite_path", p), _save_state()))
    threading.Thread(target=_open_dialog, daemon=True).start()


def _load_suite() -> None:
    path = dpg.get_value("suite_path").strip()
    if not path:
        log.append("[Suite] 파일 경로가 없습니다. Browse로 파일을 선택해 주세요.", level="WARN")
        return
    _save_state()
    _dispatch(
        proto.MSG_TYPE_LOAD_SUITE,
        lambda rid: tcp.send_load_suite(_tcp_sock, rid, suite_path=path),
        on_sent=_on_load_suite_sent,
    )


def _on_load_suite_sent(request_id: int) -> None:
    global _load_suite_pending_rid, _load_suite_started_at, _load_suite_watchdog
    with _load_suite_lock:
        _load_suite_pending_rid = request_id
        _load_suite_started_at = time.monotonic()
        if _load_suite_watchdog is None or not _load_suite_watchdog.is_alive():
            _load_suite_watchdog = threading.Thread(target=_load_suite_watchdog_run, daemon=True)
            _load_suite_watchdog.start()

    ui_queue.post(
        lambda rid=request_id: _set_load_suite_status(
            f"Loading... rid={rid}",
            (220, 200, 100, 255),
        )
    )
    log.append(f"[Suite] LoadSuite requested rid={request_id}", "INFO")


def on_load_suite_response(
    request_id: int,
    result_code: int | None,
    detail_code: int | None,
) -> None:
    global _load_suite_pending_rid
    with _load_suite_lock:
        if _load_suite_pending_rid != request_id:
            return
        started_at = _load_suite_started_at
        _load_suite_pending_rid = None

    elapsed = max(0.0, time.monotonic() - started_at)
    status_text, status_color = _load_suite_response_status(
        result_code,
        detail_code,
        elapsed,
    )
    ui_queue.post(
        lambda text=status_text, color=status_color: _set_load_suite_status(text, color)
    )
    if result_code == 0 and detail_code == 0:
        log.append(f"[Suite] LoadSuite complete in {elapsed:.1f}s", "INFO")
    else:
        log.append(
            f"[Suite] LoadSuite failed result={result_code} detail={detail_code}",
            "ERROR",
        )


def _load_suite_response_status(
    result_code: int | None,
    detail_code: int | None,
    elapsed: float,
):
    if result_code == 0 and detail_code == 0:
        return f"Complete ({elapsed:.1f}s)", (100, 220, 100, 255)
    error_code = result_code if result_code not in (None, 0) else detail_code
    suffix = f" ({error_code})" if error_code is not None else ""
    return f"Failed{suffix}", (255, 120, 120, 255)


def on_connection_lost() -> None:
    global _load_suite_pending_rid
    with _load_suite_lock:
        _load_suite_pending_rid = None
    with _scenario_control_lock:
        _scenario_play_pending.clear()
        _scenario_control_pending.clear()
    ui_queue.post(
        lambda: _set_load_suite_status(
            "Disconnected",
            (255, 120, 120, 255),
        )
    )


def _load_suite_watchdog_run() -> None:
    warned = False
    while True:
        time.sleep(0.5)
        with _load_suite_lock:
            rid = _load_suite_pending_rid
            started_at = _load_suite_started_at
        if rid is None:
            return
        elapsed = max(0.0, time.monotonic() - started_at)
        if elapsed >= _LOAD_SUITE_SOFT_TIMEOUT_SEC and not warned:
            warned = True
            log.append(
                f"[Suite] LoadSuite still loading... rid={rid} elapsed={elapsed:.1f}s",
                "WARN",
            )
            ui_queue.post(
                lambda r=rid, e=elapsed: _set_load_suite_status(
                    f"Still loading... rid={r} ({e:.1f}s)",
                    (255, 190, 90, 255),
                )
            )


def _set_load_suite_status(text: str, color) -> None:
    if dpg.does_item_exist("suite_load_status"):
        dpg.set_value("suite_load_status", text)
        dpg.configure_item("suite_load_status", color=color)


def on_simulator_status(state: int) -> None:
    def _apply(s=state) -> None:
        if not dpg.does_item_exist("simulator_status_text"):
            return
        label = _SIMULATOR_STATE_LABELS.get(s, f"UNKNOWN({s})")
        color = (140, 140, 140, 255)
        if s == 3:
            color = (255, 190, 90, 255)
        elif s == 4:
            color = (100, 220, 100, 255)
        dpg.set_value("simulator_status_text", label)
        dpg.configure_item("simulator_status_text", color=color)
    ui_queue.post(_apply)


def on_simulator_mode(mode: int, result_code: int = 0) -> None:
    def _apply(m=mode, result=result_code) -> None:
        if not dpg.does_item_exist("simulator_mode_text"):
            return
        label = proto.SIMULATOR_MODE_MAP.get(m, f"UNKNOWN({m})")
        combo_label = _simulator_mode_label(m)
        color = (100, 220, 100, 255)
        if result != 0:
            label = f"ERROR({result})"
            color = (255, 190, 90, 255)
        dpg.set_value("simulator_mode_text", label)
        dpg.configure_item("simulator_mode_text", color=color)
        if result == 0 and combo_label and dpg.does_item_exist("simulator_mode_combo"):
            dpg.set_value("simulator_mode_combo", combo_label)
            _save_state()
    ui_queue.post(_apply)


def _set_simulator_mode_status(label: str, color=(140, 140, 140, 255)) -> None:
    def _apply() -> None:
        if not dpg.does_item_exist("simulator_mode_text"):
            return
        dpg.set_value("simulator_mode_text", label)
        dpg.configure_item("simulator_mode_text", color=color)
    ui_queue.post(_apply)


def on_active_suite_status(
    active_suite_name: str,
    active_scenario_name: str,
    scenario_count: int,
    result_code: int = 0,
) -> None:
    def _apply(suite=active_suite_name, scenario=active_scenario_name, count=scenario_count, result=result_code) -> None:
        if not dpg.does_item_exist("suite_status_text"):
            return
        if result != 0:
            dpg.set_value("suite_status_text", f"ERROR({result})")
            dpg.configure_item("suite_status_text", color=(255, 190, 90, 255))
            return
        suite_label = suite or "(none)"
        scenario_label = scenario or "(none)"
        dpg.set_value("suite_status_text", f"{suite_label} / {scenario_label} ({count})")
        dpg.configure_item("suite_status_text", color=(100, 220, 100, 255))
    ui_queue.post(_apply)


def on_simulation_time_status(mode: int, result_code: int) -> None:
    def _apply(m=mode, result=result_code) -> None:
        if not dpg.does_item_exist("sim_time_status_text"):
            return
        mode_label = _time_mode_label(m)
        label = mode_label if result == 0 else f"{mode_label} / ERROR({result})"
        color = (100, 220, 100, 255) if result == 0 else (255, 190, 90, 255)
        dpg.set_value("sim_time_status_text", label)
        dpg.configure_item("sim_time_status_text", color=color)
    ui_queue.post(_apply)


def on_scenario_status(state: int, name: str = "") -> None:
    global _elapsed_accum_sec, _elapsed_running_since

    def _apply(s=state, scenario_name=name) -> None:
        if not dpg.does_item_exist("sc_status_text"):
            return
        label = {
            1: "PLAY",
            2: "PAUSE",
            3: "STOP",
            4: "COMPLETED",
        }.get(s, f"UNKNOWN({s})")
        color = (140, 140, 140, 255)
        if s == 1:
            color = (100, 220, 100, 255)
        elif s == 2:
            color = (255, 190, 90, 255)
        elif s == 4:
            color = (120, 210, 255, 255)

        text = label if not scenario_name else f"{label} ({scenario_name})"
        dpg.set_value("sc_status_text", text)
        dpg.configure_item("sc_status_text", color=color)
        if scenario_name and dpg.does_item_exist("sc_name"):
            dpg.set_value("sc_name", scenario_name)

    ui_queue.post(_apply)

    if state == 1:
        with _elapsed_lock:
            if _elapsed_running_since is None:
                _elapsed_running_since = time.monotonic()
        if _elapsed_thread is None or not _elapsed_thread.is_alive():
            _start_elapsed_counter(resume=True)
    elif state == 2:
        with _elapsed_lock:
            if _elapsed_running_since is not None:
                _elapsed_accum_sec += max(0.0, time.monotonic() - _elapsed_running_since)
                _elapsed_running_since = None
    elif state in (3, 4):
        _timer_cancel.set()
        _elapsed_cancel.set()
        with _elapsed_lock:
            _elapsed_accum_sec = 0.0
            _elapsed_running_since = None
        ui_queue.post(
            lambda: dpg.does_item_exist("sc_elapsed_text")
            and dpg.set_value("sc_elapsed_text", "0:00")
        )


def _on_sim_mode_combo(sender, app_data) -> None:
    is_variable = (app_data == "Variable")
    dpg.configure_item("sim_variable_group", show=is_variable)
    dpg.configure_item("sim_fixed_group", show=not is_variable)


def _on_set_sim_mode() -> None:
    _MODE_MAP = {
        "Variable":    proto.TIME_MODE_VARIABLE,
        "Fixed":       proto.TIME_MODE_FIXED,
    }
    mode_str = dpg.get_value("sim_mode_combo")
    mode     = _MODE_MAP[mode_str]

    if mode == proto.TIME_MODE_VARIABLE:
        params = {
            "mode": mode,
            "target_fps": int(dpg.get_value("sim_target_fps")),
            "physics_delta_time": int(dpg.get_value("sim_physics_dt")),
            "rtf": 0,
            "user_control": 0,
        }
    else:
        params = {
            "mode": mode,
            "target_fps": int(dpg.get_value("sim_target_fps")),
            "physics_delta_time": int(dpg.get_value("sim_physics_dt")),
            "rtf": _RTF_VALUES.get(dpg.get_value("sim_rtf"), 1),
            "user_control": 1 if dpg.get_value("sim_user_control") else 0,
        }

    _dispatch(
        proto.MSG_TYPE_SET_SIMULATION_TIME_MODE_COMMAND,
        lambda rid, kwargs=params:
            tcp.send_simulation_time_mode_command(_tcp_sock, rid, **kwargs),
    )


def _on_set_simulator_mode() -> None:
    _save_state()
    mode = _SIMULATOR_MODE_VALUES.get(dpg.get_value("simulator_mode_combo"))
    if mode is None:
        log.append("[Simulator] invalid simulator mode selection", "WARN")
        return
    _dispatch(
        proto.MSG_TYPE_SET_SIMULATOR_MODE,
        lambda rid, m=mode: tcp.send_set_simulator_mode(_tcp_sock, rid, m),
    )


def _on_get_simulator_mode() -> None:
    _set_simulator_mode_status("...", (180, 180, 180, 255))
    _dispatch(
        proto.MSG_TYPE_GET_SIMULATOR_MODE,
        lambda rid: tcp.send_get_simulator_mode(_tcp_sock, rid),
        on_registered=lambda rid: log.append(f"[Simulator] GetSimulatorMode requested rid={rid}", "INFO"),
    )


def _on_load_map() -> None:
    _save_state()
    map_name = dpg.get_value("simulator_map_combo")
    if map_name not in _SIMULATOR_MAP_ITEMS:
        log.append("[Simulator] invalid map selection", "WARN")
        return
    _dispatch(
        proto.MSG_TYPE_LOAD_MAP,
        lambda rid, name=map_name: tcp.send_load_map(_tcp_sock, rid, name),
    )


def _on_get_api_info() -> None:
    """GetApiSchema + GetApiInfo (Proto opcodes) on a separate connection to the same simulator.
    The legacy receiver drops Proto msg_types, so the shared socket cannot carry them."""
    if _tcp_sock is None:
        log.append("GetApiInfo: not connected", "WARN")
        return
    try:
        host, port = _tcp_sock.getpeername()[:2]
    except OSError as e:
        log.append(f"GetApiInfo: not connected ({e})", "WARN")
        return

    def run() -> None:
        try:
            # Imported here so the legacy panels keep working without the protobuf package.
            import transport.proto_client as proto_client
            with proto_client.ProtoClient(host, port) as client:
                client.load_schema()
                lines = proto_client.format_api_info(client)
            for line in lines:
                log.append(f"GetApiInfo {line}", "RECV")
            summary = (f"v{client.protocol_version}  {client.simulator_version or '-'}  "
                       f"{len(client.opcodes)} opcodes")
            ui_queue.post(lambda: dpg.set_value("api_info_text", summary))
        except Exception as e:
            log.append(f"GetApiInfo failed: {type(e).__name__}: {e}", "WARN")
            ui_queue.post(lambda: dpg.set_value("api_info_text", "failed"))

    threading.Thread(target=run, daemon=True).start()


def _simulator_mode_label(mode: int) -> Optional[str]:
    for label, value in _SIMULATOR_MODE_VALUES.items():
        if value == mode:
            return label
    return None


def _folder_btn(callback) -> None:
    """폴더 아이콘 버튼 — 텍스처가 없으면 텍스트 버튼으로 폴백."""
    import dearpygui.dearpygui as _dpg
    if _dpg.does_alias_exist("folder_icon"):
        _dpg.add_image_button("folder_icon", width=22, height=22, callback=callback)
    else:
        _dpg.add_button(label="...", callback=callback)


def _save_state() -> None:
    try:
        os.makedirs(os.path.dirname(_STATE_FILE), exist_ok=True)
        data = {
            "suite_path":        dpg.get_value("suite_path"),
            "simulator_mode_combo": dpg.get_value("simulator_mode_combo"),
            "simulator_map_combo": dpg.get_value("simulator_map_combo"),
            "sim_mode_combo":    dpg.get_value("sim_mode_combo"),
            "sim_target_fps":    dpg.get_value("sim_target_fps"),
            "sim_physics_dt":    dpg.get_value("sim_physics_dt"),
            "sim_rtf":           dpg.get_value("sim_rtf"),
            "sim_user_control":  dpg.get_value("sim_user_control"),
            "sc_timer_enabled":  dpg.get_value("sc_timer_enabled"),
            "sc_timer_min":      dpg.get_value("sc_timer_min"),
            "sc_timer_sec":      dpg.get_value("sc_timer_sec"),
        }
        with open(_STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
    except Exception as e:
        print(f"[Commands] save state error: {e}")


def _load_state() -> None:
    if not os.path.isfile(_STATE_FILE):
        return
    try:
        with open(_STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if data.get("suite_path") and dpg.does_item_exist("suite_path"):
            dpg.set_value("suite_path", data["suite_path"])
        if dpg.does_item_exist("simulator_mode_combo"):
            mode_label = data.get("simulator_mode_combo", "SCENARIO (1)")
            if mode_label in _SIMULATOR_MODE_VALUES:
                dpg.set_value("simulator_mode_combo", mode_label)
        if dpg.does_item_exist("simulator_map_combo"):
            map_name = data.get("simulator_map_combo", _SIMULATOR_MAP_ITEMS[0])
            if map_name in _SIMULATOR_MAP_ITEMS:
                dpg.set_value("simulator_map_combo", map_name)
        if dpg.does_item_exist("sim_mode_combo"):
            dpg.set_value("sim_mode_combo", data.get("sim_mode_combo", "Fixed"))
            _on_sim_mode_combo(None, dpg.get_value("sim_mode_combo"))
        if dpg.does_item_exist("sim_target_fps"):
            dpg.set_value("sim_target_fps", data.get("sim_target_fps", data.get("sim_delta_ms", 60)))
        if dpg.does_item_exist("sim_physics_dt"):
            dpg.set_value("sim_physics_dt", data.get("sim_physics_dt", data.get("sim_physics_dt_fixed", data.get("sim_physics_dt_var", 10))))
        if dpg.does_item_exist("sim_rtf"):
            saved_rtf = data.get("sim_rtf", "Real-Time")
            if saved_rtf in (2, "2", "Unlimited"):
                saved_rtf = "Unlimited"
            else:
                saved_rtf = "Real-Time"
            dpg.set_value("sim_rtf", saved_rtf)
        if dpg.does_item_exist("sim_user_control"):
            dpg.set_value("sim_user_control", bool(data.get("sim_user_control", False)))
        if dpg.does_item_exist("sc_timer_enabled"):
            dpg.set_value("sc_timer_enabled", data.get("sc_timer_enabled", True))
        if dpg.does_item_exist("sc_timer_min"):
            dpg.set_value("sc_timer_min", data.get("sc_timer_min", 1))
        if dpg.does_item_exist("sc_timer_sec"):
            dpg.set_value("sc_timer_sec", data.get("sc_timer_sec", 0))
    except Exception as e:
        print(f"[Commands] load state error: {e}")


def _section(label: str) -> None:
    dpg.add_spacer(height=6)
    dpg.add_text(label, color=(200, 200, 100, 255))
    dpg.add_separator()
    dpg.add_spacer(height=2)



