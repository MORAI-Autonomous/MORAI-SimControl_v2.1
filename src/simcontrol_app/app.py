from __future__ import annotations

"""MORAI SimControl app shell.

Start screen: simulator status, connect, open scenario.
Workspace: status / playback bar, work areas (view, send, replay, examples; empty for now), log drawer.
All simulator calls run on worker threads; results come back through utils.ui_queue.
"""

import os
import socket
import subprocess
import sys
import traceback
from pathlib import Path
import threading
import time
from collections import deque
from typing import Any, Callable, Dict, Optional

import dearpygui.dearpygui as dpg

from transport import proto_client
from utils import ui_queue
from simcontrol_app import log_store
from simcontrol_app import diag
from simcontrol_app import user_state
from simcontrol_app.view_area import ViewArea
from simcontrol_app.send_area import SendArea
from simcontrol_app.examples_area import ExamplesArea
from simcontrol_app.automation_area import AutomationArea
from simcontrol_app.replay_area import ReplayArea
from simcontrol_app.sim_settings import SimSettingsWindow
from simcontrol_app.recorder import Recorder
from simcontrol_app import stepper as stepper_mod
from simcontrol_app.widgets import add_switch

TITLE = "MORAI SimControl"
_ASSET_DIR = Path(__file__).resolve().parents[2] / "assets"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 20000
POLL_SEC = 1.0
FPS_SAMPLES = 5  # top-bar FPS is the mean of this many polls
LOG_ROWS_MAX = 500
BODY_PX = 18
TITLE_PX = 32
CARD_MIN_W = 340
STACKED_CARD_H = (150, 210, 330)

# MORAI dark palette.
C_BG = (23, 22, 27)
C_SURFACE = (40, 39, 47)
C_WELL = (29, 28, 33)
C_BORDER = (52, 51, 60)
C_ACCENT = (52, 123, 255)
C_TEXT = (231, 232, 238)
C_MUTED = (178, 179, 190)
C_FAINT = (140, 141, 152)
C_PASS = (52, 209, 127)
C_WARN = (255, 191, 77)
C_FAIL = (255, 97, 102)
LEVEL_COLORS = {"INFO": C_MUTED, "WARN": C_WARN, "ERROR": C_FAIL}

AREAS = [
    ("view", "보기", "센서·메시지 데이터를 받아 확인"),
    ("send", "보내기", "차량 제어·객체 배치"),
    ("replay", "재현", "파일·궤적 재생"),
    ("examples", "예제", "경로 추종 등 예제 실행"),
    ("automation", "Automation API", "API 호출·자동 테스트"),
]

STATE_LABELS = {
    "SCENARIO_STATE_PLAYING": ("재생 중", C_PASS),
    "SCENARIO_STATE_PAUSED": ("일시 정지", C_WARN),
    "SCENARIO_STATE_STOPPED": ("정지", C_MUTED),
    "SCENARIO_STATE_COMPLETED": ("완료", C_MUTED),
}


def _first_existing(paths) -> str:
    for path in paths:
        if os.path.exists(path):
            return str(path)
    return ""


def _write_error_log(text: str) -> None:
    try:
        log_dir = Path(__file__).resolve().parents[2] / "logs"
        log_dir.mkdir(exist_ok=True)
        with open(log_dir / "simcontrol_error.log", "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + text + "\n")
    except OSError:
        pass


TB_CTRL_W = 600  # EDIT/PLAY mode, play/pause, stop and the run state, kept at the right edge
TB_HOME_W = 56  # back-to-connection button at the left edge


def _start_watchdog(app: "SimControlApp") -> None:
    """Writes every thread's stack to logs/simcontrol_error.log when the UI loop stops for STALL_SEC,
    or when a file named logs/dump_now appears (deleted after the dump). For a frozen window."""
    import faulthandler
    app._heartbeat = time.monotonic()
    log_dir = Path(__file__).resolve().parents[2] / "logs"
    trigger = log_dir / "dump_now"

    def dump(reason: str) -> None:
        try:
            log_dir.mkdir(exist_ok=True)
            with open(log_dir / "simcontrol_error.log", "a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {reason} · threads {threading.active_count()}\n")
                f.flush()
                faulthandler.dump_traceback(file=f, all_threads=True)
                f.write("\n")
        except OSError:
            pass

    diag = _Diagnostics(log_dir / "simcontrol_diag.log")

    def loop() -> None:
        stalled = False
        while True:
            time.sleep(1.0)
            diag.poll()
            idle = time.monotonic() - app._heartbeat
            if idle > STALL_SEC and not stalled:
                stalled = True
                dump(f"UI loop stalled {idle:.0f}s")
            elif idle <= STALL_SEC:
                stalled = False
            if trigger.exists():
                try:
                    trigger.unlink()
                except OSError:
                    pass
                dump("dump requested")
    threading.Thread(target=loop, daemon=True, name="ui-watchdog").start()


STALL_SEC = 5.0
DIAG_EVERY_SEC = 60.0


class _Diagnostics:
    """For the window that stops drawing after the PC was left alone: writes to logs/simcontrol_diag.log
    every minute (frames drawn, viewport size/minimized, user idle time) and at once when the session
    locks/unlocks, the user comes back after a long idle (display likely off) or the PC wakes from sleep
    (wall clock jumps past the monotonic clock). Read only; Windows calls are skipped elsewhere."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._last_write = 0.0
        self._wall = time.time()
        self._mono = time.monotonic()
        self._locked: Optional[bool] = None
        self._idle_prev = 0.0
        self._win = sys.platform == "win32"
        self.write("start")

    def write(self, event: str) -> None:
        try:
            frames = dpg.get_frame_count()
            vp = f"{dpg.get_viewport_client_width()}x{dpg.get_viewport_client_height()}"
            minimized = dpg.is_viewport_ok() is False
        except Exception:
            frames, vp, minimized = -1, "?", "?"
        line = (f"{time.strftime('%Y-%m-%d %H:%M:%S')} {event} · frames {frames} · viewport {vp}"
                f" · not_ok {minimized} · idle {self._idle():.0f}s · locked {self._locked}\n")
        try:
            self._path.parent.mkdir(exist_ok=True)
            with open(self._path, "a", encoding="utf-8") as f:
                f.write(line)
        except OSError:
            pass
        self._last_write = time.monotonic()

    def _idle(self) -> float:
        if not self._win:
            return 0.0
        try:
            import ctypes

            class LASTINPUTINFO(ctypes.Structure):
                _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]
            info = LASTINPUTINFO(ctypes.sizeof(LASTINPUTINFO), 0)
            ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info))
            return ((ctypes.windll.kernel32.GetTickCount() - info.dwTime) & 0xFFFFFFFF) / 1000.0
        except Exception:
            return 0.0

    def _is_locked(self) -> Optional[bool]:
        if not self._win:
            return None
        try:
            import ctypes
            user32 = ctypes.windll.user32
            desk = user32.OpenInputDesktop(0, False, 0x0100)  # DESKTOP_SWITCHDESKTOP
            if not desk:
                return True
            ok = user32.SwitchDesktop(desk)
            user32.CloseDesktop(desk)
            return not ok
        except Exception:
            return None

    def poll(self) -> None:
        now_wall, now_mono = time.time(), time.monotonic()
        jump = (now_wall - self._wall) - (now_mono - self._mono)
        self._wall, self._mono = now_wall, now_mono
        if jump > 30:
            self.write(f"wake from sleep? (wall clock +{jump:.0f}s)")
        locked = self._is_locked()
        if locked != self._locked:
            prev, self._locked = self._locked, locked
            if prev is not None:
                self.write("session locked" if locked else "session unlocked")
        idle = self._idle()
        if self._idle_prev > 300 and idle < 5:
            self.write(f"user back after {self._idle_prev:.0f}s idle")
        self._idle_prev = idle
        if now_mono - self._last_write >= DIAG_EVERY_SEC:
            self.write("tick")
SLOW_POLLS_MAX = 6  # polls timing out in a row (5 s each) before the simulator counts as gone


class SimLink:
    """One TCP connection to the simulator; every call is serialized by a lock."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.client: Optional[proto_client.ProtoClient] = None

    @property
    def connected(self) -> bool:
        return self.client is not None

    def connect(self, host: str, port: int) -> str:
        client = proto_client.ProtoClient(host, port)
        client.connect()
        try:
            client.load_schema()
        except Exception:
            client.close()
            raise
        with self._lock:
            self.client = client
        return client.simulator_version

    def close(self) -> None:
        with self._lock:
            if self.client is not None:
                self.client.close()
            self.client = None

    def call(self, op: str, **fields: Any) -> Dict[str, Any]:
        with self._lock:
            if self.client is None:
                raise RuntimeError("not connected")
            return self.client.call(op, **fields)


def _run_async(fn: Callable[[], Any], on_done: Callable[[Any], None],
               on_error: Callable[[Exception], None]) -> None:
    def worker() -> None:
        try:
            result = fn()
        except Exception as exc:  # reported on the UI thread
            ui_queue.post(lambda e=exc: on_error(e))
            return
        ui_queue.post(lambda r=result: on_done(r))
    threading.Thread(target=worker, daemon=True).start()


class SimControlApp:
    def __init__(self) -> None:
        self.link = SimLink()
        self.view_area = ViewArea(self.link.call, lambda: self.link.connected,
                                  lambda: self.status.get("mode", ""), lambda: self.status.get("state", ""))
        self.send_area = SendArea(self.link.call, lambda: self.link.connected,
                                  lambda: dpg.get_value("in_host").strip(), self.view_area.message_on_port)
        self.examples_area = ExamplesArea(self.link.call, lambda: self.link.connected)
        self.automation_area = AutomationArea(self.link.call, lambda: self.link.client)
        self.replay_area = ReplayArea(self.link.call, lambda: self.link.connected)
        self.sim_settings = SimSettingsWindow(self.link.call, lambda: self.link.connected)
        self.stepper = stepper_mod.Stepper(lambda: (dpg.get_value("in_host").strip(), int(dpg.get_value("in_port"))))
        stepper_mod.STEPPER = self.stepper
        self.recorder = Recorder(self.link.call, lambda: self.link.connected, self._to_replay_tracks)
        self.summary: Dict[str, Any] = {}
        self.status: Dict[str, Any] = {}
        self.area = "view"
        self.log_seq = 0
        self.log_filter_level = "ALL"
        self.log_filter_text = ""
        self.log_follow = True
        self.drawer_open = True
        self.suite_key = ""  # the open suite's name; views and object picks are kept per suite
        self._last_capture = 0.0
        self._poll_stop = threading.Event()
        self.title_font = 0
        self.bold_font = 0
        self.mono_font = 0
        self.code_font = 0

    # ---- build --------------------------------------------------------------

    def build(self) -> None:
        self._load_font()
        self.automation_area.mono_font = self.code_font
        self._build_theme()
        with dpg.window(tag="start_win", no_title_bar=True, no_move=True, no_resize=True):
            self._build_start()
        with dpg.window(tag="work_win", no_title_bar=True, no_move=True, no_resize=True, show=False):
            self._build_workspace()
        self.sim_settings.build()
        self.recorder.build()
        dpg.set_primary_window("start_win", True)

    def _load_font(self) -> None:
        # Bundled Pretendard (mono: Nanum Gothic Coding) first so the app looks the same on every PC; system fonts as fallback.
        fonts_dir = Path(__file__).resolve().parents[2] / "assets" / "fonts"
        regular = _first_existing([fonts_dir / "Pretendard-Regular.ttf", "C:/Windows/Fonts/malgun.ttf",
                                   "/usr/share/fonts/truetype/nanum/NanumGothic.ttf"])
        bold = _first_existing([fonts_dir / "Pretendard-SemiBold.ttf", "C:/Windows/Fonts/malgunbd.ttf"]) or regular
        mono = _first_existing([fonts_dir / "NanumGothicCoding-Regular.ttf", "C:/Windows/Fonts/consola.ttf"])
        # JSON in the Automation area: Consolas (no Hangul glyphs; Korean in a value shows as '?')
        code = _first_existing(["C:/Windows/Fonts/consola.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"]) or mono
        if not regular:
            return

        def make(path: str, size: int) -> int:
            with dpg.font(path, size) as font:
                dpg.add_font_range_hint(dpg.mvFontRangeHint_Default)
                dpg.add_font_range_hint(dpg.mvFontRangeHint_Korean)
                dpg.add_font_range(0x2000, 0x27FF)
            return font

        with dpg.font_registry():
            body = make(regular, BODY_PX)
            self.title_font = make(bold, TITLE_PX)
            self.bold_font = make(bold, BODY_PX)
            self.mono_font = make(mono, BODY_PX - 1) if mono else 0
            self.code_font = make(code, BODY_PX - 1) if code else 0
        dpg.bind_font(body)

    def _bold(self, item: int) -> None:
        if self.bold_font:
            dpg.bind_item_font(item, self.bold_font)

    def _build_theme(self) -> None:
        with dpg.theme() as theme:
            with dpg.theme_component(dpg.mvAll):
                dpg.add_theme_color(dpg.mvThemeCol_WindowBg, C_BG)
                dpg.add_theme_color(dpg.mvThemeCol_ChildBg, C_SURFACE)
                dpg.add_theme_color(dpg.mvThemeCol_FrameBg, C_WELL)
                dpg.add_theme_color(dpg.mvThemeCol_Border, C_BORDER)
                dpg.add_theme_color(dpg.mvThemeCol_Text, C_TEXT)
                dpg.add_theme_color(dpg.mvThemeCol_TextDisabled, C_FAINT)
                dpg.add_theme_color(dpg.mvThemeCol_Button, (55, 54, 66))
                dpg.add_theme_color(dpg.mvThemeCol_ButtonHovered, (72, 71, 86))
                dpg.add_theme_color(dpg.mvThemeCol_ButtonActive, C_ACCENT)
                dpg.add_theme_color(dpg.mvThemeCol_Header, (38, 56, 92))
                dpg.add_theme_color(dpg.mvThemeCol_HeaderHovered, (48, 70, 115))
                dpg.add_theme_color(dpg.mvThemeCol_TableHeaderBg, C_WELL)
                dpg.add_theme_color(dpg.mvThemeCol_TableRowBgAlt, (34, 33, 40))
                dpg.add_theme_style(dpg.mvStyleVar_FrameRounding, 4)
                dpg.add_theme_style(dpg.mvStyleVar_ChildRounding, 5)
                dpg.add_theme_style(dpg.mvStyleVar_FramePadding, 10, 6)
                dpg.add_theme_style(dpg.mvStyleVar_ItemSpacing, 8, 8)
                dpg.add_theme_style(dpg.mvStyleVar_CellPadding, 10, 4)
            # Disabled buttons look disabled: dim, no hover or press colour (DearPyGui keeps the
            # enabled look otherwise, so a refused click felt like a click that did nothing)
            with dpg.theme_component(dpg.mvButton, enabled_state=False):
                dpg.add_theme_color(dpg.mvThemeCol_Button, (40, 39, 47))
                dpg.add_theme_color(dpg.mvThemeCol_ButtonHovered, (40, 39, 47))
                dpg.add_theme_color(dpg.mvThemeCol_ButtonActive, (40, 39, 47))
                dpg.add_theme_color(dpg.mvThemeCol_Text, (95, 96, 106))
        dpg.bind_theme(theme)
        with dpg.theme(tag="th_primary"):
            with dpg.theme_component(dpg.mvButton):
                dpg.add_theme_color(dpg.mvThemeCol_Button, C_ACCENT)
                dpg.add_theme_color(dpg.mvThemeCol_ButtonHovered, (80, 145, 255))
        with dpg.theme(tag="th_danger"):
            with dpg.theme_component(dpg.mvButton):
                dpg.add_theme_color(dpg.mvThemeCol_Button, (120, 36, 40))
                dpg.add_theme_color(dpg.mvThemeCol_ButtonHovered, (160, 48, 54))
                dpg.add_theme_color(dpg.mvThemeCol_Text, (255, 210, 210))
        with dpg.theme(tag="th_rec_icon"):
            with dpg.theme_component(dpg.mvButton):
                dpg.add_theme_color(dpg.mvThemeCol_Text, (235, 70, 70))
        with dpg.theme(tag="th_play_icon"):
            with dpg.theme_component(dpg.mvButton):
                dpg.add_theme_color(dpg.mvThemeCol_Text, (80, 200, 120))
        with dpg.theme(tag="th_selected"):
            with dpg.theme_component(dpg.mvButton):
                dpg.add_theme_color(dpg.mvThemeCol_Button, C_ACCENT)
                dpg.add_theme_color(dpg.mvThemeCol_ButtonHovered, (80, 145, 255))
                dpg.add_theme_color(dpg.mvThemeCol_Text, (255, 255, 255))

    def _build_start(self) -> None:
        card_w, card_h = 460, 320
        dpg.add_spacer(height=24)
        with dpg.group(horizontal=True):
            dpg.add_spacer(width=40)
            with dpg.group():
                dpg.add_text("MORAI SIMCONTROL", color=C_FAINT)
                title = dpg.add_text("시뮬레이터 연결 준비")
                if self.title_font:
                    dpg.bind_item_font(title, self.title_font)
                dpg.add_spacer(height=12)
                with dpg.group(horizontal=True, tag="grp_steps"):
                    with dpg.child_window(tag="card_1", width=card_w, height=card_h, border=True):
                        dpg.add_text("STEP 01", color=C_FAINT)
                        self._bold(dpg.add_text("시뮬레이터 상태"))
                        dpg.add_spacer(height=8)
                        dpg.add_text("○ 확인 전 · 연결하면 상태를 표시합니다", tag="st_sim",
                                     color=C_MUTED, wrap=card_w - 30)
                    with dpg.child_window(tag="card_2", width=card_w, height=card_h, border=True):
                        dpg.add_text("STEP 02", color=C_FAINT)
                        self._bold(dpg.add_text("연결"))
                        dpg.add_spacer(height=8)
                        with dpg.group(horizontal=True):
                            dpg.add_input_text(tag="in_host", default_value=DEFAULT_HOST, width=220)
                            dpg.add_input_int(tag="in_port", default_value=DEFAULT_PORT, width=-1, step=0)
                        dpg.add_button(tag="btn_connect", label="연결", width=-1, height=36,
                                       callback=self._on_connect)
                        dpg.bind_item_theme("btn_connect", "th_primary")
                        dpg.add_text("", tag="st_connect", color=C_MUTED, wrap=card_w - 30)
                        dpg.add_spacer(height=8)
                        dpg.add_button(tag="btn_reset_state", label="저장된 화면 설정 초기화", width=-1,
                                       callback=self._reset_saved_state)
                        with dpg.tooltip("btn_reset_state"):
                            dpg.add_text("IP·Port, 최근 Suite, 화면 배치와 입력값을 지웁니다.\n"
                                         "다음 실행부터 기본값으로 시작합니다.")
                    with dpg.child_window(tag="card_3", width=card_w, height=card_h, border=True):
                        dpg.add_text("STEP 03", color=C_FAINT)
                        self._bold(dpg.add_text("시나리오 선택"))
                        dpg.add_spacer(height=8)
                        with dpg.group(tag="grp_not_connected"):
                            dpg.add_text("연결하면 지금 열린 시나리오가 보입니다.", color=C_MUTED)
                        with dpg.group(tag="grp_connected", show=False):
                            dpg.add_text("", tag="st_current", wrap=card_w - 30)
                            dpg.add_button(tag="btn_enter", label="그대로 시작", width=-1, height=36,
                                           callback=self._enter_workspace)
                            dpg.bind_item_theme("btn_enter", "th_primary")
                            dpg.add_spacer(height=6)
                            dpg.add_text("다른 Suite 열기", color=C_MUTED)
                            with dpg.group():
                                with dpg.group(horizontal=True):
                                    dpg.add_input_text(tag="in_suite", hint="Suite 경로 (.msuite)", width=-90)
                                    dpg.add_button(label="찾기", width=-1, callback=self._browse_suite)
                                dpg.add_combo((), tag="in_recent", width=-1, default_value="최근 Suite",
                                              callback=lambda s, a: dpg.set_value("in_suite", a))
                                dpg.add_button(tag="btn_open_suite", label="열고 시작", width=-1, height=36,
                                               callback=self._on_open_suite)
                                dpg.add_text("", tag="st_suite", color=C_MUTED, wrap=card_w - 30)

    def _browse_suite(self) -> None:
        # The system's own open dialog (Windows Explorer style) instead of DearPyGui's drawn one. Tk runs on
        # its own thread so the UI keeps drawing while the dialog is open.
        current = (dpg.get_value("in_suite") or "").strip().strip('"')
        start = os.path.dirname(current) if current else ""

        def worker() -> None:
            path = ""
            try:
                import tkinter
                from tkinter import filedialog
                root = tkinter.Tk()
                root.withdraw()
                root.attributes("-topmost", True)
                path = filedialog.askopenfilename(parent=root, title="Suite 열기", initialdir=start or None,
                                                  filetypes=[("MORAI Suite", "*.msuite"), ("모든 파일", "*.*")])
                root.destroy()
            except Exception as exc:
                ui_queue.post(lambda e=exc: log_store.error("앱", f"파일 대화상자를 열지 못했습니다: {e}"))
                return
            if path:
                ui_queue.post(lambda p=os.path.normpath(path): dpg.set_value("in_suite", p))
        threading.Thread(target=worker, daemon=True, name="suite-dialog").start()

    def _build_workspace(self) -> None:
        with dpg.child_window(tag="topbar", height=52, border=False):
            # Status text lives in its own fixed-width box on the left so its changing length never
            # moves the playback controls, which sit in a fixed box on the right.
            with dpg.group(horizontal=True):
                dpg.add_button(tag="tb_home", label="←", width=40, callback=self._to_start)
                with dpg.tooltip("tb_home"):
                    dpg.add_text("연결 화면으로")
                dpg.add_spacer(width=8)
                with dpg.child_window(tag="tb_info", width=600, height=40, border=False, no_scrollbar=True):
                    with dpg.group(horizontal=True):
                        dpg.add_text("", tag="tb_scenario")
                        dpg.add_text("", tag="tb_time", color=C_MUTED)
                        dpg.add_text("", tag="tb_step", show=False)
                        with dpg.tooltip("tb_step"):
                            dpg.add_text("client stepping 실행입니다.\n"
                                         "SimControl 기능(Path Follow · Chaser · 재생 · 기록 · 주기 송신)을 시작하면\n"
                                         "이 앱이 FPS x RTF 속도로 StepSimulation 을 보냅니다.")
                        dpg.add_text("|", color=C_FAINT)
                        dpg.add_text("", tag="tb_conn", color=C_MUTED)
                with dpg.child_window(tag="tb_ctrl", width=TB_CTRL_W, height=40, border=False, no_scrollbar=True):
                    with dpg.group(horizontal=True):
                        # Scenario mode: interfaces are switched in EDIT; ▶ itself goes to PLAY mode first
                        dpg.add_button(tag="tb_mode_edit", label="편집", width=52,
                                       callback=lambda: self._set_mode("SCENARIO_MODE_EDIT"))
                        with dpg.tooltip("tb_mode_edit"):
                            dpg.add_text("편집 모드 — 인터페이스 켜기/끄기, 센서 속성 변경")
                        dpg.add_button(tag="tb_mode_play", label="재생", width=52,
                                       callback=lambda: self._set_mode("SCENARIO_MODE_PLAY"))
                        with dpg.tooltip("tb_mode_play"):
                            dpg.add_text("재생 모드 — ▶ 로 시나리오 실행 (▶ 는 재생 모드로 먼저 바꿉니다)")
                        dpg.add_spacer(width=6)
                        # Play and pause share one button (▶ / ||); the state text sits after the buttons so
                        # its length never moves them.
                        dpg.add_button(tag="tb_play", label="▶", width=40, callback=self._play_pause)
                        dpg.bind_item_theme("tb_play", "th_play_icon")
                        dpg.add_button(label="■", width=40, callback=lambda: self._control("SCENARIO_ACTION_STOP"))
                        dpg.add_button(tag="tb_rec", label="●", width=40, callback=self.recorder.open)
                        dpg.bind_item_theme("tb_rec", "th_rec_icon")
                        with dpg.tooltip("tb_rec"):
                            dpg.add_text("기록 창 (궤적 …) · 기록 중엔 경과 시간")
                        dpg.add_button(tag="tb_settings", label="설정", width=56, callback=self.sim_settings.open)
                        with dpg.tooltip("tb_settings"):
                            dpg.add_text("시뮬레이션 설정 (Timestep · Flow)")
                        dpg.add_spacer(width=6)
                        dpg.add_text("●", tag="tb_dot", color=C_MUTED)
                        dpg.add_text("", tag="tb_state")
        with dpg.group(horizontal=True, tag="work_body"):
            with dpg.child_window(tag="nav", width=200, border=False):
                dpg.add_text("작업 영역", color=C_FAINT)
                for key, label, _desc in AREAS:
                    dpg.add_button(tag=f"nav_{key}", label=label, width=-1, height=40,
                                   callback=lambda s, a, u: self._select_area(u), user_data=key)
            with dpg.child_window(tag="area_host", border=False):
                for key, label, desc in AREAS:
                    with dpg.group(tag=f"area_{key}", show=False):
                        if key == "view":
                            self.view_area.build(f"area_{key}")
                            continue
                        if key == "send":
                            self.send_area.build(f"area_{key}")
                            continue
                        if key == "replay":
                            self.replay_area.build(f"area_{key}")
                            continue
                        if key == "examples":
                            self.examples_area.build(f"area_{key}")
                            continue
                        if key == "automation":
                            self.automation_area.build(f"area_{key}")
                            continue
                        dpg.add_text(label)
                        dpg.add_text(desc, color=C_MUTED)
                        dpg.add_text("(기존 기능을 이 영역으로 옮길 예정)", color=C_FAINT)
        with dpg.child_window(tag="drawer", border=False):
            with dpg.group(horizontal=True):
                dpg.add_button(tag="btn_drawer", label="▼ 로그", callback=self._toggle_drawer)
                dpg.add_combo(("ALL", "INFO", "WARN", "ERROR"), tag="log_level", default_value="ALL", width=90,
                              callback=lambda s, a: self._set_log_filter(level=a))
                dpg.add_input_text(tag="log_search", hint="검색", width=220, callback=lambda s, a: self._set_log_filter(text=a))
                add_switch("sw_log_follow", "자동 스크롤", default=True,
                           callback=lambda on: setattr(self, "log_follow", on))
                dpg.add_button(label="지우기", callback=self._clear_log)
                dpg.add_button(label="로그 폴더", callback=self._open_log_folder)
            with dpg.table(tag="log_table", header_row=True, scrollY=True, row_background=True,
                           borders_innerH=False, policy=dpg.mvTable_SizingFixedFit, height=-1):
                dpg.add_table_column(label="시각", width_fixed=True, init_width_or_weight=140)
                dpg.add_table_column(label="수준", width_fixed=True, init_width_or_weight=60)
                dpg.add_table_column(label="출처", width_fixed=True, init_width_or_weight=110)
                dpg.add_table_column(label="내용", width_stretch=True)
        self._select_area("view")

    # ---- layout -------------------------------------------------------------

    def _apply_start_layout(self) -> None:
        # Three cards side by side; stacked when the window is too narrow for three.
        avail = dpg.get_viewport_client_width() - 40 - 40
        gap = 8
        side_by_side = avail >= 3 * CARD_MIN_W + 2 * gap
        card_w = int((avail - 2 * gap) / 3) if side_by_side else min(avail, 3 * CARD_MIN_W)
        dpg.configure_item("grp_steps", horizontal=side_by_side)
        for i in (1, 2, 3):
            # Stacked cards get fixed heights sized to their content; height 0 in DearPyGui fills the window.
            dpg.configure_item(f"card_{i}", width=card_w,
                               height=360 if side_by_side else STACKED_CARD_H[i - 1])
        for tag in ("st_sim", "st_connect", "st_current", "st_suite"):
            dpg.configure_item(tag, wrap=card_w - 30)

    def _apply_layout(self) -> None:
        self._apply_start_layout()
        if not dpg.is_item_shown("work_win"):
            return
        h = dpg.get_viewport_client_height()
        drawer_h = 260 if self.drawer_open else 44
        body_h = max(120, h - 52 - drawer_h - 32)
        dpg.configure_item("nav", height=body_h)
        dpg.configure_item("tb_info", width=max(200, dpg.get_viewport_client_width() - TB_CTRL_W - TB_HOME_W - 40))
        dpg.configure_item("area_host", height=body_h)
        self.view_area.set_size(dpg.get_viewport_client_width() - 200 - 40, body_h - 16)
        self.send_area.set_size(dpg.get_viewport_client_width() - 200 - 40, body_h - 16)
        self.examples_area.set_size(dpg.get_viewport_client_width() - 200 - 40, body_h - 16)
        self.replay_area.set_size(dpg.get_viewport_client_width() - 200 - 40, body_h - 16)
        self.automation_area.set_size(dpg.get_viewport_client_width() - 200 - 40, body_h - 16)
        dpg.configure_item("drawer", height=drawer_h - 8)
        dpg.configure_item("log_table", show=self.drawer_open)

    def _toggle_drawer(self) -> None:
        self.drawer_open = not self.drawer_open
        dpg.configure_item("btn_drawer", label="▼ 로그" if self.drawer_open else "▶ 로그")
        self._apply_layout()

    # ---- start screen -------------------------------------------------------

    def _on_connect(self) -> None:
        if self.link.connected:
            self._disconnect()
            return
        host = dpg.get_value("in_host").strip()
        port = int(dpg.get_value("in_port"))
        dpg.set_value("st_connect", f"{host}:{port} 연결 중…")
        dpg.configure_item("btn_connect", enabled=False)

        def done(version: str) -> None:
            dpg.configure_item("btn_connect", enabled=True, label="연결 끊기")
            dpg.set_value("st_connect", f"연결됨 · {host}:{port}")
            log_store.info("연결", f"{host}:{port} 연결 · 시뮬레이터 {version}")
            self._start_polling()

        def failed(exc: Exception) -> None:
            dpg.configure_item("btn_connect", enabled=True)
            dpg.set_value("st_connect", f"연결 실패: {exc}")
            dpg.set_value("st_sim", "○ 응답 없음 · 시뮬레이터가 실행 중인지 확인하세요")
            dpg.configure_item("st_sim", color=C_WARN)
            log_store.error("연결", f"{host}:{port} 연결 실패: {exc}")

        _run_async(lambda: self.link.connect(host, port), done, failed)

    def _disconnect(self) -> None:
        self._poll_stop.set()
        self.view_area.stop_all()
        self.send_area.shutdown()
        self.examples_area.shutdown()
        self.automation_area.tests.shutdown()
        self.replay_area.shutdown()
        self.recorder.stop()
        self.stepper.shutdown()
        self.link.close()
        self.summary, self.status = {}, {}
        dpg.configure_item("btn_connect", label="연결")
        dpg.set_value("st_connect", "연결 끊김")
        dpg.set_value("st_sim", "○ 확인 전 · 연결하면 상태를 표시합니다")
        dpg.configure_item("st_sim", color=C_MUTED)
        dpg.configure_item("grp_connected", show=False)
        dpg.configure_item("grp_not_connected", show=True)
        log_store.info("연결", "연결을 끊었습니다")
        self._to_start()

    def _on_open_suite(self) -> None:
        # Paths copied from Explorer ("Copy as path") come wrapped in quotes.
        path = dpg.get_value("in_suite").strip().strip('"').strip("'").strip().replace("\\", "/")
        if not path:
            return
        dpg.set_value("in_suite", path)
        dpg.configure_item("btn_open_suite", enabled=False)
        dpg.set_value("st_suite", "여는 중… 맵 로딩에 시간이 걸릴 수 있습니다")
        log_store.info("시나리오", f"Suite 여는 중: {path}")

        def done(_r: Any) -> None:
            dpg.configure_item("btn_open_suite", enabled=True)
            dpg.set_value("st_suite", "")
            user_state.add_recent_suite(path)
            dpg.configure_item("in_recent", items=user_state.get("recent_suites", []))
            self._enter_workspace()

        def failed(e: Exception) -> None:
            dpg.configure_item("btn_open_suite", enabled=True)
            dpg.set_value("st_suite", f"열기 실패: {e}")
            log_store.error("시나리오", f"OpenSuite 실패: {e}")

        _run_async(lambda: self.link.call("OpenSuite", path=path), done, failed)

    def _enter_workspace(self) -> None:
        dpg.configure_item("start_win", show=False)
        dpg.configure_item("work_win", show=True)
        dpg.set_primary_window("work_win", True)
        self._apply_layout()

    def _to_start(self) -> None:
        dpg.configure_item("work_win", show=False)
        dpg.configure_item("start_win", show=True)
        dpg.set_primary_window("start_win", True)

    # ---- status polling -----------------------------------------------------

    def _start_polling(self) -> None:
        self._poll_stop = threading.Event()
        stop = self._poll_stop

        def loop() -> None:
            slow = 0  # polls in a row the simulator did not answer in time
            while not stop.is_set():
                try:
                    summary = self.link.call("GetSimulatorSummary")
                    status = self.link.call("GetScenarioStatus")
                    try:
                        tm = self.link.call("GetTimeMode")
                    except Exception:
                        tm = {}
                    ui_queue.post(lambda a=summary, b=status, c=tm: self._on_status(a, b, c))
                    if slow:
                        ui_queue.post(lambda n=slow: log_store.info("연결", f"시뮬레이터 응답 다시 받음 ({n}회 지연 후)"))
                    slow = 0
                except proto_client.ProtoCallError:
                    pass  # it answered (with an error, e.g. busy): still there
                except socket.timeout as exc:
                    # Busy for a while (saving a suite, loading a map): keep the connection, give up only after
                    # SLOW_POLLS_MAX polls in a row.
                    slow += 1
                    if slow == 1:
                        ui_queue.post(lambda: log_store.warn("연결", "시뮬레이터가 바빠 응답이 늦습니다 (기다리는 중)"))
                    if slow >= SLOW_POLLS_MAX:
                        if not stop.is_set():
                            ui_queue.post(lambda e=exc: self._on_lost(e))
                        return
                except Exception as exc:
                    if not stop.is_set():
                        ui_queue.post(lambda e=exc: self._on_lost(e))
                    return
                stop.wait(POLL_SEC)

        threading.Thread(target=loop, daemon=True).start()

    def _on_status(self, summary: Dict[str, Any], status: Dict[str, Any], tm: Dict[str, Any]) -> None:
        self.summary, self.status = summary, status
        version = summary.get("simulator_version", "?")
        dpg.set_value("st_sim", f"● 실행 중 · {version} · 맵 {summary.get('map_name') or '-'}")
        dpg.configure_item("st_sim", color=C_PASS)
        suite = (status.get("suite") or {}).get("name") or summary.get("suite_name") or ""
        scenario = status.get("scenario_name") or summary.get("scenario_name") or ""
        state = status.get("state", "")
        label, color = STATE_LABELS.get(state, (state.replace("SCENARIO_STATE_", "") or "-", C_MUTED))
        if suite:
            dpg.set_value("st_current", f"지금 열린 시나리오: {suite} / {scenario or '-'} · {label}")
        else:
            dpg.set_value("st_current", "열린 Suite 가 없습니다. 아래에서 Suite 를 여세요.")
        dpg.configure_item("btn_enter", enabled=bool(suite))
        if suite and suite != self.suite_key:
            self._enter_suite(suite)
        dpg.configure_item("grp_not_connected", show=False)
        dpg.configure_item("grp_connected", show=True)
        dpg.set_value("tb_conn", f"{dpg.get_value('in_host')}:{dpg.get_value('in_port')}")
        dpg.set_value("tb_scenario", f"{suite or '-'} / {scenario or '-'}")
        mode = {"SCENARIO_MODE_EDIT": "편집 모드", "SCENARIO_MODE_PLAY": "재생 모드"}.get(status.get("mode", ""), "")
        dpg.set_value("tb_state", f"{mode} · {label}" if mode else label)
        dpg.configure_item("tb_state", color=color)
        dpg.configure_item("tb_dot", color=color)
        cur_mode = status.get("mode", "")
        if cur_mode != getattr(self, "_mode_shown", None):
            self._mode_shown = cur_mode
            dpg.bind_item_theme("tb_mode_edit", "th_selected" if cur_mode == "SCENARIO_MODE_EDIT" else 0)
            dpg.bind_item_theme("tb_mode_play", "th_selected" if cur_mode == "SCENARIO_MODE_PLAY" else 0)
        playing = state == "SCENARIO_STATE_PLAYING"
        dpg.configure_item("tb_play", label="||" if playing else "▶")
        dpg.bind_item_theme("tb_play", 0 if playing else "th_play_icon")
        self.send_area.place.on_status(status)
        self.examples_area.on_status(status)
        self.replay_area.on_status(status)
        dpg.set_value("tb_time", self._time_text(tm, self._smoothed_fps(tm)))
        self.stepper.on_status(status, tm)
        self._show_stepper()

    def _smoothed_fps(self, tm: Dict[str, Any]) -> Optional[float]:
        # measured_fps covers only the last frame and jumps between polls; show the mean of the last
        # FPS_SAMPLES polls instead
        fps = (tm.get("state") or {}).get("measured_fps")
        samples = self.__dict__.setdefault("_fps_samples", deque(maxlen=FPS_SAMPLES))
        if not fps:
            samples.clear()
            return None
        samples.append(float(fps))
        return sum(samples) / len(samples)

    @staticmethod
    def _time_text(tm: Dict[str, Any], fps: Optional[float] = None) -> str:
        config, st = tm.get("config") or {}, tm.get("state") or {}
        mode = config.get("mode", "")
        if mode == "TIME_MODE_FIXED":
            text = f"Fixed {config.get('target_fps', '?')} Hz"
        elif mode == "TIME_MODE_VARIABLE":
            text = "Variable"
        else:
            return ""
        # Measured FPS next to the mode: sensors are made once per rendered frame, so a stream below its
        # target rate while FPS is low is the simulator's pace, not the receiver
        rtf = st.get("measured_rtf")
        if fps:
            text += f" · {float(fps):.0f} FPS"
        return text + (f" · RTF {float(rtf):.2f}" if rtf is not None else "")

    def _on_lost(self, exc: Exception) -> None:
        log_store.error("연결", f"시뮬레이터 응답 없음: {exc}")
        dpg.configure_item("tb_dot", color=C_FAIL)
        self._disconnect()

    # ---- playback -----------------------------------------------------------

    def _control(self, action: str) -> None:
        def run() -> None:
            if action == "SCENARIO_ACTION_START":
                if self.status.get("state") == "SCENARIO_STATE_PAUSED":
                    self.link.call("ControlScenario", action="SCENARIO_ACTION_RESUME")
                    return
                if self.status.get("mode") != "SCENARIO_MODE_PLAY":
                    self.link.call("SetScenarioMode", mode="SCENARIO_MODE_PLAY")
            self.link.call("ControlScenario", action=action)
        _run_async(run, lambda _r: log_store.info("재생", action.replace("SCENARIO_ACTION_", "")),
                   lambda e: log_store.error("재생", f"{action} 실패: {e}"))

    @staticmethod
    def _item_name(item: Any) -> str:
        try:
            return (dpg.get_item_alias(item) or str(item)) if isinstance(item, int) else str(item)
        except Exception:
            return str(item)

    def _run_callbacks(self, jobs: Any) -> None:
        """dpg.run_callbacks with a trace line per callback (sender, time taken)."""
        if not jobs:
            return
        import inspect
        for job in jobs:
            if job[0] is None:
                continue
            t0 = time.perf_counter()
            n = len(inspect.signature(job[0]).parameters)
            job[0](*[job[i + 1] for i in range(n)])
            diag.write(f"callback {self._item_name(job[1])} {(time.perf_counter() - t0) * 1000:.0f}ms")

    def _trace_mouse(self) -> None:
        """A trace line per left press: where, and which window DearPyGui calls active. Presses with no
        callback after them, in a freeze, show up as presses without callback lines."""
        down = dpg.is_mouse_button_down(dpg.mvMouseButton_Left)
        if down and not getattr(self, "_trace_down", False):
            x, y = dpg.get_mouse_pos(local=False)
            try:
                win = self._item_name(dpg.get_active_window())
            except Exception:
                win = "?"
            diag.write(f"press ({x:.0f},{y:.0f}) active={win} frame={dpg.get_frame_count()}")
        self._trace_down = down

    def _set_mode(self, mode: str) -> None:
        if self.status.get("mode") == mode:
            return
        word = "편집" if mode == "SCENARIO_MODE_EDIT" else "재생"
        _run_async(lambda: self.link.call("SetScenarioMode", mode=mode),
                   lambda _r: log_store.info("재생", f"{word} 모드로 전환"),
                   lambda e: log_store.error("재생", f"{word} 모드 전환 실패: {e}"))

    def _show_stepper(self) -> None:
        st = self.stepper
        dpg.configure_item("tb_step", show=st.client_stepping)
        label = "· 스텝 SimControl" if st.enabled else "· 스텝 대기"
        if dpg.get_value("tb_step") != label:
            dpg.set_value("tb_step", label)
            dpg.configure_item("tb_step", color=C_PASS if st.enabled else C_MUTED)

    def _tick_rec_button(self) -> None:
        rec = self.recorder.recording
        label = f"● {int(self.recorder.elapsed()) // 60}:{int(self.recorder.elapsed()) % 60:02d}" if rec else "●"
        if label != dpg.get_item_label("tb_rec"):
            dpg.configure_item("tb_rec", label=label)
        if rec != getattr(self, "_rec_shown", None):
            self._rec_shown = rec
            dpg.bind_item_theme("tb_rec", "th_danger" if rec else "th_rec_icon")
            dpg.configure_item("tb_rec", width=80 if rec else 40)

    def _to_replay_tracks(self, pairs: list) -> None:
        self.replay_area.load_tracks(pairs)
        self._select_area("replay")

    def _play_pause(self) -> None:
        # START also resumes a paused run (see _control)
        playing = self.status.get("state") == "SCENARIO_STATE_PLAYING"
        self._control("SCENARIO_ACTION_PAUSE" if playing else "SCENARIO_ACTION_START")

    # ---- areas --------------------------------------------------------------

    def _select_area(self, key: str) -> None:
        self.area = key
        if key == "send" and self.link.connected and not self.send_area.targets:
            self.send_area.refresh()
        self.examples_area.show(key == "examples")
        self.replay_area.show(key == "replay")
        for k, _l, _d in AREAS:
            dpg.configure_item(f"area_{k}", show=(k == key))
            dpg.bind_item_theme(f"nav_{k}", "th_selected" if k == key else 0)

    # ---- saved state (user_state) -------------------------------------------

    def _restore_global(self) -> None:
        g = user_state.get
        dpg.set_value("in_host", g("host", DEFAULT_HOST))
        dpg.set_value("in_port", int(g("port", DEFAULT_PORT)))
        dpg.set_value("in_suite", g("suite", ""))
        dpg.configure_item("in_recent", items=g("recent_suites", []))
        if g("drawer_open", True) != self.drawer_open:
            self._toggle_drawer()
        dpg.set_value("log_level", g("log_level", "ALL"))
        dpg.set_value("log_search", g("log_search", ""))
        self._set_log_filter(level=dpg.get_value("log_level"), text=dpg.get_value("log_search"))
        user_state.apply_widgets(g("widgets", {}))
        self.send_area._set_tab(g("send_tab", "veh"))
        self.examples_area._set_tab(g("examples_tab", "pf"))
        self.automation_area.restore_state(g("automation", {}))
        self._select_area(g("area", "view"))

    def _enter_suite(self, key: str) -> None:
        """Another suite is open: its own views and object picks, or the defaults when it has none."""
        self._capture_state()  # the old suite's, before they are replaced
        self.suite_key = key
        per = (user_state.get("suites", {}) or {}).get(key, {})
        self.view_area.restore_state(per.get("view"))
        self.send_area.shutdown()
        self.send_area.targets, self.send_area.target = [], None
        dpg.delete_item("sa_targets", children_only=True)
        dpg.configure_item("sa_form_body", show=False)
        dpg.configure_item("sa_fb_card", show=False)
        self.send_area.pending_target = per.get("send_target", "")
        if self.area == "send" and self.link.connected:
            self.send_area.refresh()
        self.examples_area.vehicles = []
        # A suite without saved picks starts empty; the object lists pick their first entry
        picks = {t: "" for t in user_state.SUITE_WIDGET_TAGS}
        picks.update(per.get("widgets", {}))
        user_state.apply_widgets(picks, switches=())

    def _capture_state(self) -> None:
        values: Dict[str, Any] = {
            "host": dpg.get_value("in_host").strip(), "port": int(dpg.get_value("in_port")),
            "suite": dpg.get_value("in_suite").strip(), "area": self.area, "drawer_open": self.drawer_open,
            "log_level": dpg.get_value("log_level"), "log_search": dpg.get_value("log_search"),
            "send_tab": self.send_area.tab, "examples_tab": self.examples_area.tab,
            "automation": self.automation_area.export_state(),
            "widgets": user_state.capture_widgets(),
            "window": {"w": dpg.get_viewport_width(), "h": dpg.get_viewport_height(),
                       "pos": list(dpg.get_viewport_pos())},
        }
        # A suite's part only once its saved views are back, so a half-restored state is not written
        if self.suite_key and self.view_area._pending_state is None:
            suites = dict(user_state.get("suites", {}) or {})
            target = self.send_area.target
            suites[self.suite_key] = {
                "view": self.view_area.export_state(),
                "send_target": target.name if target is not None else self.send_area.pending_target,
                "widgets": user_state.capture_widgets(user_state.SUITE_WIDGET_TAGS, ()),
            }
            values["suites"] = suites
        user_state.update(values)

    def _reset_saved_state(self) -> None:
        user_state.reset()
        self._reset_done = True
        log_store.info("설정", "저장된 화면 설정을 지웠습니다. 다음 실행부터 기본값으로 시작합니다.")

    # ---- log drawer ---------------------------------------------------------

    def _matches(self, e: log_store.LogEntry) -> bool:
        if self.log_filter_level != "ALL" and e.level != self.log_filter_level:
            return False
        needle = self.log_filter_text.lower()
        return not needle or needle in e.text.lower() or needle in e.source.lower()

    def _add_log_row(self, e: log_store.LogEntry) -> None:
        color = LEVEL_COLORS.get(e.level, C_MUTED)
        # Explicit parents: see view_area._fill_sources (callbacks run on another thread)
        row = dpg.add_table_row(parent="log_table")
        stamp = dpg.add_text(e.stamp, color=C_FAINT, parent=row)
        if self.mono_font:
            dpg.bind_item_font(stamp, self.mono_font)
        dpg.add_text(e.level, color=color, parent=row)
        dpg.add_text(e.source, color=C_MUTED, parent=row)
        dpg.add_text(e.text, color=C_TEXT if e.level == "INFO" else color, parent=row)
        rows = dpg.get_item_children("log_table", 1) or []
        for row in rows[:max(0, len(rows) - LOG_ROWS_MAX)]:
            dpg.delete_item(row)

    def _pump_log(self) -> None:
        new = log_store.since(self.log_seq)
        if not new:
            return
        self.log_seq = new[-1].seq
        for e in new:
            if self._matches(e):
                self._add_log_row(e)
        if self.log_follow:
            dpg.set_y_scroll("log_table", -1.0)

    def _set_log_filter(self, level: Optional[str] = None, text: Optional[str] = None) -> None:
        if level is not None:
            self.log_filter_level = level
        if text is not None:
            self.log_filter_text = text
        dpg.delete_item("log_table", children_only=True, slot=1)
        entries, _ = log_store.snapshot()
        for e in [x for x in entries if self._matches(x)][-LOG_ROWS_MAX:]:
            self._add_log_row(e)

    def _open_log_folder(self) -> None:
        # Each run appends to its own file there (log_store); clearing the drawer leaves the file whole
        folder = log_store.LOG_DIR
        folder.mkdir(exist_ok=True)
        try:
            if sys.platform.startswith("win"):
                os.startfile(str(folder))  # noqa: S606 - local folder only
            else:
                subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(folder)])
        except OSError as exc:
            log_store.warn("로그", f"폴더를 열 수 없습니다: {folder} ({exc})")

    def _clear_log(self) -> None:
        log_store.clear()
        dpg.delete_item("log_table", children_only=True, slot=1)

    # ---- run ----------------------------------------------------------------

    def run(self) -> None:
        dpg.create_context()
        # Run widget callbacks on this thread, between frames. DearPyGui otherwise runs them on its own
        # thread, which shares the implicit container stack with this loop: rows built in a callback
        # (the interface list) and rows built here (the log) ended up in each other's tables.
        dpg.configure_app(manual_callback_management=True)
        user_state.load()
        self.build()
        win = user_state.get("window", {}) or {}
        dpg.create_viewport(title=TITLE, width=int(win.get("w", 1440)), height=int(win.get("h", 900)),
                            min_width=960, min_height=640,
                            small_icon=_app_icon_path(), large_icon=_app_icon_path())
        dpg.set_viewport_resize_callback(lambda: self._apply_layout())
        dpg.setup_dearpygui()
        dpg.show_viewport()
        pos = win.get("pos")
        if isinstance(pos, list) and len(pos) == 2 and pos[0] > -100 and pos[1] > -100:
            dpg.set_viewport_pos(pos)
        self._restore_global()
        self._apply_layout()
        log_store.info("앱", "SimControl 시작")
        last_error = ""
        _start_watchdog(self)
        diag.start()
        steps = diag.StepTimer()
        while dpg.is_dearpygui_running():
            self._heartbeat = time.monotonic()
            steps.begin()
            # An exception here used to end the loop and leave a frozen window; report it and keep going.
            try:
                self._trace_mouse()
                self._run_callbacks(dpg.get_callback_queue())
                steps.mark("callbacks")
                ui_queue.drain()
                steps.mark("queue")
                self._pump_log()
                steps.mark("log")
                self.view_area.tick()
                steps.mark("view")
                self.send_area.tick(self.area == "send")
                self.examples_area.tick(self.area == "examples")
                self.replay_area.tick(self.area == "replay")
                self.automation_area.tick(self.area == "automation")
                self.recorder.tick()
                self._tick_rec_button()
                steps.mark("areas")
                if time.monotonic() - self._last_capture > 1.0 and not getattr(self, "_reset_done", False):
                    self._last_capture = time.monotonic()
                    self._capture_state()
                    user_state.tick()
                steps.mark("state")
            except Exception:
                text = traceback.format_exc()
                if text != last_error:
                    last_error = text
                    print(text, file=sys.stderr)
                    log_store.error("앱", text.strip().splitlines()[-1])
                    _write_error_log(text)
            dpg.render_dearpygui_frame()
            steps.mark("render")
            steps.report()
        if not getattr(self, "_reset_done", False):
            self._capture_state()
            user_state.save()
        self._poll_stop.set()
        self.view_area.stop_all()
        self.send_area.shutdown()
        self.examples_area.shutdown()
        self.replay_area.shutdown()
        self.recorder.stop()
        self.stepper.shutdown()
        self.link.close()
        dpg.destroy_context()


def _app_icon_path() -> str:
    """Window/taskbar icon: the console logo, converted to ICO when missing or older than the PNG."""
    src = _ASSET_DIR / "Logo_SIM_V2_1_Console_80X80.PNG"
    ico = _ASSET_DIR / "logo_console.ico"
    if src.exists() and (not ico.exists() or ico.stat().st_mtime < src.stat().st_mtime):
        try:
            from PIL import Image
            Image.open(src).save(ico, format="ICO", sizes=[(16, 16), (32, 32), (48, 48), (64, 64)])
        except Exception:
            pass
    return str(ico) if ico.exists() else ""


def main() -> None:
    SimControlApp().run()
