"""Automation Test tab: runs automation/run_all.py (pytest suites against the simulator) and shows the results.

Every area of automation/suites can run on its own, or all of them at once (the quick profile). The run is
a separate process, so a stuck test never freezes the app and 중지 can end it. Results come from pytest's
verbose lines as they print; the HTML report of the run opens from here.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional

import dearpygui.dearpygui as dpg

from simcontrol_app import log_store
from utils import ui_queue

C_TEXT = (231, 232, 238)
C_MUTED = (160, 162, 175)
C_FAINT = (120, 122, 135)
C_PASS = (80, 200, 120)
C_FAIL = (235, 90, 90)
C_WARN = (240, 170, 60)

# SIMCONTROL_AUTOMATION_DIR points the tab at another test folder, e.g. tests/fixtures/automation_demo
# (fake areas with failures that need no simulator) to try the result views
AUTOMATION_DIR = Path(os.environ.get("SIMCONTROL_AUTOMATION_DIR")
                      or Path(__file__).resolve().parents[2] / "automation").resolve()
SWEEP = "sweep"
LOG_LINES = 20_000          # whole run kept for the log view and its search
LOG_REFRESH_SEC = 0.5
# The node id pytest -v writes before a test runs (its outcome follows on the same line when it ends)
# A test's node id starts its line; the test's own prints (call logs) can follow on that line and on
# later lines, and the outcome with the percentage ends the last one.
RUNNING_RE = re.compile(r"^suites/([^/]+)/(\S+?)::([^\s\[]+(?:\[[^\]]*\])?)")
OUTCOME_RE = re.compile(r"(?:^|\s)(PASSED|FAILED|SKIPPED|ERROR|XFAIL|XPASS)(?:\s+\(.*\))?(?:\s*\[\s*\d+%\])?\s*$")
# automation/common/report_plugin.py drops pytest's PASSED and prints one block per test after it ran:
#   ✔ PASS   catalog › test_lists_models        0.02s   (then the calls of the test)
BLOCK_RE = re.compile(r"^\S*\s*(PASS|FAIL|ERROR|SKIP)\s+(\S+) › (.+?)\s+\d+(?:\.\d+)?s\s*$")
# Glyphs the UI font lacks (they showed as "?"), swapped for ones it has
GLYPHS = str.maketrans({"─": "-", "✔": "✓", "✘": "✗"})
C_ACCENT = (95, 155, 255)
ROW_RUN = (40, 60, 100)
ROW_HOVER = (50, 56, 72)
FAIL_LOG_H = 300


@dataclass
class Area:
    key: str                 # folder under suites/
    label: str
    count: int
    passed: int = 0
    failed: int = 0
    skipped: int = 0
    seconds: float = 0.0
    state: str = ""          # "", 대기, 실행 중, 완료, 중지
    failures: List[str] = field(default_factory=list)


def load_areas(root: Path = AUTOMATION_DIR) -> List[Area]:
    """Areas from suites/ with labels and counts from TESTS.md (made by gen_test_list.py)."""
    labels: Dict[str, tuple] = {}
    tests_md = root / "TESTS.md"
    if tests_md.exists():
        for line in tests_md.read_text(encoding="utf-8").splitlines():
            m = re.match(r"\|\s*\[(.+?)\]\(#area-[^)]+\)\s*\|\s*`suites/([^/`]+)/`\s*\|\s*(\d+)", line)
            if m:
                labels[m.group(2)] = (m.group(1), int(m.group(3)))
    out = []
    suites = root / "suites"
    for d in sorted(p for p in suites.iterdir() if p.is_dir() and not p.name.startswith("__")) if suites.exists() else []:
        label, count = labels.get(d.name, (d.name, 0))
        if not count:
            count = sum(f.read_text(encoding="utf-8", errors="ignore").count("\ndef test_")
                        for f in d.glob("test_*.py"))
        out.append(Area(d.name, label, count))
    # Sweeps take hours: last, and not in 전체 실행
    out.sort(key=lambda a: a.key == SWEEP)
    return out


class AutomationTestTab:
    def __init__(self, get_target: Callable[[], tuple]) -> None:
        self._get_target = get_target   # -> (host, port) of the connected simulator
        self.areas = load_areas()
        self._proc: Optional[subprocess.Popen] = None
        self._results_dir: Optional[Path] = None
        self._log: List[str] = []
        self._started = 0.0
        self._running_keys: List[str] = []
        self._stopped = False
        self._abort = ""         # pytest's "! ... !" line when the run could not start (no simulator, ...)
        self._total = 0          # pytest's "collected N items"
        self._outputs: Dict[str, List[str]] = {}   # "area/file::test" -> what the test printed
        self._reasons: Dict[str, str] = {}         # failed test -> one-line reason (junit.xml)
        self._cur_id = ""
        self._counted: set = set()
        self._last_id = ""
        self._detail_key = ""    # area whose failures are open under its row
        self._open_fail = ""     # failure whose log is open under it
        self._fail_log_h = 0
        self.split = 0.6         # share of the list in the space under the progress bar (drag the bar)
        self._current = ""       # test running now

    # ---- build ----------------------------------------------------------------

    def build(self, parent) -> None:
        with dpg.group(parent=parent, tag="at_body", show=False):
            with dpg.group(horizontal=True):
                dpg.add_button(tag="at_btn_all", label="▶ 전체 실행", width=140, height=34,
                               callback=lambda: self.run([a.key for a in self.areas if a.key != SWEEP]))
                dpg.bind_item_theme("at_btn_all", "th_primary")
                dpg.add_button(label="선택 실행", height=34, callback=self._run_selected)
                dpg.add_button(tag="at_btn_stop", label="중지", height=34, enabled=False, callback=self.stop)
                dpg.add_spacer(width=16)
                dpg.add_checkbox(tag="at_keep_open", label="지금 열린 Suite 로 실행 (--keep-open)")
                dpg.add_spacer(width=16)
                dpg.add_button(tag="at_btn_report", label="리포트 열기", enabled=False, callback=self._open_report)
                dpg.add_button(tag="at_btn_folder", label="결과 폴더", enabled=False, callback=self._open_folder)
            dpg.add_text("테스트는 시뮬레이터 상태를 바꿉니다: 테스트용 Suite 를 열고(지금 Suite 는 닫힘), 시간 모드·"
                         "편집/재생을 바꾸며, 맵 열기 테스트는 맵도 바꿉니다. 바꾼 모드는 끝날 때 되돌립니다.",
                         color=C_WARN, wrap=0)
            dpg.add_text("", tag="at_summary", color=C_TEXT)
            dpg.add_progress_bar(tag="at_progress", default_value=0.0, width=-1, overlay="")
            # The bar's own overlay follows the fill; this count stays centred (placed in tick)
            dpg.add_text("", tag="at_progress_text", color=C_TEXT, pos=(0, 0))
            dpg.add_text("", tag="at_current", color=C_ACCENT)
            # One small table per row with the same column weights, so the columns line up and a
            # full-width block (failures, then a failure's log) can sit right under its area's row
            self._row_table("at_head", header=True)
            with dpg.child_window(tag="at_list", height=300, border=False):
                for a in self.areas:
                    with dpg.table_row(parent=self._row_table(f"at_row_{a.key}")):
                        dpg.add_checkbox(tag=f"at_chk_{a.key}", default_value=a.key != SWEEP)
                        # Plain text: the whole row is the click target and gets one hover highlight (tick)
                        dpg.add_text(a.label + ("  (전수 조사 · 오래 걸림)" if a.key == SWEEP else ""),
                                     tag=f"at_name_{a.key}")
                        dpg.add_text(a.key, color=C_FAINT)
                        dpg.add_text(str(a.count), tag=f"at_count_{a.key}", color=C_MUTED)
                        dpg.add_text("", tag=f"at_state_{a.key}")
                        with dpg.group(horizontal=True, horizontal_spacing=0):
                            # Each count in its own colour: passes green, failures red, skips grey
                            dpg.add_text("", tag=f"at_res_p_{a.key}", color=C_PASS)
                            dpg.add_text("", tag=f"at_res_f_{a.key}", color=C_FAIL)
                            dpg.add_text("", tag=f"at_res_s_{a.key}", color=C_MUTED)
                        dpg.add_text("", tag=f"at_time_{a.key}", color=C_MUTED)
                        dpg.add_button(label="실행", tag=f"at_run_{a.key}", width=-1,
                                       callback=lambda s, ap, u: self.run([u]), user_data=a.key)
                    dpg.add_group(tag=f"at_det_{a.key}", indent=36, show=False)
            dpg.add_button(tag="at_split", label="", width=-1, height=6)
            with dpg.tooltip("at_split"):
                dpg.add_text("끌어서 목록·로그 크기 조절")
            with dpg.group(horizontal=True):
                dpg.add_text("실행 로그", color=C_MUTED)
                dpg.add_input_text(tag="at_log_search", hint="로그에서 찾기 (맞는 줄만 표시)", width=360,
                                   callback=lambda: self._show_log())
                dpg.add_text("", tag="at_log_note", color=C_FAINT)
            dpg.add_input_text(tag="at_log", multiline=True, readonly=True, width=-1, height=320)

    COLUMNS = (("", 0), ("영역", 4.0), ("폴더", 1.6), ("테스트", 0.7), ("상태", 1.3), ("결과", 2.0), ("시간", 0.8),
               ("", 0))

    def _row_table(self, tag: str, header: bool = False) -> str:
        with dpg.table(tag=tag, header_row=header, policy=dpg.mvTable_SizingStretchProp,
                       row_background=False):
            for i, (label, weight) in enumerate(self.COLUMNS):
                if weight:
                    dpg.add_table_column(label=label, init_width_or_weight=weight)
                else:
                    dpg.add_table_column(label=label, width_fixed=True, init_width_or_weight=28 if i == 0 else 70)
        return tag


    def _row_at_mouse(self) -> str:
        """Area whose row is under the mouse (tables report no row rect: the row's cells tell)."""
        if not dpg.is_item_shown("at_body") or not dpg.is_item_hovered("at_list"):
            return ""
        mx, my = dpg.get_mouse_pos(local=False)
        for a in self.areas:
            chk, run = f"at_chk_{a.key}", f"at_run_{a.key}"
            y0, y1 = dpg.get_item_rect_min(run)[1], dpg.get_item_rect_max(run)[1]
            x0, x1 = dpg.get_item_rect_min(chk)[0], dpg.get_item_rect_max(run)[0]
            if y0 - 3 <= my <= y1 + 3 and x0 <= mx <= x1:
                return a.key
        return ""

    def _row_bg(self, a: Area, hovered: bool) -> None:
        if a.state == "실행 중":
            dpg.highlight_table_row(f"at_row_{a.key}", 0, ROW_RUN)
        elif hovered:
            dpg.highlight_table_row(f"at_row_{a.key}", 0, ROW_HOVER)
        else:
            dpg.unhighlight_table_row(f"at_row_{a.key}", 0)

    def _row_click(self) -> None:
        """Hover highlight on the whole row, and a click anywhere on it (but its checkbox and 실행) opens it."""
        key = self._row_at_mouse()
        if key != getattr(self, "_hover_key", ""):
            old = getattr(self, "_hover_key", "")
            self._hover_key = key
            for a in self.areas:
                if a.key in (old, key):
                    self._row_bg(a, hovered=a.key == key)
        down = dpg.is_mouse_button_down(dpg.mvMouseButton_Left)
        pressed = down and not getattr(self, "_mouse_was_down", False)
        self._mouse_was_down = down
        if pressed and key and not any(dpg.is_item_hovered(f"at_{w}_{key}") for w in ("chk", "run")):
            self._pick_area(key)

    def set_size(self, width: int, height: int) -> None:
        self._height = height
        self._relayout()

    def _relayout(self) -> None:
        """List and run log share the space under the progress bar by the dragged split."""
        height = getattr(self, "_height", 0)
        if not height or not dpg.does_item_exist("at_list"):
            return
        # Where the list starts as drawn (the warning can wrap), minus the drag bar and log header below
        top = dpg.get_item_state("at_list").get("pos", [0, 0])[1] if dpg.is_item_shown("at_body") else 0
        self._top = top or getattr(self, "_top", 0) or 260
        room = max(240, height - self._top - 64)
        list_h = int(room * self.split)
        dpg.configure_item("at_list", height=list_h)
        dpg.configure_item("at_log", height=room - list_h)

    def tick(self) -> None:
        self._row_click()
        # Re-fit when the list's top moves (first frame, warning wraps on resize)
        top = dpg.get_item_state("at_list").get("pos", [0, 0])[1] if dpg.is_item_shown("at_body") else 0
        if top and top != getattr(self, "_top", 0):
            self._relayout()
        if dpg.is_item_shown("at_body"):
            x0, y0 = dpg.get_item_pos("at_progress")
            # A progress bar reports no rect: it spans the full width like the drag bar below
            w = dpg.get_item_rect_size("at_split")[0]
            h = dpg.get_item_configuration("at_progress")["height"] or 0
            h = h if h > 0 else 24
            tw, th = dpg.get_text_size(dpg.get_value("at_progress_text") or " ") or (0, 0)
            dpg.set_item_pos("at_progress_text", (int(x0 + (w - tw) / 2), int(y0 + (h - th) / 2)))
        # The bar's own press is not reliable in the main loop: track the mouse instead
        down = dpg.is_mouse_button_down(dpg.mvMouseButton_Left)
        if down and not getattr(self, "_dragging", False) and dpg.is_item_hovered("at_split"):
            self._dragging = True
            self._drag_from = (dpg.get_mouse_pos(local=False)[1], self.split)
        elif not down:
            self._dragging = False
        if getattr(self, "_dragging", False):
            room = max(240, getattr(self, "_height", 0) - getattr(self, "_top", 260) - 64)
            y0, split0 = self._drag_from
            split = min(0.85, max(0.15, split0 + (dpg.get_mouse_pos(local=False)[1] - y0) / room))
            if abs(split - self.split) > 0.002:
                self.split = split
                self._relayout()

    def _collect_counts(self) -> None:
        """Real test counts per area: TESTS.md counts functions, but parametrized ones run once per case."""
        try:
            out = subprocess.run([sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider",
                                  "suites"], cwd=str(AUTOMATION_DIR), capture_output=True, timeout=60,
                                 env=dict(os.environ, PYTHONIOENCODING="utf-8")).stdout.decode("utf-8", "replace")
        except (OSError, subprocess.SubprocessError):
            return
        counts: Dict[str, int] = {}
        for line in out.splitlines():
            m = re.match(r"suites/([^/]+)/\S+::", line)
            if m:
                counts[m.group(1)] = counts.get(m.group(1), 0) + 1
        if counts:
            ui_queue.post(lambda: self._set_counts(counts))

    def _set_counts(self, counts: Dict[str, int]) -> None:
        for a in self.areas:
            if a.key in counts:
                a.count = counts[a.key]
                dpg.set_value(f"at_count_{a.key}", str(a.count))
                self._paint(a)

    def show(self, visible: bool) -> None:
        dpg.configure_item("at_body", show=visible)
        if visible and not getattr(self, "_counted_once", False):
            self._counted_once = True
            threading.Thread(target=self._collect_counts, daemon=True).start()

    # ---- run ------------------------------------------------------------------

    def _run_selected(self) -> None:
        keys = [a.key for a in self.areas if dpg.get_value(f"at_chk_{a.key}")]
        if keys:
            self.run(keys)

    def run(self, keys: List[str]) -> None:
        if self._proc is not None:
            return
        host, port = self._get_target()
        sweep = keys == [SWEEP]
        keys = [k for k in keys if k != SWEEP] or keys
        args = [sys.executable, "-u", str(AUTOMATION_DIR / "run_all.py"), SWEEP if sweep else "quick"]
        args += [f"suites/{k}" for k in keys]
        args += ["-v", "--host", str(host), "--port", str(port)]
        if dpg.get_value("at_keep_open"):
            args.append("--keep-open")
        for a in self.areas:
            if a.key in keys:
                a.passed = a.failed = a.skipped = 0
                a.seconds, a.state, a.failures = 0.0, "대기", []
        self._running_keys = keys
        self._stopped, self._abort = False, ""
        self._total, self._current = 0, ""
        self._cur_key = self._cur_test = ""
        self._cur_id = ""
        self._outputs = {}
        self._reasons = {}
        self._counted = set()
        self._last_id = ""
        for a in self.areas:
            self._paint(a)
        self._log = [" ".join(args[1:])]
        self._results_dir = None
        self._started = time.time()
        env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
        try:
            self._proc = subprocess.Popen(args, cwd=str(AUTOMATION_DIR), stdout=subprocess.PIPE,
                                          stderr=subprocess.STDOUT, env=env, bufsize=0)
        except OSError as e:
            log_store.error("Automation Test", f"실행 실패: {e}")
            return
        log_store.info("Automation Test", f"시작: {', '.join(keys)} · {host}:{port}")
        self._set_running(True)
        threading.Thread(target=self._read, args=(self._proc,), daemon=True).start()

    def stop(self) -> None:
        if self._proc is not None:
            self._stopped = True
            self._proc.terminate()
            self._log.append("— 중지 —")

    def _read(self, proc: subprocess.Popen) -> None:
        """Reads raw chunks, not lines: the node id of the running test arrives before its line ends."""
        import codecs
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        fd = proc.stdout.fileno()
        buf, last = "", time.time()
        while True:
            chunk = os.read(fd, 4096)
            if not chunk:
                break
            buf += decoder.decode(chunk).replace("\r\n", "\n")
            *lines, buf = buf.split("\n")
            for line in lines:
                now = time.time()
                ui_queue.post(lambda l=line.rstrip(), dt=now - last: self._on_line(l, dt))
                last = now
            if buf:
                m = RUNNING_RE.match(buf)
                if m:
                    ui_queue.post(lambda k=m.group(1), t=m.group(3): self._on_running(k, t))
        code = proc.wait()
        ui_queue.post(lambda: self._finish(code))

    def _on_running(self, key: str, test: str) -> None:
        area = next((a for a in self.areas if a.key == key), None)
        if area is None:
            return
        if getattr(self, "_cur_key", "") == key and getattr(self, "_cur_test", "") == test:
            return  # the same test seen again (chunk, then its whole line)
        self._cur_key, self._cur_test, self._cur_started = key, test, time.time()
        for a in self.areas:
            if a.state == "실행 중" and a is not area:
                a.state = "완료"
                self._paint(a)
        area.state = "실행 중"
        self._current = f"{area.label}  ›  {test}"
        self._paint(area)
        self._paint_summary()

    def _on_line(self, line: str, dt: float) -> None:
        line = line.translate(GLYPHS)
        self._log.append(line)
        del self._log[:-LOG_LINES]
        if line.startswith("! ") and line.endswith(" !"):
            self._abort = line.strip("! ").strip()
        m_col = re.search(r"collected (\d+) items?", line)
        if m_col:
            self._total = int(m_col.group(1))
        if line.startswith("results: "):
            self._results_dir = Path(line[len("results: "):].strip())
        m = RUNNING_RE.match(line)
        started = bool(m)
        if m:
            self._on_running(m.group(1), m.group(3))
            self._cur_file = m.group(2)
            self._cur_id = self._last_id = f"{m.group(1)}/{m.group(2)}::{m.group(3)}"
            self._outputs.setdefault(self._cur_id, []).append(line)
        m = OUTCOME_RE.search(line)
        block = BLOCK_RE.match(line)
        area = next((a for a in self.areas if a.key == getattr(self, "_cur_key", "")), None)
        tid = self._cur_id or getattr(self, "_last_id", "")
        if block and area is not None and tid and tid not in self._counted:
            # The block follows the test: keep its lines with the test that just ran
            m = block
            self._cur_id = tid
        if m and area is not None and tid and tid not in self._counted:
            self._counted.add(tid)
            outcome = {"PASS": "PASSED", "FAIL": "FAILED", "SKIP": "SKIPPED"}.get(m.group(1), m.group(1))
            area.seconds += time.time() - getattr(self, "_cur_started", time.time())
            if outcome in ("PASSED", "XPASS", "XFAIL"):
                area.passed += 1
            elif outcome == "SKIPPED":
                area.skipped += 1
            else:
                area.failed += 1
                area.failures.append(tid)
            self._outputs.setdefault(tid, []).append(line)
            self._last_id = tid
            if not block:
                self._cur_id = ""
            self._paint(area)
            if self._detail_key == area.key:
                self._fill_detail()
        if self._cur_id and not m and not started:
            self._outputs.setdefault(self._cur_id, []).append(line)
        # Rewriting a long log on every line would stall the UI
        if time.time() - getattr(self, "_log_shown", 0.0) > LOG_REFRESH_SEC:
            self._show_log()
        self._paint_summary()

    def _finish(self, code: int) -> None:
        stopped = self._stopped
        self._proc = None
        for a in self.areas:
            if a.key in self._running_keys:
                if a.state == "실행 중" or (a.state == "대기" and (a.passed or a.failed or a.skipped)):
                    a.state = "중지" if stopped else "완료"
                elif a.state == "대기":
                    a.state = "중지" if stopped else ("실행 안 됨" if self._abort or code not in (0, 1) else "완료")
                self._paint(a)
        self._set_running(False)
        self._current = ""
        self._read_junit()
        self._show_log()
        if self._detail_key:
            self._fill_detail()
        self._paint_summary(final=True)
        if self._abort:
            dpg.set_value("at_summary", f"실행 안 됨: {self._abort}")
            dpg.configure_item("at_summary", color=C_FAIL)
        total_fail = sum(a.failed for a in self.areas if a.key in self._running_keys)
        (log_store.info if total_fail == 0 and not stopped else log_store.warn)(
            "Automation Test", dpg.get_value("at_summary"))

    # ---- view -----------------------------------------------------------------

    def _paint(self, a: Area) -> None:
        done = a.passed + a.failed + a.skipped
        total = max(a.count, done + (1 if a.state == "실행 중" else 0))  # parametrize can run more than counted
        state = {"대기": ("대기", C_FAINT), "실행 중": (f"▶ 진행 중 {min(done + 1, total)} / {total}", C_ACCENT),
                 "완료": ("✓ 완료" if not a.failed else "✗ 완료", C_PASS if not a.failed else C_FAIL),
                 "중지": (f"중지 ({done} / {total})", C_WARN), "실행 안 됨": ("실행 안 됨", C_FAIL)}.get(
            a.state, ("", C_MUTED))
        dpg.set_value(f"at_state_{a.key}", state[0])
        dpg.configure_item(f"at_state_{a.key}", color=state[1])
        sep = ""
        for tag, n, word in (("p", a.passed, "통과"), ("f", a.failed, "실패"), ("s", a.skipped, "건너뜀")):
            dpg.set_value(f"at_res_{tag}_{a.key}", f"{sep}{word} {n}" if n else "")
            sep = " · " if n or sep else ""
        dpg.set_value(f"at_time_{a.key}", f"{a.seconds:.0f} s" if a.seconds else "")
        self._row_bg(a, hovered=getattr(self, "_hover_key", "") == a.key)

    def _paint_summary(self, final: bool = False) -> None:
        run = [a for a in self.areas if a.key in self._running_keys]
        p, f, sk = (sum(a.passed for a in run), sum(a.failed for a in run), sum(a.skipped for a in run))
        done = p + f + sk
        total = self._total or sum(a.count for a in run)
        elapsed = time.time() - self._started if self._started else 0
        clock = f"{int(elapsed) // 60}:{int(elapsed) % 60:02d}"
        areas_done = sum(1 for a in run if a.state == "완료")
        if final:
            head = f"결과: 통과 {p} · 실패 {f} · 건너뜀 {sk}  ({done} / {total}) · {clock}"
        else:
            head = (f"전체 {min(done + 1, total)} / {total} 진행 중 · 영역 {areas_done} / {len(run)} 완료 · "
                    f"통과 {p} · 실패 {f} · 건너뜀 {sk} · 경과 {clock}")
        dpg.set_value("at_summary", head)
        dpg.configure_item("at_summary", color=C_FAIL if f else (C_PASS if final else C_TEXT))
        dpg.set_value("at_progress", done / total if total else 0.0)
        dpg.set_value("at_progress_text", f"{done} / {total}")
        dpg.set_value("at_current", "" if final else (f"지금: {self._current}" if self._current else "준비 중…"))

    def _set_running(self, running: bool) -> None:
        dpg.configure_item("at_btn_all", enabled=not running)
        dpg.configure_item("at_btn_stop", enabled=running)
        for a in self.areas:
            dpg.configure_item(f"at_run_{a.key}", enabled=not running)
        has = self._results_dir is not None
        dpg.configure_item("at_btn_report", enabled=has and not running)
        dpg.configure_item("at_btn_folder", enabled=has)

    def _open_report(self) -> None:
        if self._results_dir is not None:
            self._open(self._results_dir / "report.html")

    def _open_folder(self) -> None:
        if self._results_dir is not None:
            self._open(self._results_dir)

    @staticmethod
    def _open(path: Path) -> None:
        if not path.exists():
            log_store.warn("Automation Test", f"없음: {path}")
            return
        if sys.platform.startswith("win"):
            os.startfile(str(path))  # noqa: S606 - local file only
        else:
            subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(path)])

    def shutdown(self) -> None:
        self.stop()

    # ---- failures and log ------------------------------------------------------

    def _pick_area(self, key: str) -> None:
        self._detail_key = "" if self._detail_key == key else key
        self._open_fail = ""
        self._fill_detail()

    def _fill_detail(self) -> None:
        for a in self.areas:
            box = f"at_det_{a.key}"
            dpg.delete_item(box, children_only=True)
            dpg.configure_item(box, show=a.key == self._detail_key)
        area = next((a for a in self.areas if a.key == self._detail_key), None)
        self._fail_log_h = 0
        if area is not None:
            box = f"at_det_{area.key}"
            if not area.failures:
                dpg.add_text("실패 없음" if area.state == "완료" else "실패 없음 (아직 결과 없음)",
                             parent=box, color=C_PASS)
            for tid in area.failures:
                name = tid.split("::", 1)[-1]
                reason = self._reasons.get(tid, "")
                is_open = tid == self._open_fail
                # Title line (name and reason) in red; the log under it stays white
                item = dpg.add_selectable(label=f"{'▼' if is_open else '▶'} ✗ {name}" + (f"      {reason}" if reason else ""),
                                          parent=box, default_value=is_open,
                                          callback=lambda s, ap, u: self._pick_failure(u), user_data=tid)
                dpg.bind_item_theme(item, self._fail_theme())
                if is_open:
                    lines = self._outputs.get(tid, ["(출력 없음)"])
                    self._fail_log_h = FAIL_LOG_H  # same size for every failure; longer logs scroll
                    dpg.add_input_text(parent=box, default_value="\n".join(lines), multiline=True, readonly=True,
                                       width=-1, height=self._fail_log_h)
            dpg.add_spacer(parent=box, height=4)
        self._relayout()

    def _fail_theme(self) -> int:
        if not dpg.does_item_exist("at_th_fail_name"):
            with dpg.theme(tag="at_th_fail_name"):
                with dpg.theme_component(dpg.mvSelectable):
                    dpg.add_theme_color(dpg.mvThemeCol_Text, C_FAIL)
        return "at_th_fail_name"

    def _pick_failure(self, tid: str) -> None:
        self._open_fail = "" if self._open_fail == tid else tid
        self._fill_detail()

    def _read_junit(self) -> None:
        """Reason and traceback of each failed test from the run's junit.xml (pytest prints them only at the end)."""
        import xml.etree.ElementTree as ET
        path = self._results_dir / "junit.xml" if self._results_dir else None
        if path is None or not path.exists():
            return
        try:
            root = ET.parse(path).getroot()
        except ET.ParseError:
            return
        for case in root.iter("testcase"):
            bad = case.find("failure")
            if bad is None:
                bad = case.find("error")
            if bad is None:
                continue
            parts = (case.get("classname") or "").split(".")   # suites.<area>.<file>
            if len(parts) < 3:
                continue
            tid = f"{parts[1]}/{parts[-1]}.py::{case.get('name')}"
            message = (bad.get("message") or "").strip().splitlines()
            self._reasons[tid] = (message[0] if message else bad.tag)[:160]
            self._outputs.setdefault(tid, []).extend(["", "---- 실패 내용 ----", (bad.text or "").rstrip()])

    def _show_log(self) -> None:
        self._log_shown = time.time()
        word = dpg.get_value("at_log_search").strip().lower()
        if not word:
            dpg.set_value("at_log", "\n".join(self._log))
            dpg.set_value("at_log_note", "")
            return
        hits = [f"{i + 1:>5}  {line}" for i, line in enumerate(self._log) if word in line.lower()]
        dpg.set_value("at_log", "\n".join(hits))
        dpg.set_value("at_log_note", f"{len(hits)}줄 / {len(self._log)}줄")
