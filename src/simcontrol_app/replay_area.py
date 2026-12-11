"""Replay area: play recorded CSV files into the running scenario.

- 제어값 재생 (File Playback): pedals and steering wheel angle over time for one vehicle, sent with
  ManualControl (the vehicle must be EXTERNAL_AD). Either on the time column, or one row per simulation
  step (StepSimulation, needs the FIXED time mode with client stepping), optionally saving each step.
- 궤적 재생 (Transform Playback): poses over time for several vehicles, applied with SetEntityTransform.
"""
from __future__ import annotations

import csv
import io
import threading
import time
from typing import Any, Callable, Dict, List, Optional

import dearpygui.dearpygui as dpg

from simcontrol_app import log_store
from simcontrol_app.widgets import browse_file
from utils import ui_queue

C_TEXT = (231, 232, 238)
C_MUTED = (160, 162, 175)
C_FAINT = (120, 122, 135)
C_PASS = (80, 200, 120)
C_FAIL = (235, 90, 90)
LEFT_W = 420
MAX_GAP_SEC = 0.2       # a gap in the time column longer than this is played as this
DEFAULT_GAP_SEC = 0.02  # rows without a time
MAX_TRACKS = 6
TABS = [("fp", "제어값 재생"), ("tp", "궤적 재생")]


# ---- CSV --------------------------------------------------------------------------------

def _num(row: Dict[str, str], *names: str, default: Optional[float] = None) -> float:
    for name in names:
        value = row.get(name)
        if value is not None and str(value).strip() != "":
            return float(value)
    if default is not None:
        return default
    raise KeyError(f"열 {names[0]} 이 없습니다")


def _row_time(row: Dict[str, str]) -> Optional[float]:
    if str(row.get("Time [sec]", "")).strip():
        return float(row["Time [sec]"])
    if str(row.get("Timestamp", "")).strip():
        return float(row["Timestamp"]) / 1000.0
    if str(row.get("time_stamp.seconds", "")).strip():
        return float(row["time_stamp.seconds"]) + float(row.get("time_stamp.nanos") or 0) / 1e9
    return None


def _read(path: str) -> List[Dict[str, str]]:
    with io.open(path.strip().strip('"'), newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def load_controls(path: str) -> List[Dict[str, Any]]:
    return [{"time": _row_time(r), "throttle": _num(r, "Acc [0~1]", "throttle"),
             "brake": _num(r, "Brk [0~1]", "brake"), "swa": _num(r, "SWA [deg]", "swa", "steer_angle")}
            for r in _read(path)]


def load_poses(path: str) -> List[Dict[str, Any]]:
    out = []
    for r in _read(path):
        out.append({"time": _row_time(r),
                    "location": {"x": _num(r, "location.x", "pos_x", "x"), "y": _num(r, "location.y", "pos_y", "y"),
                                 "z": _num(r, "location.z", "pos_z", "z", default=0.0)},
                    "rotation": {"x": _num(r, "rotation.x", "rot_x", default=0.0),
                                 "y": _num(r, "rotation.y", "rot_y", default=0.0),
                                 "z": _num(r, "rotation.z", "rot_z", "yaw", default=0.0)}})
    return out


def _gap(rows: List[Dict[str, Any]], i: int) -> float:
    a, b = rows[i].get("time"), rows[i + 1].get("time") if i + 1 < len(rows) else None
    if a is None or b is None:
        return DEFAULT_GAP_SEC
    return max(0.0, min(b - a, MAX_GAP_SEC))


# ---- player -----------------------------------------------------------------------------

class Player:
    """Runs `step(i)` for i in range(total) on a thread; `wait(i)` paces the rows."""

    def __init__(self, name: str, total: int, step: Callable[[int], None], wait: Callable[[int], float]) -> None:
        self.name, self.total = name, total
        self._step, self._wait = step, wait
        self._stop = threading.Event()
        self.index = 0
        self.state = "재생 중"
        self.error = ""
        self._thread = threading.Thread(target=self._run, daemon=True, name=f"replay-{name}")

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    @property
    def running(self) -> bool:
        return self._thread.is_alive()

    def _run(self) -> None:
        ui_queue.post(lambda: log_store.info("재현", f"{self.name} 시작 ({self.total}행)"))
        try:
            for i in range(self.total):
                if self._stop.is_set():
                    break
                t0 = time.perf_counter()
                self._step(i)
                self.index = i + 1
                if i + 1 < self.total:
                    left = self._wait(i) - (time.perf_counter() - t0)
                    if left > 0 and self._stop.wait(left):
                        break
            self.state = "정지" if self._stop.is_set() else "완료"
        except Exception as exc:
            text = str(exc)
            if "NOT_RUNNING" in text:
                self.state = "시나리오 정지로 멈춤"
            else:
                if "WRONG_MODE" in text and "ManualControl" in text:
                    text += " · 차량의 Control Source 가 EXTERNAL_AD 여야 합니다"
                elif "WRONG_MODE" in text and "StepSimulation" in text:
                    text += " · 스텝 동기는 시간 모드 FIXED + client stepping 에서만 됩니다 (상단 [설정], 정지 후 변경)"
                self.error, self.state = text, "오류"
        ui_queue.post(lambda: log_store.info("재현", f"{self.name} {self.state} ({self.index}/{self.total})")
                      if not self.error else log_store.error("재현", f"{self.name} 실패: {self.error}"))


# ---- area -------------------------------------------------------------------------------

class ReplayArea:
    def __init__(self, call: Callable[..., Dict[str, Any]], is_connected: Callable[[], bool]) -> None:
        self._call = call
        self._is_connected = is_connected
        self.vehicles: List[str] = []
        self.tab = "fp"
        self.player: Optional[Player] = None
        self._tracks = 0

    def build(self, parent: int | str) -> None:
        with dpg.group(parent=parent):
            with dpg.group(horizontal=True):
                for key, label in TABS:
                    dpg.add_button(tag=f"rp_tab_{key}", label=label,
                                   callback=lambda s, a, u: self._set_tab(u), user_data=key)
            with dpg.group(horizontal=True):
                with dpg.child_window(tag="rp_left", width=LEFT_W, border=True):
                    with dpg.group(tag="rp_fp"):
                        self._build_fp()
                    with dpg.group(tag="rp_tp", show=False):
                        self._build_tp()
                    dpg.add_spacer(height=10)
                    dpg.add_button(tag="rp_btn", label="▶ 재생", width=-1, height=40, callback=self._toggle)
                    dpg.bind_item_theme("rp_btn", "th_primary")
                with dpg.child_window(tag="rp_right", border=True):
                    dpg.add_text("재생 상태", color=C_TEXT)
                    dpg.add_text("", tag="rp_state", color=C_MUTED)
                    dpg.add_progress_bar(tag="rp_progress", default_value=0.0, width=-1, overlay="")
                    dpg.add_text("", tag="rp_error", color=C_FAIL, wrap=800)
                    dpg.add_spacer(height=6)
                    with dpg.group(tag="rp_tp_preview", show=False):
                        dpg.add_text("궤적", color=C_TEXT)
                        dpg.add_text("", tag="rp_tpv_summary", color=C_MUTED, wrap=800)
                        with dpg.plot(tag="rp_tpv_plot", height=-1, width=-1, equal_aspects=True):
                            dpg.add_plot_legend()
                            dpg.add_plot_axis(dpg.mvXAxis, label="x (m)", tag="rp_tpv_x")
                            dpg.add_plot_axis(dpg.mvYAxis, label="y (m)", tag="rp_tpv_y")
                    with dpg.group(tag="rp_preview"):
                        dpg.add_text("파일 내용", color=C_TEXT)
                        dpg.add_text("", tag="rp_pv_summary", color=C_MUTED)
                        with dpg.plot(tag="rp_pv_plot", height=240, width=-1):
                            dpg.add_plot_legend()
                            dpg.add_plot_axis(dpg.mvXAxis, label="시간 (s)", tag="rp_pv_x")
                            with dpg.plot_axis(dpg.mvYAxis, label="페달 0~1", tag="rp_pv_y"):
                                dpg.add_line_series([], [], label="Acc", tag="rp_pv_acc")
                                dpg.add_line_series([], [], label="Brk", tag="rp_pv_brk")
                                dpg.add_inf_line_series([], tag="rp_pv_now")
                            with dpg.plot_axis(dpg.mvYAxis2, label="SWA (deg)", tag="rp_pv_y2", opposite=True):
                                dpg.add_line_series([], [], label="SWA", tag="rp_pv_swa")
                        with dpg.child_window(tag="rp_pv_table_box", height=-1, border=False):
                            dpg.add_group(tag="rp_pv_table")
        self._set_tab("fp")

    def _vehicle_row(self, label: str, tag: str) -> None:
        with dpg.group(horizontal=True):
            dpg.add_text(label, color=C_MUTED)
            dpg.add_combo([], tag=tag, width=-1)

    def _file_row(self, tag: str, hint: str, title: str) -> None:
        with dpg.group(horizontal=True):
            dpg.add_input_text(tag=tag, hint=hint, width=-70)
            dpg.add_button(label="찾기", width=-1,
                           callback=lambda: browse_file(tag, title, [("CSV", "*.csv")],
                                                        lambda e: log_store.error("재현", f"파일 대화상자 실패: {e}")))

    def _build_fp(self) -> None:
        dpg.add_text("한 차량의 페달과 조향을 시간대로 보냅니다 (ManualControl).", color=C_FAINT, wrap=LEFT_W - 20)
        dpg.add_text("열: Time [sec], Acc [0~1], Brk [0~1], SWA [deg]", color=C_FAINT, wrap=LEFT_W - 20)
        self._file_row("rp_fp_csv", "제어값 CSV", "제어값 CSV 열기")
        with dpg.group(horizontal=True):
            dpg.add_text("차량", color=C_MUTED)
            dpg.add_combo([], tag="rp_fp_vehicle", width=-90)
            dpg.add_button(label="새로 고침", width=-1, callback=self.refresh)
        with dpg.group(horizontal=True):
            dpg.add_text("SWA 최대각", color=C_MUTED)
            dpg.add_input_float(tag="rp_fp_swa_max", default_value=540.0, width=140, step=10.0, format="%.0f deg",
                                min_value=1.0, min_clamped=True)
        dpg.add_text("SWA ÷ 최대각 = 조향 (-1 ~ 1, + 왼쪽).", color=C_FAINT)
        dpg.add_text("진행", color=C_MUTED)
        dpg.add_radio_button(["시간 열대로", "시뮬레이션 한 스텝에 한 행"], tag="rp_fp_mode",
                             default_value="시간 열대로")
        dpg.add_checkbox(tag="rp_fp_save", label="스텝마다 데이터 저장 (네트워크 저장 옵션대로)")
        dpg.add_text("스텝 모드는 시간 모드가 FIXED + client stepping 이어야 합니다 (상단 [설정]).", color=C_FAINT,
                     wrap=LEFT_W - 20)

    def _build_tp(self) -> None:
        dpg.add_text("여러 차량을 기록된 위치로 옮깁니다 (SetEntityTransform).", color=C_FAINT, wrap=LEFT_W - 20)
        dpg.add_text("열: location.x/y/z, rotation.x/y/z (또는 x, y, yaw), 시간 열", color=C_FAINT, wrap=LEFT_W - 20)
        dpg.add_group(tag="rp_tp_tracks")
        with dpg.group(horizontal=True):
            dpg.add_button(label="+ 차량 추가", callback=lambda: self._add_track())
            dpg.add_button(label="새로 고침", callback=self.refresh)
        with dpg.group(horizontal=True):
            dpg.add_text("재생 속도", color=C_MUTED)
            dpg.add_input_float(tag="rp_tp_rate", default_value=1.0, width=140, step=0.5, format="x%.1f",
                                min_value=0.1, max_value=10.0, min_clamped=True, max_clamped=True)
        self._add_track()
        dpg.add_spacer(height=8)
        dpg.add_separator()
        dpg.add_text("궤적 기록", color=C_TEXT)
        dpg.add_text("위 칸에 고른 차량들의 위치를 20 Hz 로 기록해 CSV 로 저장하고, 끝나면 그 파일을 칸에 채웁니다. "
                     "Path Follow 나 AI 로 달리는 동안 기록하세요.", color=C_FAINT, wrap=LEFT_W - 20)
        dpg.add_button(tag="rp_rec_btn", label="● 기록 시작", width=-1, height=32, callback=self._toggle_record)
        dpg.add_text("", tag="rp_rec_state", color=C_MUTED, wrap=LEFT_W - 20)

    def _toggle_record(self) -> None:
        rec = getattr(self, "_rec", None)
        if rec is not None and rec["thread"].is_alive():
            rec["stop"].set()
            return
        if not self._is_connected():
            log_store.warn("재현", "시뮬레이터에 연결되어 있지 않습니다")
            return
        ids = [(n, dpg.get_value(f"rp_tp_{n}_vehicle")) for n in range(self._tracks)]
        ids = [(n, e) for n, e in ids if e]
        if not ids:
            log_store.warn("재현", "기록할 차량을 칸에 고르세요")
            return
        import os
        stamp = time.strftime("%Y%m%d_%H%M%S")
        folder = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                              "recordings")
        os.makedirs(folder, exist_ok=True)
        rows: Dict[str, List[list]] = {e: [] for _, e in ids}
        stop = threading.Event()

        def worker() -> None:
            t0 = None
            error = ""
            try:
                while not stop.is_set():
                    tick = time.perf_counter()
                    for _, eid in ids:
                        st = self._call("GetEntityState", entity_id=eid)
                        now = time.monotonic()
                        t0 = now if t0 is None else t0
                        tf = st.get("transform", {})
                        loc, rot = tf.get("location", {}), tf.get("rotation", {})
                        rows[eid].append([f"{now - t0:.3f}", loc.get("x", 0.0), loc.get("y", 0.0), loc.get("z", 0.0),
                                          rot.get("x", 0.0), rot.get("y", 0.0), rot.get("z", 0.0),
                                          st.get("speed_mps", 0.0)])
                    stop.wait(max(0.0, 0.05 - (time.perf_counter() - tick)))
            except Exception as exc:
                error = str(exc)
            saved = []
            for n, eid in ids:
                if not rows[eid]:
                    continue
                path = os.path.join(folder, f"{stamp}_{eid}.csv")
                with io.open(path, "w", newline="", encoding="utf-8") as f:
                    w = csv.writer(f)
                    w.writerow(["Time [sec]", "location.x", "location.y", "location.z",
                                "rotation.x", "rotation.y", "rotation.z", "speed_mps"])
                    w.writerows(rows[eid])
                saved.append((n, eid, path, len(rows[eid])))
            ui_queue.post(lambda: self._recorded(saved, error))

        self._rec = {"stop": stop, "thread": threading.Thread(target=worker, daemon=True, name="tp-record"),
                     "rows": rows}
        self._rec["thread"].start()
        dpg.configure_item("rp_rec_btn", label="■ 기록 정지")
        dpg.bind_item_theme("rp_rec_btn", "th_danger")
        log_store.info("재현", "궤적 기록 시작: " + ", ".join(e for _, e in ids))

    def _recorded(self, saved: list, error: str) -> None:
        dpg.configure_item("rp_rec_btn", label="● 기록 시작")
        dpg.bind_item_theme("rp_rec_btn", 0)
        for n, eid, path, count in saved:
            dpg.set_value(f"rp_tp_{n}_csv", path)
            log_store.info("재현", f"궤적 기록 저장 {eid}: {count}행 · {path}")
        note = f"저장 {len(saved)}개 · recordings 폴더"
        if error:
            note += " · 중간에 멈춤: " + error
            log_store.warn("재현", f"궤적 기록이 멈췄습니다: {error}")
        dpg.set_value("rp_rec_state", note)

    def _add_track(self) -> None:
        if self._tracks >= MAX_TRACKS:
            return
        n = self._tracks
        self._tracks += 1
        with dpg.group(parent="rp_tp_tracks", tag=f"rp_tp_{n}"):
            dpg.add_separator()
            with dpg.group(horizontal=True):
                dpg.add_text(f"{n + 1}", color=C_MUTED)
                dpg.add_combo(self.vehicles, tag=f"rp_tp_{n}_vehicle", width=-1)
            self._file_row(f"rp_tp_{n}_csv", "궤적 CSV", "궤적 CSV 열기")

    PREVIEW_ROWS = 500

    def _preview(self, path: str) -> None:
        """Summary, plot and table of the control CSV (fp tab)."""
        dpg.delete_item("rp_pv_table", children_only=True)
        self._pv_times: List[float] = []
        if not path:
            dpg.set_value("rp_pv_summary", "CSV 를 고르면 여기에 내용이 보입니다")
            for t in ("rp_pv_acc", "rp_pv_brk", "rp_pv_swa"):
                dpg.set_value(t, [[], []])
            return
        try:
            raw = _read(path)
            rows = load_controls(path)
        except Exception as exc:
            dpg.set_value("rp_pv_summary", f"읽지 못했습니다: {exc}")
            return
        times = [r["time"] if r["time"] is not None else i * DEFAULT_GAP_SEC for i, r in enumerate(rows)]
        self._pv_times = times
        swa = [r["swa"] for r in rows]
        dur = times[-1] - times[0] if times else 0.0
        dpg.set_value("rp_pv_summary", f"{len(rows)}행 · {dur:.2f} s · Acc 최대 {max((r['throttle'] for r in rows), default=0):.2f}"
                      f" · Brk 최대 {max((r['brake'] for r in rows), default=0):.2f}"
                      f" · SWA {min(swa, default=0):.1f} ~ {max(swa, default=0):.1f} deg")
        dpg.set_value("rp_pv_acc", [times, [r["throttle"] for r in rows]])
        dpg.set_value("rp_pv_brk", [times, [r["brake"] for r in rows]])
        dpg.set_value("rp_pv_swa", [times, swa])
        dpg.set_value("rp_pv_now", [[times[0]] if times else []])
        dpg.fit_axis_data("rp_pv_x")
        dpg.fit_axis_data("rp_pv_y")
        dpg.fit_axis_data("rp_pv_y2")
        cols = list(raw[0].keys()) if raw else []
        with dpg.table(parent="rp_pv_table", header_row=True, row_background=True, scrollY=True, height=-1,
                       policy=dpg.mvTable_SizingStretchProp, freeze_rows=1):
            dpg.add_table_column(label="#", init_width_or_weight=0.3)
            for c in cols:
                dpg.add_table_column(label=c)
            for i, r in enumerate(raw[:self.PREVIEW_ROWS]):
                with dpg.table_row():
                    dpg.add_text(str(i + 1), color=C_FAINT)
                    for c in cols:
                        dpg.add_text(r.get(c, ""))
        if len(raw) > self.PREVIEW_ROWS:
            dpg.add_text(f"… 처음 {self.PREVIEW_ROWS}행만 표에 보입니다 (그래프는 전체)", parent="rp_pv_table",
                         color=C_FAINT)

    def _tp_preview(self, sig: tuple) -> None:
        """Path of each track on the map plane, its start, and the current position while playing."""
        dpg.delete_item("rp_tpv_y", children_only=True)
        self._tpv: List[tuple] = []  # (scatter tag, rows)
        lines = []
        for n, (eid, path) in enumerate(sig):
            if not path:
                continue
            try:
                rows = load_poses(path)
            except Exception as exc:
                lines.append(f"{n + 1} {eid or '-'}: 읽지 못했습니다 ({exc})")
                continue
            if not rows:
                continue
            xs = [r["location"]["x"] for r in rows]
            ys = [r["location"]["y"] for r in rows]
            name = f"{n + 1} {eid or '(차량 없음)'}"
            dpg.add_line_series(xs, ys, label=name, parent="rp_tpv_y")
            dpg.add_scatter_series([xs[0]], [ys[0]], label=f"{n + 1} 시작", parent="rp_tpv_y")
            now = dpg.add_scatter_series([xs[0]], [ys[0]], parent="rp_tpv_y")
            self._tpv.append((now, rows))
            times = [r["time"] for r in rows if r["time"] is not None]
            dur = f"{times[-1] - times[0]:.1f} s" if len(times) > 1 else "시간 열 없음"
            dist = sum(((xs[i + 1] - xs[i]) ** 2 + (ys[i + 1] - ys[i]) ** 2) ** 0.5 for i in range(len(xs) - 1))
            lines.append(f"{name}: {len(rows)}행 · {dur} · {dist:.0f} m")
        dpg.set_value("rp_tpv_summary", "\n".join(lines) if lines else "차량별로 궤적 CSV 를 고르면 여기에 그려집니다")
        if self._tpv:
            dpg.fit_axis_data("rp_tpv_x")
            dpg.fit_axis_data("rp_tpv_y")

    def _set_tab(self, key: str) -> None:
        if self.player is not None and self.player.running:
            return
        self.tab = key
        dpg.configure_item("rp_preview", show=(key == "fp"))
        dpg.configure_item("rp_tp_preview", show=(key == "tp"))
        for k, _ in TABS:
            dpg.configure_item(f"rp_{k}", show=(k == key))
            dpg.bind_item_theme(f"rp_tab_{k}", "th_selected" if k == key else 0)

    def set_size(self, width: int, height: int) -> None:
        dpg.configure_item("rp_left", height=height - 40)
        dpg.configure_item("rp_right", width=width - LEFT_W - 16, height=height - 40)

    def show(self, visible: bool) -> None:
        if visible and self._is_connected() and not self.vehicles:
            self.refresh()

    def refresh(self, *_: Any) -> None:
        if not self._is_connected():
            return

        def worker() -> None:
            try:
                ents = self._call("ListEntities").get("entities", [])
            except Exception as exc:
                ui_queue.post(lambda m=str(exc): log_store.error("재현", f"차량 목록 실패: {m}"))
                return
            ids = [e["entity_id"] for e in ents if e.get("type") == "ENTITY_TYPE_VEHICLE"]
            ui_queue.post(lambda: self._fill(ids))
        threading.Thread(target=worker, daemon=True).start()

    def _fill(self, ids: List[str]) -> None:
        self.vehicles = ids
        tags = ["rp_fp_vehicle"] + [f"rp_tp_{n}_vehicle" for n in range(self._tracks)]
        for i, tag in enumerate(tags):
            dpg.configure_item(tag, items=ids)
            if ids and dpg.get_value(tag) not in ids and (tag == "rp_fp_vehicle" or i - 1 < len(ids)):
                dpg.set_value(tag, ids[0] if tag == "rp_fp_vehicle" else ids[min(i - 1, len(ids) - 1)])

    # ---- run --------------------------------------------------------------------------

    def _toggle(self) -> None:
        if self.player is not None and self.player.running:
            self.player.stop()
            return
        if not self._is_connected():
            log_store.warn("재현", "시뮬레이터에 연결되어 있지 않습니다")
            return
        try:
            self.player = self._make_fp() if self.tab == "fp" else self._make_tp()
        except Exception as exc:
            log_store.error("재현", f"CSV 를 읽지 못했습니다: {exc}")
            return
        if self.player is not None:
            self.player.start()

    def _make_fp(self) -> Optional[Player]:
        rows = load_controls(dpg.get_value("rp_fp_csv") or "")
        eid = dpg.get_value("rp_fp_vehicle")
        if not rows or not eid:
            log_store.warn("재현", "CSV 와 차량을 고르세요")
            return None
        swa_max = float(dpg.get_value("rp_fp_swa_max"))
        stepped = dpg.get_value("rp_fp_mode") != "시간 열대로"
        save = "SAVE_MODE_DEFAULT" if dpg.get_value("rp_fp_save") else "SAVE_MODE_SKIP"

        def step(i: int) -> None:
            r = rows[i]
            self._call("ManualControl", entity_id=eid, throttle=min(max(r["throttle"], 0.0), 1.0),
                       brake=min(max(r["brake"], 0.0), 1.0), steering=min(max(r["swa"] / swa_max, -1.0), 1.0))
            if stepped:
                self._call("StepSimulation", step_count=1, save_mode=save)

        return Player(f"제어값 재생 {eid}", len(rows), step, (lambda i: 0.0) if stepped else (lambda i: _gap(rows, i)))

    def _make_tp(self) -> Optional[Player]:
        tracks = []
        for n in range(self._tracks):
            eid, path = dpg.get_value(f"rp_tp_{n}_vehicle"), (dpg.get_value(f"rp_tp_{n}_csv") or "").strip()
            if eid and path:
                tracks.append((eid, load_poses(path)))
        if not tracks:
            log_store.warn("재현", "차량과 궤적 CSV 를 한 쌍 이상 고르세요")
            return None
        total = max(len(rows) for _, rows in tracks)
        lead = max(tracks, key=lambda t: len(t[1]))[1]
        rate = float(dpg.get_value("rp_tp_rate"))

        def step(i: int) -> None:
            for eid, rows in tracks:
                if i < len(rows):
                    self._call("SetEntityTransform", entity_id=eid,
                               transform={"location": rows[i]["location"], "rotation": rows[i]["rotation"]})

        names = ", ".join(eid for eid, _ in tracks)
        return Player(f"궤적 재생 {names}", total, step, lambda i: _gap(lead, i) / rate)

    def on_status(self, status: Dict[str, Any]) -> None:
        if self.player is not None and self.player.running and \
                status.get("state") not in ("SCENARIO_STATE_PLAYING", "SCENARIO_STATE_PAUSED"):
            self.player.stop()

    def shutdown(self) -> None:
        rec = getattr(self, "_rec", None)
        if rec is not None:
            rec["stop"].set()
        if self.player is not None:
            self.player.stop()

    def tick(self, shown: bool) -> None:
        if not shown or not dpg.does_item_exist("rp_btn"):
            return
        rec = getattr(self, "_rec", None)
        if rec is not None and rec["thread"].is_alive():
            counts = ", ".join(f"{e} {len(r)}행" for e, r in rec["rows"].items())
            dpg.set_value("rp_rec_state", f"기록 중 · {counts}")
        path = (dpg.get_value("rp_fp_csv") or "").strip().strip('"')
        if path != getattr(self, "_pv_path", None):
            self._pv_path = path
            self._preview(path)
        sig = tuple((dpg.get_value(f"rp_tp_{n}_vehicle") or "", (dpg.get_value(f"rp_tp_{n}_csv") or "").strip().strip('"'))
                    for n in range(self._tracks))
        if sig != getattr(self, "_tpv_sig", None):
            self._tpv_sig = sig
            self._tp_preview(sig)
        p = self.player
        running = p is not None and p.running
        if running != getattr(self, "_shown_running", None):
            self._shown_running = running
            dpg.configure_item("rp_btn", label="■ 정지" if running else "▶ 재생")
            dpg.bind_item_theme("rp_btn", "th_danger" if running else "th_primary")
        if p is None:
            return
        dpg.set_value("rp_state", f"{p.name} · {p.state}")
        dpg.configure_item("rp_state", color=C_PASS if running else (C_FAIL if p.error else C_MUTED))
        dpg.set_value("rp_progress", p.index / p.total if p.total else 0.0)
        dpg.configure_item("rp_progress", overlay=f"{p.index} / {p.total}")
        dpg.set_value("rp_error", p.error)
        times = getattr(self, "_pv_times", [])
        if p.name.startswith("제어값") and times and p.index:
            dpg.set_value("rp_pv_now", [[times[min(p.index, len(times)) - 1]]])
        if p.name.startswith("궤적") and p.index:
            for tag, rows in getattr(self, "_tpv", []):
                r = rows[min(p.index, len(rows)) - 1]["location"]
                dpg.set_value(tag, [[r["x"]], [r["y"]]])
