from __future__ import annotations

"""Send area: control a vehicle through the simulator's UDP receive networks.

Targets come from ListNetworks (direction RECEIVE, UDP, with a .tmpl file here). The form is
built from the template fields. Send once, at a fixed rate, or drive with the keyboard; the
vehicle's Vehicle Info stream (same entity) is shown next to it to check the command took effect.
"""

import socket
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional

import dearpygui.dearpygui as dpg

from receivers.template_parser import TemplateParser
from simcontrol_app import log_store
from simcontrol_app.message_receiver import MessageReceiver
from simcontrol_app.sim_checks import prepare_run
from simcontrol_app.widgets import add_switch, set_switch
from simcontrol_app.place_tab import PlaceTab
from transport.commands import build_udp_payload
from utils import ui_queue
from utils.template_paths import resolve_template_path

C_TEXT = (231, 232, 238)
C_MUTED = (178, 179, 190)
C_FAINT = (140, 141, 152)
C_PASS = (52, 209, 127)
C_WARN = (255, 191, 77)
C_FAIL = (255, 97, 102)

# Keyboard driving: value sent while the key is held (W throttle, S brake, A/D steering, 0..1).
KEY_MAX = [("throttle", "W 가속", 0.6), ("brake", "S 제동", 1.0), ("steer", "A/D 조향", 0.5)]
LABEL_W = 150  # label column of the send/input rows
CS_NAMES = {0: "UNSPECIFIED", 1: "NONE", 2: "INTERNAL_AI", 3: "MANUAL", 4: "EXTERNAL_AD"}
DEFAULT_HZ = 50
FEEDBACK_KEYS = ["throttle", "brake", "steer_angle", "local_velocity.x", "control_source"]


def _tmpl_name(template: str) -> str:
    return template if template.endswith(".tmpl") else template + ".tmpl"


def _field_range(name: str):
    low = name.lower()
    if "throttle" in low or "brake" in low:
        return 0.0, 1.0
    if "steer" in low:
        # steering_wheel_angle is a normalized input (-1..1, +left) despite its name; see
        # ManualControl in entity_control.proto. Larger values are clamped to full lock.
        return -1.0, 1.0
    if "angle" in low:
        return -540.0, 540.0
    if "velocity" in low or "speed" in low:
        return 0.0, 100.0
    return -100.0, 100.0


@dataclass
class Target:
    name: str
    template: str
    port: int
    entities: List[str]
    tmpl_path: str


class SendArea:
    def __init__(self, call: Callable[..., Dict[str, Any]], is_connected: Callable[[], bool],
                 host: Callable[[], str], view_message: Callable[[int], Optional[Dict[str, Any]]]) -> None:
        self._call = call
        self._is_connected = is_connected
        self._host = host
        self._view_message = view_message  # message the view area already receives on a port
        self.targets: List[Target] = []
        self.feedback_ports: Dict[str, int] = {}  # entity -> Vehicle Info port
        self.target: Optional[Target] = None
        self.parser: Optional[TemplateParser] = None
        self.values: Dict[str, Any] = {}
        self.send_mode = "rate"
        self.input_mode = "slider"
        self._lock = threading.Lock()
        self._sending = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sent = 0
        self._fb_receiver: Optional[MessageReceiver] = None
        self._fb_message: Optional[Dict[str, Any]] = None
        self._fb_port = 0
        self._last_ui = 0.0
        self.tab = "veh"
        self.pending_target = ""  # saved receiver (network name) to select once the list arrives
        self.place = PlaceTab(call, is_connected)

    # ---- build --------------------------------------------------------------

    def build(self, parent: int | str) -> None:
        with dpg.group(parent=parent, tag="sa_root"):
            with dpg.group(horizontal=True):
                dpg.add_button(tag="sa_tab_veh", label="차량 제어", callback=lambda: self._set_tab("veh"))
                dpg.add_button(tag="sa_tab_place", label="객체 배치", callback=lambda: self._set_tab("place"))
                dpg.add_spacer(width=24)
                dpg.add_button(tag="sa_btn_stop_all", label="■ 모두 멈추기 (제어 0)", callback=self.stop_all)
                dpg.bind_item_theme("sa_btn_stop_all", "th_danger")
            with dpg.group(horizontal=True, tag="sa_body"):
                with dpg.child_window(tag="sa_left", width=320, border=True):
                    with dpg.group(horizontal=True):
                        dpg.add_text("받는 쪽 (시뮬레이터 수신)", color=C_MUTED)
                        dpg.add_button(label="새로 고침", callback=self.refresh)
                    dpg.add_text("", tag="sa_targets_note", color=C_FAINT, wrap=290)
                    dpg.add_group(tag="sa_targets")
                with dpg.child_window(tag="sa_right", border=False):
                    with dpg.child_window(tag="sa_form_card", height=330, border=True):
                        with dpg.group(horizontal=True):
                            dpg.add_text("왼쪽에서 받는 쪽을 고르세요", tag="sa_tgt_name", color=C_TEXT)
                            dpg.add_text("", tag="sa_tgt_addr", color=C_FAINT)
                        with dpg.group(tag="sa_form_body", show=False):
                            with dpg.group(horizontal=True):
                                dpg.add_text("Control Source", color=C_MUTED)
                                dpg.add_text("-", tag="sa_cs")
                            with dpg.table(header_row=False, policy=dpg.mvTable_SizingFixedFit):
                                dpg.add_table_column(width_fixed=True, init_width_or_weight=LABEL_W)
                                dpg.add_table_column(width_stretch=True)
                                with dpg.table_row():
                                    dpg.add_text("송신 형태", color=C_MUTED)
                                    with dpg.group(horizontal=True):
                                        add_switch("sa_sw_send", "주기", off_label="한 번", default=True,
                                                   callback=lambda on: self._set_send_mode("rate" if on else "once"))
                                        dpg.add_input_int(tag="sa_hz", default_value=DEFAULT_HZ, width=150,
                                                          min_value=1, max_value=100, min_clamped=True,
                                                          max_clamped=True)
                                        dpg.add_text("Hz", tag="sa_hz_unit", color=C_MUTED)
                                with dpg.table_row():
                                    dpg.add_text("SimControl 입력", color=C_MUTED)
                                    add_switch("sa_sw_input", "키보드", off_label="슬라이더", default=False,
                                               callback=lambda on: self._set_input_mode("keys" if on else "slider"))
                            dpg.add_text("", tag="sa_mode_help", color=C_FAINT, wrap=700)
                            with dpg.group(horizontal=True, tag="sa_key_max", show=False):
                                dpg.add_text("키보드 최대값", color=C_MUTED)
                                for key, label, default in KEY_MAX:
                                    dpg.add_text(label, color=C_MUTED)
                                    dpg.add_input_float(tag=f"sa_kmax_{key}", default_value=default, width=130,
                                                        step=0.1, format="%.2f", min_value=0.0, max_value=1.0,
                                                        min_clamped=True, max_clamped=True)
                            dpg.add_group(tag="sa_fields")
                            with dpg.table(header_row=False, policy=dpg.mvTable_SizingFixedFit):
                                dpg.add_table_column(width_stretch=True)
                                dpg.add_table_column(width_fixed=True)
                                with dpg.table_row():
                                    with dpg.group(horizontal=True):
                                        dpg.add_button(tag="sa_btn_send", label="▶ 시작", width=200,
                                                       callback=self._on_send)
                                        dpg.bind_item_theme("sa_btn_send", "th_primary")
                                        dpg.add_text("대기", tag="sa_send_info", color=C_MUTED)
                                    # Right end, away from start/stop, so it is not hit by mistake.
                                    dpg.add_button(label="값 0 으로 초기화", callback=self._zero_values)
                            dpg.add_spacer(height=4, tag="sa_form_end")
                    with dpg.child_window(tag="sa_fb_card", height=-1, border=True, show=False):
                        with dpg.group(horizontal=True):
                            dpg.add_text("반영 확인", color=C_TEXT)
                            dpg.add_text("", tag="sa_fb_src", color=C_FAINT)
                        with dpg.table(tag="sa_fb_table", header_row=True, row_background=True,
                                       policy=dpg.mvTable_SizingStretchProp):
                            dpg.add_table_column(label="항목", init_width_or_weight=1.2)
                            dpg.add_table_column(label="보낸 값", init_width_or_weight=0.8)
                            dpg.add_table_column(label="차량 값 (Vehicle Info)", init_width_or_weight=1.0)
                            for key in FEEDBACK_KEYS:
                                with dpg.table_row():
                                    dpg.add_text(key, color=C_MUTED)
                                    dpg.add_text("-", tag=f"sa_fb_sent_{key}")
                                    dpg.add_text("-", tag=f"sa_fb_val_{key}")
        self._set_send_mode("rate")
        self.place.build("sa_root")
        self._set_tab("veh")

    def _set_tab(self, tab: str) -> None:
        self.tab = tab
        dpg.bind_item_theme("sa_tab_veh", "th_selected" if tab == "veh" else 0)
        dpg.bind_item_theme("sa_tab_place", "th_selected" if tab == "place" else 0)
        dpg.configure_item("sa_body", show=tab == "veh")
        self.place.show(tab == "place")

    def set_size(self, width: int, height: int) -> None:
        dpg.configure_item("sa_left", height=height - 50)
        dpg.configure_item("sa_right", width=width - 320 - 16, height=height - 50)
        self.place.set_size(width, height)

    # ---- targets ------------------------------------------------------------

    def refresh(self) -> None:
        if not self._is_connected():
            dpg.set_value("sa_targets_note", "연결되어 있지 않습니다")
            return
        dpg.set_value("sa_targets_note", "불러오는 중…")

        def worker() -> None:
            try:
                nets = self._call("ListNetworks").get("networks", [])
            except Exception as exc:
                ui_queue.post(lambda e=exc: dpg.set_value("sa_targets_note", f"실패: {e}"))
                return
            ui_queue.post(lambda n=nets: self._fill_targets(n))
        threading.Thread(target=worker, daemon=True).start()

    def _fill_targets(self, nets: List[Dict[str, Any]]) -> None:
        self.targets, self.feedback_ports, skipped = [], {}, 0
        for n in nets:
            if n.get("protocol") != "NETWORK_PROTOCOL_UDP":
                continue
            port = int((n.get("address") or {}).get("port", 0))
            entities = list(n.get("entity_ids", []))
            if n.get("direction") == "NETWORK_DIRECTION_SEND" and n.get("template_name", "").startswith("Vehicle Info"):
                for e in entities:
                    self.feedback_ports.setdefault(e, port)
                continue
            if n.get("direction") != "NETWORK_DIRECTION_RECEIVE":
                continue
            path = resolve_template_path(_tmpl_name(n.get("template_name", "")))
            if path is None:
                skipped += 1
                continue
            self.targets.append(Target(n.get("name", ""), n.get("template_name", ""), port, entities, path))
        dpg.delete_item("sa_targets", children_only=True)
        for i, t in enumerate(self.targets):
            owner = ", ".join(t.entities) or "-"
            dpg.add_button(tag=f"sa_tgt_{i}", parent="sa_targets", width=-1, height=52,
                           label=f"{owner} · {t.template}\nUDP {t.port} · {t.name}",
                           callback=lambda s, a, u: self.select(u), user_data=i)
            dpg.bind_item_handler_registry(f"sa_tgt_{i}", self._target_handlers())
        note = f"{len(self.targets)}개 · 더블클릭하면 시뮬레이터 카메라가 그 차량을 따라갑니다"
        if skipped:
            note += f" · 템플릿 파일이 없어 뺀 것 {skipped}개"
        if not self.targets:
            note = "수신 네트워크가 없습니다. 시뮬레이터 편집 모드에서 Vehicle Manual Control 등을 만드세요."
        dpg.set_value("sa_targets_note", note)
        if self.pending_target:
            index = next((i for i, t in enumerate(self.targets) if t.name == self.pending_target), None)
            self.pending_target = ""
            if index is not None:
                self.select(index)

    def _target_handlers(self) -> str:
        if not dpg.does_item_exist("sa_tgt_handlers"):
            with dpg.item_handler_registry(tag="sa_tgt_handlers"):
                dpg.add_item_double_clicked_handler(callback=self._on_target_double_click)
        return "sa_tgt_handlers"

    def _on_target_double_click(self, sender: Any, app_data: Any) -> None:
        item = app_data[1] if isinstance(app_data, (list, tuple)) and len(app_data) > 1 else app_data
        index = dpg.get_item_user_data(item)
        if not isinstance(index, int) or index >= len(self.targets):
            return
        entities = self.targets[index].entities
        if not entities:
            return
        entity = entities[0]

        def worker() -> None:
            try:
                self._call("SetViewpoint", follow={"entity_id": entity, "mode": "VIEWPOINT_MODE_FOCUS"})
            except Exception as exc:
                reason = str(exc)
                hint = " (차량 따라가기는 Play 모드에서만 됩니다)" if "WRONG_MODE" in reason else ""
                ui_queue.post(lambda r=reason, h=hint: log_store.warn("보내기", f"카메라 이동 실패: {r}{h}"))
                return
            ui_queue.post(lambda: log_store.info("보내기", f"시뮬레이터 카메라 → {entity}"))
        threading.Thread(target=worker, daemon=True).start()

    def select(self, index: int) -> None:
        if self.target is self.targets[index]:
            return  # already chosen; re-selecting would only restart the feedback receiver
        self.stop_sending()
        self.target = self.targets[index]
        dpg.configure_item("sa_form_body", show=True)
        dpg.configure_item("sa_fb_card", show=True)
        for i in range(len(self.targets)):
            dpg.bind_item_theme(f"sa_tgt_{i}", "th_selected" if i == index else 0)
        self.parser = TemplateParser(self.target.tmpl_path)
        dpg.set_value("sa_tgt_name", f"{', '.join(self.target.entities) or '-'} · {self.target.template}")
        dpg.set_value("sa_tgt_addr", f"UDP {self._host()}:{self.target.port}")
        self._build_fields()
        self._attach_feedback()

    def _build_fields(self) -> None:
        dpg.delete_item("sa_fields", children_only=True)
        self.values = {}
        seg = self.parser.fields_segment if self.parser else None
        if seg is None:
            dpg.add_text("이 템플릿에는 보낼 필드가 없습니다", parent="sa_fields", color=C_WARN)
            return
        with dpg.table(parent="sa_fields", header_row=False, policy=dpg.mvTable_SizingStretchProp):
            dpg.add_table_column(init_width_or_weight=0.35)
            dpg.add_table_column(init_width_or_weight=1.0)
            for f in seg.fields:
                key = f.variable_name
                with dpg.table_row():
                    dpg.add_text(f.name, color=C_MUTED)
                    cb = lambda s, a, u: self._set_value(u, a)
                    if f.is_string:
                        self.values[key] = ""
                        dpg.add_input_text(width=-1, callback=cb, user_data=key)
                    elif f.struct_char in ("f", "d"):
                        lo, hi = _field_range(key)
                        self.values[key] = 0.0
                        dpg.add_slider_float(tag=f"sa_f_{key}", width=-1, min_value=lo, max_value=hi,
                                             default_value=0.0, format="%.3f", callback=cb, user_data=key)
                    else:
                        self.values[key] = 0
                        dpg.add_input_int(tag=f"sa_f_{key}", width=200, default_value=0, callback=cb, user_data=key)

    def _set_value(self, key: str, value: Any) -> None:
        with self._lock:
            self.values[key] = value

    def _zero_values(self) -> None:
        for key, val in list(self.values.items()):
            zero = "" if isinstance(val, str) else type(val)(0)
            self._set_value(key, zero)
            if dpg.does_item_exist(f"sa_f_{key}"):
                dpg.set_value(f"sa_f_{key}", zero)

    # ---- sending ------------------------------------------------------------

    def _set_send_mode(self, mode: str) -> None:
        self.stop_sending()
        self.send_mode = mode
        if mode == "once":
            self.input_mode = "slider"  # keyboard driving needs a stream that returns to 0 on release
        self._refresh_modes()

    def _set_input_mode(self, mode: str) -> None:
        if mode == "keys" and self.send_mode == "once":
            self.send_mode = "rate"
        self.stop_sending()
        self.input_mode = mode
        self._refresh_modes()

    def _refresh_modes(self) -> None:
        set_switch("sa_sw_send", self.send_mode == "rate")
        set_switch("sa_sw_input", self.input_mode == "keys")
        rate = self.send_mode == "rate"
        dpg.configure_item("sa_hz", show=rate)
        dpg.configure_item("sa_hz_unit", show=rate)
        dpg.configure_item("sa_key_max", show=rate and self.input_mode == "keys")
        if not rate:
            help_text = "현재 값을 한 번 보냅니다."
        elif self.input_mode == "keys":
            help_text = ("[▶ 키보드 운전 시작] 을 누른 뒤 W 가속 · S 제동 · A/D 조향. 키를 떼면 0 으로 돌아갑니다. "
                         "이 창이 앞에 있을 때만 동작합니다. 차량의 Control Source 는 바꾸지 않습니다.")
        else:
            help_text = "멈출 때까지 정한 주기로 계속 보냅니다. 슬라이더를 움직이면 바로 반영됩니다."
        dpg.set_value("sa_mode_help", help_text)
        dpg.configure_item("sa_btn_send", label=self._start_label())

    def _start_label(self) -> str:
        if self.send_mode == "once":
            return "보내기"
        return "▶ 키보드 운전 시작" if self.input_mode == "keys" else "▶ 시작"

    # ---- control source -----------------------------------------------------

    def _show_control_source(self, value: Any) -> None:
        if value is None:
            dpg.set_value("sa_cs", "알 수 없음 (Vehicle Info 를 받으면 표시)")
            dpg.configure_item("sa_cs", color=C_FAINT)
            return
        name = CS_NAMES.get(value, str(value)) if isinstance(value, int) else str(value).replace(
            "VEHICLE_CONTROL_SOURCE_", "")
        ok = name == "EXTERNAL_AD"
        dpg.set_value("sa_cs", f"{name} ✓" if ok else
                      f"{name} · 이 차량은 외부 명령을 받지 않습니다 (편집 모드에서 Control Source 변경)")
        dpg.configure_item("sa_cs", color=C_PASS if ok else C_WARN)

    def _payload(self) -> bytes:
        with self._lock:
            values = dict(self.values)
        return build_udp_payload(self.parser.fields_segment.fields, values)

    def _send_once(self) -> None:
        self._sock.sendto(self._payload(), (self._host(), self.target.port))
        self.sent += 1

    def _on_send(self) -> None:
        if self.target is None or self.parser is None or self.parser.fields_segment is None:
            log_store.warn("보내기", "받는 쪽을 먼저 고르세요")
            return
        if self.send_mode == "once":
            try:
                self._send_once()
                log_store.info("보내기", f"{self.target.name} 한 번 보냄 · {self._summary()}")
            except OSError as exc:
                log_store.error("보내기", f"보내기 실패: {exc}")
            return
        if self._sending.is_set():
            self.stop_sending()
        else:
            self._start_sending()

    def _start_sending(self) -> None:
        prepare_run(self._call, "차량 제어 주기 송신")
        hz = max(1, int(dpg.get_value("sa_hz")))
        self.sent = 0
        self._sending.set()
        dpg.configure_item("sa_btn_send", label="■ 멈추기")
        source = "키보드" if self.input_mode == "keys" else "슬라이더"
        log_store.info("보내기", f"{self.target.name} {hz} Hz 송신 시작 ({source})")

        def loop() -> None:
            period = 1.0 / hz
            next_t = time.monotonic()
            while self._sending.is_set():
                try:
                    self._send_once()
                except OSError as exc:
                    ui_queue.post(lambda e=exc: log_store.error("보내기", f"송신 실패: {e}"))
                    self._sending.clear()
                    break
                next_t += period
                time.sleep(max(0.0, next_t - time.monotonic()))
        self._thread = threading.Thread(target=loop, daemon=True)
        self._thread.start()

    def stop_sending(self) -> None:
        if self._sending.is_set():
            self._sending.clear()
            if self.target is not None:
                log_store.info("보내기", f"{self.target.name} 송신 멈춤 · {self.sent}개 보냄")
        if dpg.does_item_exist("sa_btn_send"):
            dpg.configure_item("sa_btn_send", label=self._start_label())

    def stop_all(self) -> None:
        """Stop the periodic sender and send one all-zero command, so the vehicle does not keep the last input."""
        self.stop_sending()
        if self.target is not None and self.parser is not None and self.parser.fields_segment is not None:
            self._zero_values()
            try:
                self._send_once()
                log_store.warn("보내기", f"모두 멈추기: {self.target.name} 에 제어 0 을 보냈습니다")
            except OSError as exc:
                log_store.error("보내기", f"제어 0 송신 실패: {exc}")

    def _summary(self) -> str:
        with self._lock:
            return " · ".join(f"{k} {v:.3f}" if isinstance(v, float) else f"{k} {v}" for k, v in self.values.items())

    # ---- keyboard -----------------------------------------------------------

    def _apply_keys(self) -> None:
        kmax = {k: float(dpg.get_value(f"sa_kmax_{k}")) for k, _, _ in KEY_MAX}
        keys = {
            "throttle": kmax["throttle"] if dpg.is_key_down(dpg.mvKey_W) else 0.0,
            "brake": kmax["brake"] if dpg.is_key_down(dpg.mvKey_S) else 0.0,
        }
        # Positive steering turns left (ROS REP-103), so A is + and D is -.
        steer = (1 if dpg.is_key_down(dpg.mvKey_A) else 0) - (1 if dpg.is_key_down(dpg.mvKey_D) else 0)
        for key in self.values:
            low = key.lower()
            if low in keys:
                val = keys[low]
            elif "steer" in low:
                lo, hi = _field_range(key)
                val = float(steer) * (hi if steer > 0 else -lo) * kmax["steer"]
            else:
                continue
            self._set_value(key, val)
            if dpg.does_item_exist(f"sa_f_{key}"):
                dpg.set_value(f"sa_f_{key}", val)

    # ---- feedback -----------------------------------------------------------

    def _attach_feedback(self) -> None:
        self._detach_feedback()
        port = next((self.feedback_ports[e] for e in self.target.entities if e in self.feedback_ports), 0)
        self._fb_port = port
        if not port:
            dpg.set_value("sa_fb_src", "이 차량의 Vehicle Info 송신 네트워크가 없습니다")
            return
        dpg.set_value("sa_fb_src", f"Vehicle Info · UDP {port}")
        if self._view_message(port) is not None:
            return  # the view area already listens on this port; read from it
        path = resolve_template_path("Vehicle Info.tmpl")
        try:
            self._fb_receiver = MessageReceiver(port, path, lambda m, n: setattr(self, "_fb_message", m))
            self._fb_receiver.start()
        except OSError as exc:
            dpg.set_value("sa_fb_src", f"Vehicle Info · UDP {port} 수신 실패: {exc}")

    def _detach_feedback(self) -> None:
        if self._fb_receiver is not None:
            self._fb_receiver.stop()
            self._fb_receiver = None
        self._fb_message = None

    def _fit_form_card(self) -> None:
        # The card holds a variable number of rows (fields, keyboard limits); grow it to its content
        # so the send buttons are never pushed out of sight.
        if not dpg.is_item_shown("sa_form_body"):
            return
        # Measure the whole body group (tables report no rect of their own).
        state = dpg.get_item_state("sa_form_body")
        bottom = (state["pos"][1] + state["rect_size"][1]) if "pos" in state and "rect_size" in state else 0
        want = int(bottom + 16) if bottom else 330  # child positions are relative to the card
        if abs(want - dpg.get_item_height("sa_form_card")) > 2:
            dpg.configure_item("sa_form_card", height=max(120, want))

    def tick(self, area_shown: bool) -> None:
        if self.input_mode == "keys" and self._sending.is_set():
            self._apply_keys()
        now = time.monotonic()
        if not area_shown or now - self._last_ui < 0.1:
            return
        self._last_ui = now
        self._fit_form_card()
        if self._sending.is_set():
            text = f"보낸 메시지 {self.sent:,} · {int(dpg.get_value('sa_hz'))} Hz"
            if self.input_mode == "keys":
                pressed = [k for k, code in (("W", dpg.mvKey_W), ("A", dpg.mvKey_A), ("S", dpg.mvKey_S),
                                             ("D", dpg.mvKey_D)) if dpg.is_key_down(code)]
                text += " · 누른 키 " + ("".join(pressed) or "없음")
            dpg.set_value("sa_send_info", text)
            dpg.configure_item("sa_send_info", color=C_PASS)
        else:
            dpg.set_value("sa_send_info", "대기")
            dpg.configure_item("sa_send_info", color=C_MUTED)
        msg = self._view_message(self._fb_port) if self._fb_port else None
        msg = msg or self._fb_message
        fields = (msg or {}).get("fields", {})
        if self.target is not None:
            self._show_control_source(next((v for k, v in fields.items() if k.endswith("control_source")), None))
        with self._lock:
            sent = dict(self.values)
        for key in FEEDBACK_KEYS:
            leaf = key.split(".")[-1]
            sent_val = next((v for k, v in sent.items() if k.lower().endswith(leaf) or
                             (leaf == "steer_angle" and "steer" in k.lower())), None)
            got = next((v for k, v in fields.items() if k.endswith(key)), None)
            dpg.set_value(f"sa_fb_sent_{key}", "-" if sent_val is None else
                          (f"{sent_val:.3f}" if isinstance(sent_val, float) else str(sent_val)))
            dpg.set_value(f"sa_fb_val_{key}", "-" if got is None else
                          (f"{got:.3f}" if isinstance(got, float) else str(got)))

    def shutdown(self) -> None:
        self.stop_sending()
        self._detach_feedback()
