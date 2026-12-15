from __future__ import annotations

"""View area: pick streams the simulator sends, show them in up to four views, inspect one.

Camera streams (RGB, H.264, RGB + bounding boxes) are shown in this step; other stream kinds are
listed but cannot be added yet.
"""

import os
import json
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Deque, Dict, List, Optional

import cv2
import dearpygui.dearpygui as dpg
import numpy as np

from receivers.camera_h264_receiver import CameraH264Receiver
from receivers.camera_rtp_receiver import CameraRtpReceiver
from receivers.camera_receiver import CameraReceiver
from receivers.camera_sensor_receiver import CameraSensorReceiver, draw_bbox_overlays
from simcontrol_app import log_store
from simcontrol_app import diag
from simcontrol_app.message_receiver import MessageReceiver
from simcontrol_app import camera_views, sensor_views, stream_types
from utils import camera3d
from utils import ui_queue
from utils.project_paths import ROOT_DIR
from utils.template_paths import resolve_template_path

MAX_VIEWS = 9
OUTPUT_CHECK_SEC = 3.0  # a camera view quiet this long asks whether its output is on
# Layout buttons: key, label, columns and how many views the grid shows ("1" shows the selected one)
LAYOUTS = (("1", "1", 1, 1), ("1x2", "1|1", 2, 2), ("2x2", "2×2", 2, 4), ("3x2", "3×2", 3, 6), ("3x3", "3×3", 3, 9))
GRID_ROWS = 3
INSPECT_W = 300
SIDE_MIN_W = 1100
INSPECT_BELOW_H = 260  # below this width the inspector goes under the views
INFO_ROWS = ["템플릿", "해상도", "수신 주기", "목표 주기", "포트", "받은 프레임", "마지막 수신", "비고"]
INTERVAL_ROWS = ["평균", "최소 / 최대", "지터", "목표 이탈"]
TEX_W, TEX_H = 960, 540        # first texture of a view; it is remade at the shown size
TEX_MAX_W, TEX_MAX_H = 1920, 1080
LETTERBOX_RGBA = (37 / 255, 38 / 255, 46 / 255, 1.0)
FRAME_RGBA = (90 / 255, 92 / 255, 104 / 255, 1.0)
DRAW_INTERVAL = 1.0 / 30.0
MSG_DRAW_INTERVAL = 0.1
NAME_COL_SHARE = 0.5
CHANGE_HIGHLIGHT_SEC = 0.6
WINDOW_SEC = 10.0
CAPTURE_DIR = os.path.join(str(ROOT_DIR), "captures")

TPL_RGB_BBOX = "Camera With 2D_3D Bounding Box.tmpl"
# Camera kinds shown as images here; BBox-only streams draw their boxes on a camera-sized canvas
BBOX_TYPES = (stream_types.BBOX_2D, stream_types.BBOX_3D)
CAMERA_IMAGE_TYPES = (stream_types.RGB, stream_types.RGB_RAW, stream_types.H264, stream_types.RTP_VIDEO, stream_types.RGB_BBOX, stream_types.DEPTH,
                      stream_types.SEMANTIC, stream_types.INSTANCE) + BBOX_TYPES
BOX_ONLY, BOX_ON_IMAGE = "박스만", "카메라 이미지 위"
BOX_DEFAULT_SIZE = (1280, 720)  # until the camera's settings tell its resolution
POINT_TYPES = (stream_types.LIDAR, stream_types.RADAR_OBJECTS, stream_types.RADAR_DETECTIONS)
RADAR_TYPES = (stream_types.RADAR_OBJECTS, stream_types.RADAR_DETECTIONS)

C_TEXT = (231, 232, 238)
C_MUTED = (178, 179, 190)
C_FAINT = (140, 141, 152)
C_PASS = (52, 209, 127)
C_WARN = (255, 191, 77)
C_FAIL = (255, 97, 102)
C_ACCENT = (52, 123, 255)
C_ACCENT_TEXT = (168, 197, 255)


@dataclass
class Stream:
    name: str
    template: str
    port: int
    ip: str
    hz: int
    active: bool
    entities: List[str]
    output_off: str = ""  # cameras whose output for this stream is off ("Camera_1"), read with the list
    output_key: str = ""  # camera settings_json key of this stream's output ("" = not a camera output)

    @property
    def tmpl_path(self) -> Optional[str]:
        """Local template file, found by the template name inside it (stream_types)."""
        return stream_types.find_template(self.template)

    @property
    def stype(self) -> str:
        """What the stream carries, from its template's fields (stream_types constants)."""
        return stream_types.type_of(self.template)

    @property
    def kind(self) -> str:
        return stream_types.group(self.stype)

    @property
    def is_camera(self) -> bool:
        return self.stype in CAMERA_IMAGE_TYPES

    @property
    def is_image(self) -> bool:
        """Shown as an image (camera, or LiDAR / radar drawn into one)."""
        return self.is_camera or self.stype in POINT_TYPES

    @property
    def supported(self) -> bool:
        # Messages need a .tmpl file in templates/ to decode them.
        return self.is_image or self.stype == stream_types.MESSAGE


CHART_NONE = "없음"
CHART_RATE = "수신 주기"
CHART_POINTS = "점 수"
CHART_LIST = "목록"
CHART_SHARE = 0.4      # chart part of a cell when shown
TYPE_ROW_H = 28        # the View Type / Chart Type row


def view_types(st: "Stream") -> List[str]:
    if st.stype in POINT_TYPES:
        return list(sensor_views.VIEWS_3D)  # radar: "위" is the 2D top view with range rings
    if st.stype == stream_types.RGB_BBOX:
        return ["이미지+BBox", "이미지"]
    if st.stype in BBOX_TYPES:
        return [BOX_ONLY, BOX_ON_IMAGE]
    if st.is_camera:
        return ["이미지"]
    return ["필드 표"]


def chart_types(st: "Stream") -> List[str]:
    if st.stype == stream_types.LIDAR:
        return [CHART_RATE, CHART_POINTS]
    if st.stype in RADAR_TYPES or st.stype in BBOX_TYPES:
        return [CHART_LIST, CHART_RATE]
    return [CHART_RATE]  # hiding is the header's 차트 숨기기 button


@dataclass
class View:
    index: int
    stream: Stream
    receiver: Any = None
    arrivals: Deque[float] = field(default_factory=lambda: deque(maxlen=4000))
    lock: threading.Lock = field(default_factory=threading.Lock)
    last_draw: float = 0.0
    last_frame: Optional[np.ndarray] = None
    src_size: str = "-"
    extra: str = ""
    frozen: bool = False
    frames: int = 0
    message: Optional[Dict[str, Any]] = None
    prev_values: Dict[str, Any] = field(default_factory=dict)
    changed_at: Dict[str, float] = field(default_factory=dict)
    row_names: List[str] = field(default_factory=list)
    msg_bytes: int = 0
    bad: int = 0
    vtype: str = ""
    ctype: str = ""
    chart_hidden: bool = True  # charts start hidden; the header button shows them
    output_off: str = ""  # "Camera_1 RGB" when the camera's output for this stream is off
    output_checked: float = 0.0
    opened: float = field(default_factory=time.monotonic)
    no_signal: str = ""  # reason line of the NO SIGNAL picture now shown in place of the frame ("" = frames)
    no_signal_step: str = ""  # what to do about it, the card's last line
    reason_ko: str = ""  # the same reason for the Korean UI (rate text, inspector)

    def tag(self, suffix: str) -> str:
        return f"view{self.index}_{suffix}"


def interval_stats(arrivals: List[float], target_hz: int) -> Dict[str, Any]:
    """Receive-interval summary over the last WINDOW_SEC seconds (ms)."""
    if len(arrivals) < 3:
        return {}
    now = time.monotonic()
    recent = [t for t in arrivals if now - t <= WINDOW_SEC]
    if len(recent) < 3:
        return {"stale": now - arrivals[-1]}
    gaps = np.diff(np.array(recent)) * 1000.0
    out: Dict[str, Any] = {
        "rate": (len(recent) - 1) / max(1e-6, recent[-1] - recent[0]),
        "avg": float(gaps.mean()), "min": float(gaps.min()), "max": float(gaps.max()),
        "jitter": float(gaps.std()), "age": now - recent[-1],
    }
    if target_hz > 0:
        expected = 1000.0 / target_hz
        late = np.where(gaps > expected * 1.5)[0]
        out["late"] = int(late.size)
        out["late_max"] = float(gaps[late].max()) if late.size else 0.0
        out["target_ms"] = expected
    return out


# Camera settings_json key of the output each camera template sends
CAMERA_OUTPUT_KEY = {
    "Camera Compressed": "imageType_Compressed", "Camera RGB Raw": "imageType_Rgb", "Camera Depth": "imageType_Depth",
    "Camera Semantic": "imageType_Semantic", "Camera Instance": "imageType_Instance", "Camera H264": "imageType_H264",
    "Camera Bounding Box 2D": "bBOX_2D", "Camera Bounding Box 3D": "bBOX_3D",
}


SRC_H_DEFAULT, SRC_H_MIN = 225, 110


class ViewArea:
    def __init__(self, call: Callable[..., Dict[str, Any]], is_connected: Callable[[], bool],
                 get_mode: Callable[[], str] = lambda: "", get_state: Callable[[], str] = lambda: "") -> None:
        self._call = call
        self._get_mode = get_mode   # scenario mode from the app's status poll
        self._get_state = get_state  # scenario play state from the same poll
        self._changed_in_edit = False  # an interface was switched in EDIT: remind to save on leaving it
        self._src_busy: set = set()  # (column, stream name) switches still waiting for the simulator
        self._src_cells: Dict[str, Dict[str, int]] = {}
        self._is_connected = is_connected
        self.streams: List[Stream] = []
        self.views: List[Optional[View]] = [None] * MAX_VIEWS
        self.layout = "2x2"
        self.src_h = SRC_H_DEFAULT  # list height, dragged with the bar under it
        self.selected: Optional[int] = None
        self._last_inspect = 0.0
        self.width = 900
        self._pending_state: Optional[Dict[str, Any]] = None  # saved views to open once the list arrives
 # scenario state from the app's status poll ("" until the first one)

    # ---- build --------------------------------------------------------------

    def build(self, parent: int | str) -> None:
        self.tex_size = [(TEX_W, TEX_H)] * MAX_VIEWS
        self._tex_gen = 0
        with dpg.texture_registry(tag="va_texreg"):
            blank = [0.0] * (TEX_W * TEX_H * 4)
            for i in range(MAX_VIEWS):
                dpg.add_dynamic_texture(TEX_W, TEX_H, blank, tag=f"view{i}_tex")
        self.tex_tag = [f"view{i}_tex" for i in range(MAX_VIEWS)]
        self._install_lidar_mouse()
        with dpg.group(parent=parent, tag="va_outer", horizontal=True):
            with dpg.child_window(tag="va_left", border=False):
                with dpg.group(horizontal=True):
                    dpg.add_button(tag="va_btn_src", label="▲ 인터페이스 목록", callback=self._toggle_sources)
                    dpg.bind_item_theme("va_btn_src", "th_primary")
                    dpg.add_spacer(width=16)
                    dpg.add_text("배치", color=C_MUTED)
                    for key, label, _cols, _cap in LAYOUTS:
                        dpg.add_button(tag=f"va_lay_{key}", label=label, width=56,
                                       callback=lambda s, a, u: self._set_layout(u), user_data=key)
                    dpg.add_spacer(width=16)
                    dpg.add_button(tag="va_btn_freeze", label="모두 정지", callback=self._freeze_all)
                with dpg.child_window(tag="va_sources", height=self.src_h, show=True, border=True):
                    with dpg.group(horizontal=True):
                        dpg.add_text("시뮬레이터가 보내는 데이터 스트림", color=C_TEXT)
                        dpg.add_button(label="새로 고침", callback=self.refresh_sources)
                        dpg.add_text("", tag="va_src_note", color=C_FAINT)
                    with dpg.table(tag="va_src_table", header_row=True, row_background=True,
                                   policy=dpg.mvTable_SizingStretchProp, scrollY=True, height=-1,
                                   freeze_rows=1):  # the header row stays while the list scrolls
                        # Fixed widths so the state columns stay put; the name takes the rest
                        # State and its switch side by side for each of the three things a stream needs:
                        # the interface, the sensor output and a viewer here
                        for label, w in (("번호", 44), ("종류", 70), ("이름", 0), ("센서", 110), ("템플릿", 0),
                                         ("포트", 60), ("인터페이스", 100), ("켜기/끄기", 80), ("센서 출력", 100),
                                         ("켜기/끄기", 80), ("뷰어", 100), ("켜기/끄기", 80)):
                            if w:
                                dpg.add_table_column(label=label, width_fixed=True, init_width_or_weight=w)
                            else:
                                dpg.add_table_column(label=label, width_stretch=True, init_width_or_weight=1.0)
                # Drag this bar to share the height between the list and the views
                dpg.add_button(tag="va_split", label="", width=-1, height=6)
                with dpg.tooltip("va_split"):
                    dpg.add_text("끌어서 목록 / 뷰 높이 조절")
                dpg.add_text("소스를 추가하면 여기에 뷰가 생깁니다.", tag="va_empty", color=C_FAINT)
                with dpg.group(tag="va_main"):
                    with dpg.group(tag="va_grid"):
                        for row in range(GRID_ROWS):
                            with dpg.group(horizontal=True, tag=f"va_row{row}"):
                                for col in range(MAX_VIEWS // GRID_ROWS):
                                    self._build_view_frame(row * (MAX_VIEWS // GRID_ROWS) + col)
                    with dpg.child_window(tag="va_inspect", width=INSPECT_W, border=True, show=False):
                        dpg.add_text("검사: -", tag="va_ins_title", color=C_TEXT)
                        self._build_kv("va_info", INFO_ROWS)
                        dpg.add_spacer(height=4)
                        dpg.add_text(f"수신 간격 (최근 {WINDOW_SEC:.0f} s)", color=C_MUTED)
                        self._build_kv("va_int", INTERVAL_ROWS)
                        with dpg.group(tag="va_radar", show=False):
                            dpg.add_spacer(height=6)
                            dpg.add_separator()
                            with dpg.group(horizontal=True):
                                dpg.add_text("범위", color=C_MUTED)
                                dpg.add_combo(sensor_views.RANGE_CHOICES, tag="va_radar_range", width=-1,
                                              default_value="자동", callback=self._on_radar_option)
                        with dpg.group(tag="va_depth", show=False):
                            dpg.add_spacer(height=6)
                            dpg.add_separator()
                            with dpg.table(header_row=False, policy=dpg.mvTable_SizingStretchProp):
                                dpg.add_table_column(init_width_or_weight=0.9)
                                dpg.add_table_column(init_width_or_weight=1.4)
                                with dpg.table_row():
                                    dpg.add_text("색", color=C_FAINT)
                                    dpg.add_combo(camera_views.DEPTH_COLORS, tag="va_dp_color", width=-1,
                                                  callback=self._on_depth_option)
                                with dpg.table_row():
                                    dpg.add_text("값 단위", color=C_FAINT)
                                    dpg.add_combo(camera_views.DEPTH_SCALES, tag="va_dp_scale", width=-1,
                                                  callback=self._on_depth_option)
                                with dpg.table_row():
                                    dpg.add_text("최대 거리 (m)", color=C_FAINT)
                                    dpg.add_input_float(tag="va_dp_max", width=-1, step=0, format="%.0f",
                                                        on_enter=True, callback=self._on_depth_option)
                        with dpg.group(tag="va_lidar", show=False):
                            dpg.add_spacer(height=6)
                            dpg.add_separator()
                            self._build_kv_inputs()
                        dpg.add_spacer(height=6)
                        dpg.add_separator()
                        dpg.add_text("동작", color=C_MUTED)
                        dpg.add_button(tag="va_btn_freeze_one", label="프레임 정지", width=-1,
                                       callback=self._toggle_freeze_selected)
                        dpg.add_button(tag="va_btn_save", label="프레임 저장 (PNG)", width=-1, callback=self._save_selected)
                        dpg.add_button(label="뷰 닫기", width=-1, callback=lambda: self.close_view(self.selected))
        # The inspector is a property panel on the far right, full height of the area.
        dpg.move_item("va_inspect", parent="va_outer")
        with dpg.viewport_drawlist(front=True):
            dpg.draw_rectangle((0, 0), (0, 0), tag="va_dropbar", color=(255, 200, 60), fill=(255, 200, 60),
                               show=False)
        self._set_layout("2x2")

    def _build_kv_inputs(self) -> None:
        with dpg.table(header_row=False, policy=dpg.mvTable_SizingStretchProp):
            dpg.add_table_column(init_width_or_weight=0.9)
            dpg.add_table_column(init_width_or_weight=1.4)
            with dpg.table_row():
                dpg.add_text("범위 (m)", color=C_FAINT)
                dpg.add_input_float(tag="va_li_range", width=-1, step=0, format="%.0f", on_enter=True,
                                    callback=self._on_lidar_option)
            with dpg.table_row():
                dpg.add_text("색", color=C_FAINT)
                dpg.add_combo(sensor_views.LIDAR_COLORS, tag="va_li_color", width=-1,
                              callback=self._on_lidar_option)
            with dpg.table_row():
                dpg.add_text("최대 점 수", color=C_FAINT)
                dpg.add_input_int(tag="va_li_max", width=-1, step=0, on_enter=True,
                                  callback=self._on_lidar_option)

    def _on_depth_option(self) -> None:
        v = self.views[self.selected] if self.selected is not None else None
        if v is None or not isinstance(v.receiver, camera_views.DepthStream):
            return
        rx = v.receiver
        rx.color = dpg.get_value("va_dp_color")
        rx.scale = dpg.get_value("va_dp_scale")
        rx.max_m = max(1.0, float(dpg.get_value("va_dp_max")))

    def _on_lidar_option(self) -> None:
        v = self.views[self.selected] if self.selected is not None else None
        if v is None or not isinstance(v.receiver, sensor_views.LidarStream):
            return
        rx = v.receiver
        rx.range_m = max(5.0, float(dpg.get_value("va_li_range")))
        rx.color = dpg.get_value("va_li_color")
        rx.max_points = int(dpg.get_value("va_li_max"))
        rx.set_view(rx.view)  # camera distance follows the range

    @staticmethod
    def _build_kv(prefix: str, keys: List[str]) -> None:
        with dpg.table(header_row=False, policy=dpg.mvTable_SizingStretchProp):
            dpg.add_table_column(init_width_or_weight=0.9)
            dpg.add_table_column(init_width_or_weight=1.4)
            for n, key in enumerate(keys):
                with dpg.table_row():
                    dpg.add_text(key, color=C_FAINT, tag=f"{prefix}k{n}")
                    dpg.add_text("-", tag=f"{prefix}{n}", wrap=0)  # long values wrap inside the cell

    def _install_lidar_mouse(self) -> None:
        self._drag_slot: Optional[int] = None
        self._drag_prev = (0.0, 0.0)
        with dpg.handler_registry():
            dpg.add_mouse_drag_handler(button=dpg.mvMouseButton_Left, threshold=1,
                                       callback=lambda s, a: self._lidar_drag(a, "orbit"))
            dpg.add_mouse_drag_handler(button=dpg.mvMouseButton_Right, threshold=1,
                                       callback=lambda s, a: self._lidar_drag(a, "pan"))
            dpg.add_mouse_release_handler(callback=lambda: setattr(self, "_drag_slot", None))
            dpg.add_mouse_wheel_handler(callback=lambda s, a: self._lidar_wheel(a))
            dpg.add_mouse_double_click_handler(button=dpg.mvMouseButton_Left,
                                               callback=lambda: self._lidar_reset())

    def _on_radar_option(self) -> None:
        v = self.views[self.selected] if self.selected is not None else None
        if v is not None and isinstance(v.receiver, sensor_views.RadarStream):
            v.receiver.range_choice = dpg.get_value("va_radar_range")
            if v.receiver.view is not None:
                v.receiver._update_range(v.receiver._points(v.receiver.view))
            v.receiver.redraw()

    def _hovered_lidar(self) -> Optional[View]:
        for v in self.views:
            if v is not None and getattr(v.receiver, "is_3d", False) \
                    and dpg.is_item_shown(v.tag("img")) and dpg.is_item_hovered(v.tag("img")):
                return v
        return None

    def _lidar_drag(self, app_data: Any, kind: str) -> None:
        _, ax, ay = app_data
        if self._drag_slot is None:
            v = self._hovered_lidar()
            if v is None:
                return
            self._drag_slot, self._drag_prev = v.index, (0.0, 0.0)
        v = self.views[self._drag_slot]
        if v is None or not getattr(v.receiver, "is_3d", False):
            return
        dx, dy = ax - self._drag_prev[0], ay - self._drag_prev[1]
        self._drag_prev = (ax, ay)
        rx = v.receiver
        # Screen pixels to canvas pixels: the image is drawn img_h tall for a canvas of CANVAS_H
        k = sensor_views.LIDAR_CANVAS_H / max(1, getattr(v, "img_h", sensor_views.LIDAR_CANVAS_H))
        if kind == "orbit":
            rx.camera = rx.camera.orbit(*camera3d.drag_to_orbit(dx, dy))
        else:
            rx.camera = rx.camera.pan(camera3d.pan_world_delta(dx * k, dy * k, rx.camera,
                                                               sensor_views.LIDAR_CANVAS_H))
        rx.redraw()

    def _lidar_wheel(self, delta: Any) -> None:
        v = self._hovered_lidar()
        if v is not None:
            v.receiver.camera = v.receiver.camera.zoom(camera3d.wheel_to_zoom(delta))
            v.receiver.redraw()

    def _lidar_reset(self) -> None:
        v = self._hovered_lidar()
        if v is not None:
            v.receiver.reset_camera()

    def _build_view_frame(self, i: int) -> None:
        with dpg.child_window(tag=f"view{i}_box", width=420, height=280, border=True, show=False):
            with dpg.group(horizontal=True):
                dpg.add_button(tag=f"view{i}_title", label="-", callback=lambda s, a, u: self.select(u), user_data=i)
                # Drag the title between two views to move it there (a bar shows where; _tick_view_drag)
                with dpg.drag_payload(parent=f"view{i}_title", drag_data=i, payload_type="va_view"):
                    dpg.add_text("", tag=f"view{i}_dragname")
                dpg.add_text("●", tag=f"view{i}_dot", color=C_FAINT)
                dpg.add_text("-", tag=f"view{i}_rate", color=C_MUTED)
                dpg.add_spacer(width=12)
                dpg.add_text("View", color=C_FAINT)
                dpg.add_combo([], tag=f"view{i}_vtype", width=120,
                              callback=lambda s, a, u: self._set_vtype(u, a), user_data=i)
                dpg.add_button(tag=f"view{i}_cbtn", label="차트 숨기기",
                               callback=lambda s, a, u: self._toggle_chart(u), user_data=i)
            dpg.add_image(f"view{i}_tex", tag=f"view{i}_img", width=400, height=225)
            with dpg.table(tag=f"view{i}_tbl", header_row=True, row_background=True, scrollY=True,
                           policy=dpg.mvTable_SizingStretchProp, height=225, show=False):
                dpg.add_table_column(label="필드", init_width_or_weight=NAME_COL_SHARE)
                dpg.add_table_column(label="타입", init_width_or_weight=0.18)
                dpg.add_table_column(label="값", init_width_or_weight=1.0 - NAME_COL_SHARE - 0.18)
            with dpg.group(horizontal=True, tag=f"view{i}_crow"):
                dpg.add_text("Chart", color=C_FAINT)
                dpg.add_combo([], tag=f"view{i}_ctype", width=130,
                              callback=lambda s, a, u: self._set_ctype(u, a), user_data=i)
                dpg.add_text("", tag=f"view{i}_cnote", color=C_FAINT)
            with dpg.plot(tag=f"view{i}_plot", height=120, width=-1, no_menus=True, no_box_select=True,
                          no_mouse_pos=True, show=False):
                dpg.add_plot_axis(dpg.mvXAxis, tag=f"view{i}_px", label="초 전", no_gridlines=True)
                with dpg.plot_axis(dpg.mvYAxis, tag=f"view{i}_py"):
                    dpg.add_line_series([], [], tag=f"view{i}_s1")
                    dpg.add_line_series([], [], tag=f"view{i}_s2")
                    dpg.add_line_series([], [], tag=f"view{i}_s3")
            dpg.add_table(tag=f"view{i}_list", header_row=True, row_background=True, scrollY=True,
                          policy=dpg.mvTable_SizingStretchSame, height=120, show=False, borders_innerV=True)
            # Last child, placed at a fixed spot at the right edge (_apply_views): text changes in the
            # header cannot move it
            dpg.add_button(tag=f"view{i}_close", label="x", width=30,
                           callback=lambda s, a, u: self.close_view(u), user_data=i)
            with dpg.item_handler_registry(tag=f"view{i}_handlers"):
                dpg.add_item_clicked_handler(callback=lambda s, a, u: self.select(u), user_data=i)
            dpg.bind_item_handler_registry(f"view{i}_img", f"view{i}_handlers")

    # ---- sources ------------------------------------------------------------

    # ---- saved state (user_state) ---------------------------------------------

    # Receiver options kept per view (LiDAR / depth / radar display settings)
    RX_OPTIONS = ("range_m", "color", "max_points", "scale", "max_m", "range_choice")

    def _ordered_slots(self) -> List[int]:
        """Open view slots in display order (dragging a title reorders them)."""
        order = getattr(self, "_order", [])
        open_slots = [i for i, v in enumerate(self.views) if v]
        return sorted(open_slots, key=lambda i: order.index(i) if i in order else len(order) + i)

    def _move_view(self, src: int, to: int) -> None:
        """Move view src to position to among the shown order (counted before src is taken out)."""
        order = self._ordered_slots()
        if src not in order:
            return
        at = order.index(src)
        order.remove(src)
        order.insert(to - 1 if to > at else to, src)
        self._order = order
        self._apply_views()

    def _view_boxes(self) -> List[tuple]:
        """(slot, x0, y0, x1, y1) of the shown views. Child windows report no rectangle, so each box is
        placed from its title button (top-left, inside the box padding) and the size the layout gave it."""
        w, h = getattr(self, "_box_size", (0, 0))
        out = []
        for slot in self._ordered_slots():
            tag = f"view{slot}_title"
            if not dpg.is_item_shown(f"view{slot}_box") or not dpg.is_item_visible(tag):
                continue
            x, y = dpg.get_item_rect_min(tag)
            out.append((slot, x - 8, y - 8, x - 8 + w, y - 8 + h))
        return out

    def _tick_view_drag(self) -> None:
        """Dragging a view title shows a bar in the gap where the view would go; release drops it there."""
        down = dpg.is_mouse_button_down(dpg.mvMouseButton_Left)
        mx, my = dpg.get_mouse_pos(local=False)
        drag = getattr(self, "_vdrag", None)
        if down and drag is None and not getattr(self, "_vdrag_down", False):
            hit = next((i for i in range(MAX_VIEWS) if self.views[i] and dpg.is_item_hovered(f"view{i}_title")), None)
            self._vdrag = {"src": hit, "from": (mx, my), "to": None} if hit is not None else None
        self._vdrag_down = down
        drag = getattr(self, "_vdrag", None)
        if drag is None:
            return
        if down:
            fx, fy = drag["from"]
            if abs(mx - fx) + abs(my - fy) < 6:
                return  # a click, not a drag yet
            boxes = self._view_boxes()
            order = [b[0] for b in boxes]
            hit = next((b for b in boxes if b[1] <= mx < b[3] and b[2] <= my < b[4]), None)
            bar = None
            if hit:
                slot, x0, y0, x1, y1 = hit
                after = mx >= (x0 + x1) / 2
                drag["to"] = order.index(slot) + (1 if after else 0)
                x = x1 + 4 if after else x0 - 4
                bar = ((x - 3, y0), (x + 3, y1))
            else:
                drag["to"] = None
            if bar and drag["to"] not in (order.index(drag["src"]), order.index(drag["src"]) + 1):
                dpg.configure_item("va_dropbar", pmin=bar[0], pmax=bar[1], show=True)
            else:
                dpg.configure_item("va_dropbar", show=False)
            return
        # Released
        dpg.configure_item("va_dropbar", show=False)
        self._vdrag = None
        if drag["to"] is not None:
            self._move_view(drag["src"], drag["to"])

    def export_state(self) -> Dict[str, Any]:
        views = []
        for v in (self.views[i] for i in self._ordered_slots()):
            if v is None:
                continue
            rx = {k: getattr(v.receiver, k) for k in self.RX_OPTIONS
                  if isinstance(getattr(v.receiver, k, None), (int, float, str))}
            views.append({"name": v.stream.name, "vtype": v.vtype, "ctype": v.ctype,
                          "chart_hidden": v.chart_hidden, "rx": rx})
        sel = self.views[self.selected] if self.selected is not None else None
        return {"layout": self.layout, "views": views, "selected": sel.stream.name if sel else "",
                "sources": bool(dpg.does_item_exist("va_sources") and dpg.is_item_shown("va_sources")),
                "sources_h": self.src_h}

    def restore_state(self, state: Optional[Dict[str, Any]]) -> None:
        """Close the views and reopen the saved ones (by network name) when the list next arrives."""
        self.stop_all()
        self._pending_state = state or {}
        self.src_h = int(self._pending_state.get("sources_h", SRC_H_DEFAULT) or SRC_H_DEFAULT)
        self._set_layout(self._pending_state.get("layout", "2x2"))
        if self._pending_state.get("sources", True) != dpg.is_item_shown("va_sources"):
            self._toggle_sources()
        if self._is_connected():
            self.refresh_sources()

    def _restore_pending(self) -> None:
        state, self._pending_state = self._pending_state, None
        if not state or not state.get("views"):
            return
        by_name = {st.name: st for st in self.streams}
        missing = []
        for saved in state["views"]:
            st = by_name.get(saved.get("name", ""))
            if st is None or any(v is not None and v.stream.name == st.name for v in self.views):
                missing.append(saved.get("name", "?"))
                continue
            self.add_view(st)
            view = next((v for v in self.views if v is not None and v.stream.name == st.name), None)
            if view is None:
                continue
            for k, val in (saved.get("rx") or {}).items():
                if k in self.RX_OPTIONS and hasattr(view.receiver, k):
                    setattr(view.receiver, k, val)
            vts, cts = view_types(st), chart_types(st)
            if saved.get("vtype") in vts:
                dpg.set_value(view.tag("vtype"), saved["vtype"])
                self._set_vtype(view.index, saved["vtype"])
            if saved.get("ctype") in cts:
                dpg.set_value(view.tag("ctype"), saved["ctype"])
                self._set_ctype(view.index, saved["ctype"])
            view.chart_hidden = bool(saved.get("chart_hidden", True))
        self._set_layout(state.get("layout", self.layout))
        sel = next((v.index for v in self.views if v is not None and v.stream.name == state.get("selected")), None)
        if sel is not None:
            self.selected = sel
        self._apply_views()
        self._fill_sources(self.streams)
        if missing:
            log_store.info("보기", f"저장된 뷰 중 지금 없는 것은 열지 않았습니다: {', '.join(missing)}")

    def _toggle_sources(self) -> None:
        show = not dpg.is_item_shown("va_sources")
        dpg.configure_item("va_sources", show=show)
        dpg.configure_item("va_btn_src", label="▲ 인터페이스 목록" if show else "▼ 인터페이스 목록")
        if show:
            self.refresh_sources()
        self._apply_views()

    def refresh_sources(self, quiet: bool = False) -> None:
        """Reload the stream list. quiet: a background check that rebuilds the table only when
        something changed (a reload in the simulator resets interfaces and camera outputs)."""
        if not self._is_connected():
            if not quiet:
                dpg.set_value("va_src_note", "연결되어 있지 않습니다")
            return
        if not quiet:
            dpg.set_value("va_src_note", "불러오는 중…")

        def work() -> List[Stream]:
            nets = self._call("ListNetworks").get("networks", [])
            try:
                self._edit_mode = self._call("GetScenarioStatus").get("mode") == "SCENARIO_MODE_EDIT"
            except Exception:
                self._edit_mode = False
            # The simulator's own templates (GetNetworkTemplates include_content); an older simulator refuses the fields and the
            # local files stand in
            names = sorted({n.get("template_name", "") for n in nets} - {""})
            try:
                got = self._call("GetNetworkTemplates", include_content=True, names=names).get("templates", [])
                kept = stream_types.use_simulator_templates(got)
                odd = [n for n in names if stream_types.differs_from_local(n)]
                if not quiet:  # the 5 s background check would repeat this line
                    ui_queue.post(lambda k=kept, o=odd: (
                        log_store.info("보기", f"시뮬레이터 템플릿 {k}개 사용"),
                        o and log_store.warn("보기", f"로컬 템플릿과 필드가 다름: {', '.join(o)} (시뮬레이터 것을 사용)")))
            except Exception as exc:
                if not quiet:
                    ui_queue.post(lambda e=exc: log_store.info("보기", f"시뮬레이터 템플릿 원문 없음, 로컬 파일 사용 ({e})"))
            out = []
            for n in nets:
                if n.get("direction") != "NETWORK_DIRECTION_SEND" or n.get("protocol") != "NETWORK_PROTOCOL_UDP":
                    continue
                addr = n.get("address") or {}
                out.append(Stream(name=n.get("name", ""), template=n.get("template_name", ""),
                                  port=int(addr.get("port", 0)), ip=addr.get("ip", ""),
                                  hz=int(n.get("hz", 0)), active=bool(n.get("active")),
                                  entities=list(n.get("entity_ids", []))))
            self._read_outputs(out)
            return out

        def worker() -> None:
            try:
                streams = work()
            except Exception as exc:
                # In the lobby no suite is open, so the simulator refuses with NOTHING_LOADED; the list fills
                # itself every few seconds until one is, so this is a state, not an error
                if "NOTHING_LOADED" in str(exc):
                    ui_queue.post(lambda: dpg.set_value("va_src_note", "Suite 를 열면 스트림이 표시됩니다"))
                    return
                if quiet:
                    return  # the background check stays silent; the next one tries again
                ui_queue.post(lambda e=exc: (dpg.set_value("va_src_note", f"실패: {e}"),
                                             log_store.error("보기", f"ListNetworks 실패: {e}")))
                return
            if quiet and self._list_key(streams) == self._list_key(self.streams):
                return
            ui_queue.post(lambda s=streams: (self._fill_sources(s), self._restore_pending()))
        threading.Thread(target=worker, daemon=True).start()

    @staticmethod
    def _list_key(streams: List[Stream]) -> list:
        return [(s.name, s.template, s.port, s.active, s.output_off, tuple(s.entities)) for s in streams]

    def _read_outputs(self, streams: List[Stream]) -> None:
        """Mark camera streams whose camera does not make that output (settings_json key false).
        An interface on with its output off sends nothing, and the list said only "활성"."""
        cache: Dict[str, Dict[str, Any]] = {}
        for st in streams:
            key = CAMERA_OUTPUT_KEY.get(stream_types.RENAMED.get(st.template, st.template))
            if not key:
                continue
            st.output_key = key
            off = []
            for cam in st.entities:
                if cam not in cache:
                    try:
                        cfg = self._call("GetEntitySettings", entity_id=cam).get("sensor_config") or {}
                        cache[cam] = json.loads(cfg.get("settings_json") or "{}")
                    except Exception:
                        cache[cam] = {}
                if cache[cam].get(key, True) is False:
                    off.append(cam)
            st.output_off = ", ".join(off)

    def _select_src(self, name: str) -> None:
        self._src_selected = name
        self._paint_src_selection()

    def _paint_src_selection(self) -> None:
        sel = getattr(self, "_src_selected", "")
        rows = dpg.get_item_children("va_src_table", 1) or []
        for i, row in enumerate(rows):
            if row == self._src_rows.get(sel):
                dpg.highlight_table_row("va_src_table", i, (38, 56, 92))
            else:
                dpg.unhighlight_table_row("va_src_table", i)

    @staticmethod
    def _src_shape(streams: List[Stream]) -> list:
        """What the rows are made of; while it stays the same the rows are updated in place."""
        return [(s.name, s.kind, s.template, s.port, tuple(s.entities), bool(s.output_key)) for s in streams]

    def _fill_sources(self, streams: List[Stream]) -> None:
        # Rows are rebuilt only when the list itself changes. Rebuilding under the mouse lost clicks
        # (a press on a button that was deleted before the release) and once doubled them, so state
        # changes only relabel the cells that already exist.
        self.streams = streams
        if self._src_shape(streams) != getattr(self, "_src_shape_built", None) or not self._src_cells:
            self._build_src_rows(streams)
        self._update_src_rows()

    def _build_src_rows(self, streams: List[Stream]) -> None:
        dpg.delete_item("va_src_table", children_only=True, slot=1)
        self._src_rows: Dict[str, int] = {}
        self._src_cells: Dict[str, Dict[str, int]] = {}
        self._src_shape_built = self._src_shape(streams)
        for no, st in enumerate(streams, 1):
            # Explicit parents only: callbacks run on DearPyGui's own thread, and the implicit container
            # stack is shared with the UI loop, so rows could land in another table (the log)
            row = dpg.add_table_row(parent="va_src_table")
            dpg.add_text(str(no), color=C_FAINT, parent=row)
            self._src_rows[st.name] = row
            # A click on the row's text selects it (highlighted); buttons keep their own clicks
            c: Dict[str, int] = {}
            for n, text in enumerate((st.kind, st.name, ", ".join(st.entities) or "-", st.template, str(st.port))):
                t = dpg.add_text(text, parent=row)
                if n == 0:
                    c["first"] = t  # its top edge locates the row for a click anywhere on it
            # Two settings, both needed for data: the interface (network setting, EDIT mode only) and
            # the sensor's output option (settings_json, any mode). Each column shows and switches one.
            c["if_text"] = dpg.add_text("", parent=row)
            with dpg.group(horizontal=True, parent=row):
                c["if_btn"] = dpg.add_button(label="", small=True, width=48,
                                             callback=lambda s, a, u: self._set_active(u), user_data=st.name)
                with dpg.tooltip(c["if_btn"]):
                    c["if_tip"] = dpg.add_text("")
            c["out_text"] = dpg.add_text("-", color=C_FAINT, parent=row)
            with dpg.group(horizontal=True, parent=row):
                if st.output_key:
                    with dpg.tooltip(c["out_text"]):
                        c["out_tip"] = dpg.add_text("")
                    c["out_btn"] = dpg.add_button(label="", small=True, width=48,
                                                  callback=lambda s, a, u: self._set_output(u), user_data=st.name)
                    with dpg.tooltip(c["out_btn"]):
                        dpg.add_text("센서 속성이라 모드와 관계없이 바꿀 수 있습니다")
            c["view_text"] = dpg.add_text("-", color=C_FAINT, parent=row)
            with dpg.group(horizontal=True, parent=row):
                if st.supported:
                    c["view_btn"] = dpg.add_button(label="", small=True, width=48,
                                                   callback=lambda s, a, u: self._toggle_view(u), user_data=st.name)
            self._src_cells[st.name] = c

    def _update_src_rows(self) -> None:
        edit = getattr(self, "_edit_mode", False)
        busy = self._src_busy
        open_ports = {v.stream.port for v in self.views if v}
        for st in self.streams:
            c = self._src_cells.get(st.name)
            if not c:
                continue
            dpg.configure_item(c["if_text"], color=C_PASS if st.active else C_FAINT)
            dpg.set_value(c["if_text"], "● 활성" if st.active else "○ 비활성")
            wait = ("if", st.name) in busy
            dpg.configure_item(c["if_btn"], label="…" if wait else ("끄기" if st.active else "켜기"),
                               enabled=edit and not wait)
            dpg.set_value(c["if_tip"], "인터페이스 설정 (Activate)" +
                          ("" if edit else "\n편집 모드에서만 바꿀 수 있습니다 (상단 [편집])"))
            if st.output_key:
                on = not st.output_off
                dpg.configure_item(c["out_text"], color=C_PASS if on else C_WARN)
                dpg.set_value(c["out_text"], "● 켜짐" if on else "○ 꺼짐")
                dpg.set_value(c["out_tip"], f"센서 속성 {st.output_key}" +
                              ("" if on else f"\n{st.output_off} 이 이 데이터를 만들지 않아 보낼 것이 없습니다"))
                wait = ("out", st.name) in busy
                dpg.configure_item(c["out_btn"], label="…" if wait else ("끄기" if on else "켜기"), enabled=not wait)
            if st.supported:
                shown = st.port in open_ports
                dpg.set_value(c["view_text"], "● 표시 중" if shown else "○ 꺼짐")
                dpg.configure_item(c["view_text"], color=C_ACCENT if shown else C_FAINT)
                dpg.configure_item(c["view_btn"], label="끄기" if shown else "켜기")
        self._paint_src_selection()
        n_cam = sum(1 for s in self.streams if s.supported)
        dpg.set_value("va_src_note", f"{len(self.streams)}개 · 표시 가능 {n_cam}개")

    def _stream(self, name: str) -> Optional[Stream]:
        return next((s for s in self.streams if s.name == name), None)

    def _toggle_view(self, name: str) -> None:
        """Viewer on adds a view of the stream; off closes it."""
        st = self._stream(name)
        if st is None:
            return
        slot = next((i for i, v in enumerate(self.views) if v and v.stream.port == st.port), None)
        if slot is None:
            self.add_view(st)
        else:
            self.close_view(slot)

    def _set_active(self, name: str) -> None:
        """Switch one interface (EDIT mode only). Only that row's button waits; the others stay usable."""
        stream = self._stream(name)
        if stream is None or ("if", name) in self._src_busy:
            return
        active = not stream.active
        self._src_busy.add(("if", name))
        self._update_src_rows()
        word = "활성" if active else "비활성"

        def worker() -> None:
            try:
                self._call("UpdateNetwork", name=name, set_active=True, active=active)
            except Exception as exc:
                msg = ("편집 모드에서만 바꿀 수 있습니다" if "WRONG_MODE" in str(exc) else str(exc))
                ui_queue.post(lambda m=msg: log_store.warn("보기", f"{name} {word} 실패: {m}"))
            else:
                self._changed_in_edit = True
                ui_queue.post(lambda: log_store.info("보기", f"{name} → {word}"))
            ui_queue.post(lambda: self._src_done(("if", name)))
        threading.Thread(target=worker, daemon=True).start()

    def _set_output(self, name: str) -> None:
        """Switch the stream's camera output (sensor settings_json key); works in any mode."""
        stream = self._stream(name)
        if stream is None or not stream.output_key or ("out", name) in self._src_busy:
            return
        on, key = bool(stream.output_off), stream.output_key
        self._src_busy.add(("out", name))
        self._update_src_rows()
        word = "켬" if on else "끔"

        def worker() -> None:
            for cam in stream.entities:
                try:
                    self._call("SetEntitySettings", entity_id=cam,
                               sensor_config={"settings_json": json.dumps({key: on})})
                    ui_queue.post(lambda c=cam: log_store.info("보기", f"{c} 출력 {word}: {key}"))
                except Exception as exc:
                    ui_queue.post(lambda c=cam, e=exc: log_store.warn("보기", f"{c} 출력 {key} 실패: {e}"))
            ui_queue.post(lambda: self._src_done(("out", name)))
        threading.Thread(target=worker, daemon=True).start()

    def _src_done(self, job: tuple) -> None:
        self._src_busy.discard(job)
        self.refresh_sources()   # the list shows the simulator's state either way

    # ---- views --------------------------------------------------------------

    def add_view(self, stream: Stream) -> None:
        slot = next((i for i, v in enumerate(self.views) if v is None), None)
        if slot is None:
            log_store.warn("보기", f"뷰는 최대 {MAX_VIEWS}개입니다. 하나를 닫고 추가하세요.")
            return
        view = View(index=slot, stream=stream)
        try:
            view.receiver = self._make_receiver(view)
            view.receiver.start()
        except Exception as exc:
            log_store.error("보기", f"{stream.name} 수신 시작 실패 (포트 {stream.port}): {exc}")
            return
        self.views[slot] = view
        diag.write(f"view open slot{slot} {stream.name} ({stream.template}) port {stream.port}")
        self._order = [i for i in self._ordered_slots() if i != slot] + [slot]  # a new view goes last
        dpg.set_value(f"view{slot}_dragname", stream.name)
        vts, cts = view_types(stream), chart_types(stream)
        view.vtype, view.ctype = vts[0], cts[0]
        if isinstance(view.receiver, sensor_views.RadarStream):
            view.vtype = "위"
        dpg.configure_item(view.tag("vtype"), items=vts, default_value=view.vtype)
        dpg.configure_item(view.tag("ctype"), items=cts, default_value=view.ctype)
        dpg.set_value(view.tag("cnote"), "")
        view.list_cols = None  # type: ignore[attr-defined]
        dpg.delete_item(view.tag("list"), children_only=True)
        dpg.set_value(view.tag("s1"), [[], []])
        dpg.set_value(view.tag("s2"), [[], []])
        dpg.set_value(view.tag("s3"), [[], []])
        dpg.configure_item(view.tag("title"), label=f"{stream.name}")
        dpg.delete_item(view.tag("tbl"), children_only=True, slot=1)
        dpg.set_value(view.tag("rate"), "대기")
        log_store.info("보기", f"{stream.name} 수신 시작 · UDP {stream.port} · {stream_types.LABELS.get(stream.stype, stream.template)}")
        if self.selected is None:
            self.selected = slot
        if self.layout == "1":
            self.selected = slot
        else:
            # A grid too small for the open views grows to the next one that holds them all
            count = sum(1 for v in self.views if v)
            if count > self._layout_cap():
                self.layout = next(k for k, _l, _c, cap in LAYOUTS if cap >= count and k != "1")
                self._bind_layout_buttons()
        self._apply_views()
        self._fill_sources(self.streams)

    def _set_vtype(self, slot: int, vtype: str) -> None:
        view = self.views[slot]
        if view is None:
            return
        view.vtype = vtype
        rx = view.receiver
        if isinstance(rx, (sensor_views.RadarStream, sensor_views.LidarStream)):
            rx.set_view(vtype)

    def _toggle_chart(self, slot: int) -> None:
        view = self.views[slot]
        if view is not None:
            view.chart_hidden = not view.chart_hidden
            self._apply_views()

    def _set_ctype(self, slot: int, ctype: str) -> None:
        view = self.views[slot]
        if view is None:
            return
        view.ctype = ctype
        for k in ("s1", "s2", "s3"):
            dpg.set_value(view.tag(k), [[], []])
        self._apply_views()
        self._update_chart(view, interval_stats(list(view.arrivals), view.stream.hz))

    def _update_chart(self, view: View, stats: Dict[str, Any]) -> None:
        """Chart part of a cell; called twice a second."""
        if view.ctype == CHART_LIST:
            if not view.frozen and isinstance(view.receiver, (sensor_views.RadarStream, camera_views.BBoxStream)):
                summary, cols, rows = view.receiver.list_table()
                tbl = view.tag("list")
                if cols != getattr(view, "list_cols", None):
                    dpg.delete_item(tbl, children_only=True)
                    for c in cols:
                        dpg.add_table_column(label=c, parent=tbl)
                    view.list_cols = cols  # type: ignore[attr-defined]
                dpg.delete_item(tbl, children_only=True, slot=1)
                for r in rows:
                    row = dpg.add_table_row(parent=tbl)
                    for cell in r:
                        dpg.add_text(cell, parent=row)
                dpg.set_value(view.tag("cnote"), summary)
            return
        if view.ctype == CHART_RATE:
            with view.lock:
                arrivals = np.array(view.arrivals, dtype=np.float64)
            now = time.monotonic()
            arrivals = arrivals[arrivals > now - WINDOW_SEC]
            if arrivals.size >= 2:
                xs = (arrivals[1:] - now).tolist()
                ys = (np.diff(arrivals) * 1000.0).tolist()
                dpg.set_value(view.tag("s1"), [xs, ys])
                target = 1000.0 / view.stream.hz if view.stream.hz else 0.0
                dpg.set_value(view.tag("s2"), [[-WINDOW_SEC, 0.0], [target, target]] if target else [[], []])
                avg = float(np.mean(ys))
                dpg.set_value(view.tag("s3"), [[-WINDOW_SEC, 0.0], [avg, avg]])
                top = max(max(ys), target) * 1.2
                dpg.set_axis_limits(view.tag("py"), 0.0, max(1.0, top))
                note = f"수신 간격 ms · 평균 {avg:.1f} ms ({1000.0 / avg:.1f} Hz, 초록)"
                if target:
                    note += f" · 목표 {target:.1f} ms (주황)"
                dpg.set_value(view.tag("cnote"), note)
            dpg.set_axis_limits(view.tag("px"), -WINDOW_SEC, 0.0)
            return
        if view.ctype == CHART_POINTS and isinstance(view.receiver, sensor_views.LidarStream):
            hist = list(view.receiver.history)
            now = time.monotonic()
            hist = [h for h in hist if h[0] > now - WINDOW_SEC]
            if hist:
                dpg.set_value(view.tag("s1"), [[h[0] - now for h in hist], [float(h[1]) for h in hist]])
                dpg.set_value(view.tag("s2"), [[h[0] - now for h in hist], [h[2] * max(h[1] for h in hist)
                                                                            for h in hist]])
                dpg.set_axis_limits(view.tag("py"), 0.0, max(1.0, max(h[1] for h in hist) * 1.2))
                dpg.set_value(view.tag("cnote"), "점 수 · 아래 선 = 손실률 (같은 축 비율)")
            dpg.set_axis_limits(view.tag("px"), -WINDOW_SEC, 0.0)

    def _make_receiver(self, view: View) -> Any:
        st = view.stream
        on_img = lambda img, extra, v=view: self._on_frame(v, img, extra)
        t = st.stype
        if t == stream_types.LIDAR:
            return sensor_views.LidarStream(st.port, st.tmpl_path, on_img)
        if t in RADAR_TYPES:
            return sensor_views.RadarStream(st.port, st.tmpl_path, t == stream_types.RADAR_DETECTIONS, on_img)
        if t in BBOX_TYPES:
            return camera_views.BBoxStream(st.port, st.tmpl_path or resolve_template_path(f"{st.template}.tmpl"),
                                           t == stream_types.BBOX_3D,
                                           lambda rows, _h, n, v=view: self._on_boxes(v, rows, n))
        if not st.is_camera:
            return MessageReceiver(st.port, st.tmpl_path, lambda m, n, v=view: self._on_message(v, m, n))
        if t == stream_types.RGB:
            rx = CameraReceiver(ip="0.0.0.0", port=st.port, show=False,
                                on_frame=lambda f, v=view: self._on_frame(
                                    v, f, f"{rx.last_format} · {camera_views.size_text(rx.last_size)}"))
            return rx
        if t == stream_types.H264:
            return CameraH264Receiver(ip="0.0.0.0", port=st.port,
                                      on_frame=lambda f, info, v=view: self._on_frame(v, f, ""))
        if t == stream_types.RTP_VIDEO:
            return CameraRtpReceiver(ip="0.0.0.0", port=st.port, on_frame=lambda f, info, v=view: self._on_frame(
                v, f, f"{info['codec']} · {info['width']}x{info['height']} · {info['mbps']:.1f} Mbps"
                      + (f" · 손실 {info['lost']}" if info['lost'] else "")))
        if t == stream_types.DEPTH:
            # The depth map becomes an image only when the view draws it
            return camera_views.DepthStream(
                st.port, lambda raw, extra, render, v=view: self._on_frame(v, raw, extra, overlay=render))
        # RGB Raw has the Semantic / Instance layout (image_size, step, BGRA8 image_data)
        if t in (stream_types.SEMANTIC, stream_types.INSTANCE, stream_types.RGB_RAW):
            return camera_views.SegmentationStream(st.port, stream_types.LABELS[t],
                                                   lambda f, extra, v=view: self._on_frame(v, f, extra))
        return CameraSensorReceiver(ip="0.0.0.0", port=st.port, tmpl_path=st.tmpl_path or resolve_template_path(TPL_RGB_BBOX),
                                    on_packet=lambda p, v=view: self._on_bbox(v, p))

    def close_view(self, slot: Optional[int]) -> None:
        if slot is None or self.views[slot] is None:
            return
        view = self.views[slot]
        diag.write(f"view close slot{slot} {view.stream.name}")
        try:
            view.receiver.stop()
        except Exception:
            pass
        self.views[slot] = None
        log_store.info("보기", f"{view.stream.name} 수신 중지")
        if self.selected == slot:
            self.selected = next((i for i, v in enumerate(self.views) if v), None)
        self._apply_views()
        self._fill_sources(self.streams)

    def message_on_port(self, port: int) -> Optional[Dict[str, Any]]:
        """Latest decoded message of an open message view on this port (None if none is open)."""
        for v in self.views:
            if v is not None and not v.stream.is_image and v.stream.port == port:
                return v.message or {}
        return None

    def stop_all(self) -> None:
        for i in range(MAX_VIEWS):
            self.close_view(i)

    def select(self, slot: int) -> None:
        if self.views[slot] is not None:
            self.selected = slot
            self._apply_views()

    # ---- frames (receiver threads) -----------------------------------------

    def _on_message(self, view: View, message: Optional[Dict[str, Any]], size: int) -> None:
        now = time.monotonic()
        with view.lock:
            view.arrivals.append(now)
            view.frames += 1
            view.msg_bytes = size
            if message is None:
                view.bad += 1
                return
            if not view.frozen:
                view.message = message
        if view.frozen or now - view.last_draw < MSG_DRAW_INTERVAL:
            return
        view.last_draw = now
        ui_queue.post(lambda v=view: self._show_message(v))

    def _show_message(self, view: View) -> None:
        if self.views[view.index] is not view or view.message is None:
            return
        rows = view.message.get("field_list", [])
        names = [r["variable_name"] for r in rows]
        tbl = view.tag("tbl")
        if names != view.row_names:
            dpg.delete_item(tbl, children_only=True, slot=1)
            labels = [r["variable_name"] or r["name"] for r in rows]
            for n, r in enumerate(rows):
                row = dpg.add_table_row(parent=tbl)
                name = dpg.add_text(labels[n], color=C_MUTED, tag=view.tag(f"n{n}"), parent=row)
                tip = dpg.add_tooltip(name)
                dpg.add_text(labels[n], parent=tip)
                dpg.add_text(str(r.get("type", "")).lower(), color=C_FAINT, parent=row)
                dpg.add_text("-", tag=view.tag(f"f{n}"), parent=row)
            view.row_names = names
            view.prev_values = {}
            self._fit_names(view)
        now = time.monotonic()
        for n, r in enumerate(rows):
            key, val = r["variable_name"], r["value"]
            if key in view.prev_values and view.prev_values[key] != val:
                view.changed_at[key] = now
            view.prev_values[key] = val
            text = f"{val:.4f}" if isinstance(val, float) else str(val)
            recent = now - view.changed_at.get(key, -10.0) < CHANGE_HIGHLIGHT_SEC
            dpg.set_value(view.tag(f"f{n}"), text)
            dpg.configure_item(view.tag(f"f{n}"), color=C_ACCENT_TEXT if recent else C_TEXT)
        repeat = len(view.message.get("repeat_rows", []))
        view.src_size = f"{len(rows)}개"
        view.extra = f"반복 행 {repeat}" if repeat else ""

    @staticmethod
    def _fit_names(view: View) -> None:
        """Cut long field names from the left ("…attributes.control_model") so the end stays visible;
        the tooltip shows the whole name."""
        width = getattr(view, "name_px", 0)
        if width <= 0:
            return
        for n, full in enumerate(view.row_names):
            tag = view.tag(f"n{n}")
            if not dpg.does_item_exist(tag):
                continue
            text = full
            if dpg.get_text_size(text)[0] > width:
                cut = 1
                while cut < len(full) and dpg.get_text_size("…" + full[cut:])[0] > width:
                    cut += 1
                text = "…" + full[cut:]
            dpg.set_value(tag, text)

    def _camera_info(self, view: View) -> Dict[str, Any]:
        """Resolution and intrinsics of the stream's camera (GetEntitySettings, asked once in the background)."""
        info = getattr(view, "cam_info", None)
        if info is not None:
            return info
        view.cam_info = {}  # type: ignore[attr-defined]
        cams = view.stream.entities

        def work() -> None:
            for cam in cams:
                try:
                    cfg = self._call("GetEntitySettings", entity_id=cam).get("sensor_config") or {}
                    st = json.loads(cfg.get("settings_json") or "{}")
                except Exception:
                    continue
                w, h = int(st.get("resolutionX", 0)), int(st.get("resolutionY", 0))
                if w > 0 and h > 0:
                    view.cam_info = {"w": w, "h": h, "focal": float(st.get("focalLength", 0)),  # type: ignore[attr-defined]
                                     "cx": float(st.get("principalPointX", w / 2)),
                                     "cy": float(st.get("principalPointY", h / 2))}
                    return
        if cams and self._is_connected():
            threading.Thread(target=work, daemon=True).start()
        return view.cam_info  # type: ignore[attr-defined]

    def _on_boxes(self, view: View, rows: list, size: int) -> None:
        cam = self._camera_info(view)
        w, h = cam.get("w", BOX_DEFAULT_SIZE[0]), cam.get("h", BOX_DEFAULT_SIZE[1])
        canvas = None
        if view.vtype == BOX_ON_IMAGE:
            # The latest picture of another open view of the same camera; not frame-matched
            src = next((v.last_frame for v in self.views
                        if v is not None and v is not view and v.last_frame is not None and v.stream.is_camera
                        and v.stream.stype not in BBOX_TYPES and set(v.stream.entities) & set(view.stream.entities)),
                       None)
            if src is not None:
                canvas = cv2.resize(src, (w, h)) if src.shape[1] != w or src.shape[0] != h else src.copy()
        if canvas is None:
            canvas = np.full((h, w, 3), camera_views.BOX_BG, dtype=np.uint8)
        drawn = view.receiver.draw(canvas, rows, cam)
        extra = f"박스 {len(rows)}" + (f" · 그림 {drawn}" if drawn != len(rows) else "")
        if view.vtype == BOX_ON_IMAGE and canvas is not None and not any(
                v is not None and v is not view and v.stream.is_camera and v.stream.stype not in BBOX_TYPES
                and set(v.stream.entities) & set(view.stream.entities) for v in self.views):
            extra += " · 같은 카메라 이미지 뷰를 여세요"
        self._on_frame(view, canvas, extra)

    def _on_bbox(self, view: View, packet: dict) -> None:
        frame = packet.get("frame")
        if frame is None:
            return
        objects = packet.get("objects", [])
        overlay = (lambda f: draw_bbox_overlays(f, objects)[0]) if view.vtype != "이미지" else None
        self._on_frame(view, frame, f"객체 {int(packet.get('object_count', len(objects)))}", overlay)

    def _on_frame(self, view: View, frame: np.ndarray, extra: str,
                  overlay: Optional[Callable[[np.ndarray], np.ndarray]] = None) -> None:
        now = time.monotonic()
        with view.lock:
            view.arrivals.append(now)
            view.frames += 1
        if view.frozen or now - view.last_draw < DRAW_INTERVAL:
            return
        view.last_draw = now
        if overlay is not None:
            frame = overlay(frame)
        h, w = frame.shape[:2]
        view.last_frame = frame
        view.src_size = f"{w}×{h}"
        view.extra = extra
        self._post_frame(view, frame)

    def _post_frame(self, view: View, frame: np.ndarray) -> None:
        """Letterbox the frame into the view's texture (the shown pixel size) and hand it to the UI."""
        h, w = frame.shape[:2]
        cw, ch = self.tex_size[view.index]
        scale = min(cw / max(1, w), ch / max(1, h))
        fw, fh = max(1, int(w * scale)), max(1, int(h * scale))
        ox, oy = (cw - fw) // 2, (ch - fh) // 2
        # Letterbox in the panel colour with a thin frame, so a black image (LiDAR) shows its edges
        canvas = np.empty((ch, cw, 4), dtype=np.float32)
        canvas[:, :] = LETTERBOX_RGBA
        if fw < cw or fh < ch:
            canvas[max(0, oy - 1):oy + fh + 1, max(0, ox - 1):ox + fw + 1] = FRAME_RGBA
        interp = cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR
        canvas[oy:oy + fh, ox:ox + fw, :] = cv2.cvtColor(cv2.resize(frame, (fw, fh), interpolation=interp),
                                                         cv2.COLOR_BGR2RGBA).astype(np.float32) / 255.0
        data = canvas.ravel()
        ui_queue.post(lambda v=view, d=data, size=(cw, ch): self._show_frame(v, d, size))

    def _post_no_signal(self, view: View) -> None:
        """Fill the view's texture with a NO SIGNAL card (cv2 text is ASCII only)."""
        cw, ch = self.tex_size[view.index]
        img = np.full((ch, cw, 3), 28, dtype=np.uint8)
        big = max(0.6, min(2.0, cw / 420))
        title = "NO SIGNAL"
        (tw, th), _ = cv2.getTextSize(title, cv2.FONT_HERSHEY_SIMPLEX, big, 2)
        cv2.putText(img, title, ((cw - tw) // 2, (ch + th) // 2 - 8), cv2.FONT_HERSHEY_SIMPLEX, big, (90, 190, 235), 2,
                    cv2.LINE_AA)
        small = big * 0.45
        y = (ch + th) // 2 + 10
        for line, colour in ((view.no_signal, (150, 150, 160)), (view.no_signal_step, (120, 220, 255))):
            if not line:
                continue
            (sw, sh), _ = cv2.getTextSize(line, cv2.FONT_HERSHEY_SIMPLEX, small, 1)
            y += sh + 8
            cv2.putText(img, line, ((cw - sw) // 2, y), cv2.FONT_HERSHEY_SIMPLEX, small, colour, 1, cv2.LINE_AA)
        data = (cv2.cvtColor(img, cv2.COLOR_BGR2RGBA).astype(np.float32) / 255.0).ravel()
        ui_queue.post(lambda v=view, d=data, size=(cw, ch): self._show_frame(v, d, size))

    def _show_frame(self, view: View, data: np.ndarray, size: tuple) -> None:
        # A frame made for a texture size that has since changed is dropped
        if self.views[view.index] is not view or size != self.tex_size[view.index]:
            return
        dpg.set_value(self.tex_tag[view.index], data)

    def _ensure_texture(self, slot: int, w: int, h: int) -> None:
        """Remake the slot's texture at the shown size (capped), so nothing is scaled twice."""
        k = min(1.0, TEX_MAX_W / max(1, w), TEX_MAX_H / max(1, h))
        size = (max(16, int(w * k)), max(16, int(h * k)))
        if size == self.tex_size[slot]:
            return
        self._tex_gen += 1
        tag = f"view{slot}_tex_{self._tex_gen}"
        dpg.add_dynamic_texture(size[0], size[1], [0.0] * (size[0] * size[1] * 4), tag=tag, parent="va_texreg")
        dpg.configure_item(f"view{slot}_img", texture_tag=tag)
        old, self.tex_tag[slot], self.tex_size[slot] = self.tex_tag[slot], tag, size
        diag.write(f"texture slot{slot} {size[0]}x{size[1]} (delete {old})")
        dpg.delete_item(old)
        view = self.views[slot]
        if view is not None and view.no_signal:
            self._post_no_signal(view)
        elif view is not None and view.last_frame is not None:
            self._post_frame(view, view.last_frame)  # frozen or slow streams show at once

    # ---- layout -------------------------------------------------------------

    def _layout_cap(self) -> int:
        return next(cap for k, _l, _c, cap in LAYOUTS if k == self.layout)

    def _bind_layout_buttons(self) -> None:
        for k, _l, _c, _cap in LAYOUTS:
            dpg.bind_item_theme(f"va_lay_{k}", "th_selected" if k == self.layout else 0)

    def _set_layout(self, key: str) -> None:
        self.layout = key
        self._bind_layout_buttons()
        self._apply_views()

    def set_size(self, width: int, height: int) -> None:
        self.width, self.height = width, height
        self._apply_views()

    def _apply_views(self) -> None:
        open_slots = self._ordered_slots()
        if self.layout == "1":
            shown = [self.selected] if self.selected is not None else []
            cols = 1
        else:
            # Views past the grid keep receiving but are not shown; the inspector still follows the selection
            max_cols = next(c for k, _l, c, _cap in LAYOUTS if k == self.layout)
            shown = open_slots[:self._layout_cap()]
            # Fewer views than the grid holds: let them grow instead of leaving empty cells.
            cols = 1 if len(shown) <= 1 else (2 if len(shown) <= 4 or self.layout == "1x2" else max_cols)
            cols = min(cols, max_cols)
        rows = max(1, (len(shown) + cols - 1) // cols) if shown else 1
        width = getattr(self, "width", 900)
        height = getattr(self, "height", 600)
        side = width >= SIDE_MIN_W
        has_views = bool(open_slots)
        left_w = width - (INSPECT_W + 8 if side and has_views else 0)
        left_h = height if side or not has_views else height - INSPECT_BELOW_H - 8
        dpg.configure_item("va_outer", horizontal=side)
        dpg.configure_item("va_left", width=left_w, height=left_h)
        dpg.configure_item("va_inspect", width=INSPECT_W if side else width,
                           height=height if side else INSPECT_BELOW_H)
        shown_src = dpg.is_item_shown("va_sources")
        dpg.configure_item("va_split", show=shown_src)
        # The list may not take so much that the views fall under their minimum height
        self.src_h = int(max(SRC_H_MIN, min(self.src_h, left_h - 60 - 14 - 180)))
        dpg.configure_item("va_sources", height=self.src_h)
        sources_h = self.src_h + 10 + 14 if shown_src else 0
        grid_w = left_w
        grid_h = left_h - 60 - sources_h
        box_w = int((grid_w - 24 - 8 * (cols - 1)) / cols)
        box_h = int(max(160, (grid_h - 8 * (rows - 1)) / rows))
        self._box_size = (box_w, box_h)
        inner_w = max(40, box_w - 20)
        inner_h = max(80, box_h - 56)
        # Rebuild row grouping: slot boxes live in fixed rows; move them to match the layout.
        for i in range(MAX_VIEWS):
            dpg.configure_item(f"view{i}_box", show=False)
        for pos, slot in enumerate(shown):
            row = pos // cols
            dpg.move_item(f"view{slot}_box", parent=f"va_row{row}")
            dpg.configure_item(f"view{slot}_box", show=True, width=box_w, height=box_h)
            dpg.set_item_pos(f"view{slot}_close", [box_w - 30 - 12, 8])
            view = self.views[slot]
            is_cam = view.stream.is_image
            chart = view.ctype != CHART_NONE and not view.chart_hidden
            chart_h = int(inner_h * CHART_SHARE) if chart else 0
            img_w, img_h = inner_w, max(40, inner_h - chart_h - (TYPE_ROW_H if chart else 0))
            dpg.configure_item(f"view{slot}_img", width=img_w, height=img_h, show=is_cam)
            view.box_aspect = img_w / img_h  # type: ignore[attr-defined]
            view.img_h = img_h  # type: ignore[attr-defined]
            if is_cam:
                self._ensure_texture(slot, img_w, img_h)
            if isinstance(view.receiver, (sensor_views.RadarStream, sensor_views.LidarStream)):
                # Draw at the texture size so text and points stay sharp
                if view.receiver.size != self.tex_size[slot]:
                    view.receiver.size = self.tex_size[slot]
                    view.receiver.redraw()
            dpg.configure_item(f"view{slot}_tbl", height=img_h, show=not is_cam)
            dpg.configure_item(f"view{slot}_crow", show=not view.chart_hidden)
            dpg.configure_item(f"view{slot}_cbtn", label="차트 보기" if view.chart_hidden else "차트 숨기기")
            dpg.configure_item(f"view{slot}_plot", height=chart_h, show=chart and view.ctype != CHART_LIST)
            dpg.configure_item(f"view{slot}_list", height=chart_h, show=view.ctype == CHART_LIST)
            self.views[slot].name_px = int((box_w - 40) * NAME_COL_SHARE) - 20
            if not is_cam:
                self._fit_names(self.views[slot])
            sel = slot == self.selected
            dpg.bind_item_theme(f"view{slot}_title", "th_selected" if sel else 0)
        dpg.configure_item("va_empty", show=not open_slots)
        dpg.configure_item("va_inspect", show=bool(open_slots))

    # ---- inspector ----------------------------------------------------------

    def _tick_src_click(self) -> None:
        """Select the stream row under a click, anywhere on the row. Clicked handlers on the cell texts
        fired only on the glyphs themselves, so most clicks missed; the row is found from the mouse
        height against each row's first cell instead."""
        down = dpg.is_mouse_button_down(dpg.mvMouseButton_Left)
        pressed = down and not getattr(self, "_src_mouse_down", False)
        self._src_mouse_down = down
        if not pressed or not self._src_cells or not dpg.is_item_shown("va_sources"):
            return
        # Hover tests miss here (the table scrolls in its own child window), and child windows report no
        # rectangle (KeyError 'rect_min'). The drag bar right under the list spans its width, so its
        # rectangle gives the list's left and right edges and its bottom.
        mx, y = dpg.get_mouse_pos(local=False)
        (bx0, by0), (bx1, _by1) = dpg.get_item_rect_min("va_split"), dpg.get_item_rect_max("va_split")
        if not (bx0 <= mx < bx1 - 16 and y < by0):  # 16: leave the scroll bar alone
            return
        tops = []
        for name, c in self._src_cells.items():
            if dpg.is_item_visible(c["first"]):
                tops.append((dpg.get_item_rect_min(c["first"])[1], name))
        tops.sort()
        hit = None
        for n, (top, name) in enumerate(tops):
            # A row runs from a little above its text to the next row's start
            bottom = tops[n + 1][0] - 6 if n + 1 < len(tops) else top + 30
            if top - 8 <= y < bottom:
                hit = name
                break
        if hit:
            self._select_src(hit)

    def _tick_split(self) -> None:
        # The bar's own press is not reliable in the main loop: track the mouse instead (as the API area)
        down = dpg.is_mouse_button_down(dpg.mvMouseButton_Left)
        if down and not getattr(self, "_dragging", False) and dpg.is_item_hovered("va_split"):
            self._dragging = True
            self._drag_from = (dpg.get_mouse_pos(local=False)[1], self.src_h)
        elif not down:
            self._dragging = False
        if getattr(self, "_dragging", False):
            y0, h0 = self._drag_from
            h = int(h0 + dpg.get_mouse_pos(local=False)[1] - y0)
            if abs(h - self.src_h) >= 2:
                self.src_h = h
                self._apply_views()

    def tick(self) -> None:
        """Called once per frame from the UI loop; refreshes rates and the inspector twice a second."""
        self._tick_split()
        self._tick_src_click()
        self._tick_view_drag()
        now = time.monotonic()
        if now - self._last_inspect < 0.5:
            return
        self._last_inspect = now
        # The on/off buttons work in EDIT only: reload the list when the mode changes
        mode = self._get_mode()
        if mode != getattr(self, "_seen_mode", mode) and self.streams:
            self.refresh_sources()
        if getattr(self, "_seen_mode", mode) == "SCENARIO_MODE_EDIT" and mode != "SCENARIO_MODE_EDIT" \
                and self._changed_in_edit:
            self._changed_in_edit = False
            log_store.info("보기", "인터페이스 켜기/끄기는 지금 바로 적용됩니다. "
                                 "다음에 시나리오를 열 때도 유지하려면 편집 모드에서 시나리오를 저장하세요")
        self._seen_mode = mode
        # Fill the sensor list on its own once connected
        if self._is_connected() and not self._src_busy and now - getattr(self, "_last_auto_src", 0.0) > 5.0:
            self._last_auto_src = now
            self.refresh_sources(quiet=bool(self.streams))
        for view in self.views:
            if view is None:
                continue
            with view.lock:
                arrivals = list(view.arrivals)
            stats = interval_stats(arrivals, view.stream.hz)
            # The view's state is about the data only: a rate while it flows, otherwise "신호 없음" with a
            # NO SIGNAL card (scenario play/stop is the top bar's). Quiet means nothing for OUTPUT_CHECK_SEC,
            # counted from the view's opening when nothing came yet.
            last = arrivals[-1] if arrivals else view.opened
            quiet = now - last > OUTPUT_CHECK_SEC
            # Video streams can carry data that does not decode yet (frames lost, waiting for a keyframe):
            # that is not "no signal"
            undecoded = quiet and now - getattr(view.receiver, "last_data", 0.0) <= OUTPUT_CHECK_SEC
            if undecoded:
                quiet = False
            if quiet:
                self._check_output(view, now)
            elif view.output_off:
                view.output_off = ""
            reason, step, view.reason_ko = self._no_signal_reason(view) if quiet else ("", "", "")
            lost = quiet and view.stream.is_image and not view.frozen
            sub = reason if lost else ""
            if sub != view.no_signal or (lost and step != view.no_signal_step):
                view.no_signal, view.no_signal_step = sub, (step if lost else "")
                if sub:
                    self._post_no_signal(view)
                elif view.last_frame is not None:
                    self._post_frame(view, view.last_frame)
            if quiet:
                dpg.set_value(view.tag("rate"), f"신호 없음 · {view.reason_ko}" if view.reason_ko else "신호 없음")
                dpg.configure_item(view.tag("dot"), color=C_WARN)
            elif undecoded:
                dpg.set_value(view.tag("rate"), "키프레임 대기")
                dpg.configure_item(view.tag("dot"), color=C_WARN)
            elif not stats or "rate" not in stats:
                dpg.set_value(view.tag("rate"), "대기")
                dpg.configure_item(view.tag("dot"), color=C_FAINT)
            else:
                late = stats.get("late", 0)
                dpg.set_value(view.tag("rate"), f"{stats['rate']:.1f} Hz" + (" · 정지" if view.frozen else ""))
                dpg.configure_item(view.tag("dot"), color=C_WARN if late or stats["age"] > 1.0 else C_PASS)
            if view.ctype != CHART_NONE and not view.chart_hidden:
                self._update_chart(view, stats)
            if view.index == self.selected:
                self._fill_inspector(view, stats)

    def _no_signal_reason(self, view: View) -> tuple:
        """Why a quiet view gets nothing, first cause first, and the next step: (card reason, card step, Korean).

        Steps follow the order the user has to take them: interface on and camera output on (EDIT mode),
        then PLAY mode, then play. The card is ASCII only (cv2), the Korean text goes to the view's state.
        """
        cur = next((s for s in self.streams if s.name == view.stream.name), view.stream)
        edit = self._get_mode() == "SCENARIO_MODE_EDIT"
        if not cur.active:
            return ("interface is off",
                    "Turn it on in the stream list" if edit else "Press EDIT (top bar), then turn it on",
                    "인터페이스 꺼짐 — " + ("목록에서 [켜기]" if edit else "상단 [편집] 후 [켜기]"))
        off = cur.output_off or view.output_off  # the list's reading, or the view's own check
        if off:
            return (f"{off} sensor output off",
                    "Turn it on in the stream list (sensor output)",
                    f"{off} 센서 출력 꺼짐 — 목록의 센서 출력 [켜기]")
        mode, state = self._get_mode(), self._get_state()
        if mode and mode != "SCENARIO_MODE_PLAY":
            return ("scenario is in EDIT mode", "Press Play", "편집 모드 — ▶ 플레이 (재생 모드로 자동 전환)")
        if state and state != "SCENARIO_STATE_PLAYING":
            paused = state == "SCENARIO_STATE_PAUSED"
            return (f"scenario is {'paused' if paused else 'stopped'}", "Press Play",
                    ("일시정지" if paused else "정지") + " — ▶ 플레이")
        return ("no data received", "", "")

    def _check_output(self, view: View, now: float) -> None:
        """A quiet camera view asks the camera whether its output for this stream is on (GetEntitySettings).

        Runs in the background at most every OUTPUT_CHECK_SEC; only reads, never turns an output on.
        """
        key = stream_types.OUTPUT_KEYS.get(view.stream.stype)
        if not key or not view.stream.entities or not self._is_connected():
            return
        if now - view.output_checked < OUTPUT_CHECK_SEC:
            return
        view.output_checked = now

        def work() -> None:
            off = []
            for cam in view.stream.entities:
                try:
                    cfg = self._call("GetEntitySettings", entity_id=cam).get("sensor_config") or {}
                    settings = json.loads(cfg.get("settings_json") or "{}")
                except Exception:
                    continue  # not a camera or not answered: no hint
                if key in settings and not settings[key]:
                    off.append(cam)
            text = ", ".join(off) + f" {stream_types.OUTPUT_NAMES[view.stream.stype]}" if off else ""

            def show() -> None:
                if text and not view.output_off:
                    log_store.warn("보기", f"{view.stream.name}: 카메라 {text} 출력이 꺼져 있습니다 "
                                         f"(시뮬레이터 센서 속성 Image Data Type 에서 켜기)")
                view.output_off = text
            ui_queue.post(show)
        threading.Thread(target=work, daemon=True).start()

    def _fill_inspector(self, view: View, stats: Dict[str, Any]) -> None:
        st = view.stream
        dpg.set_value("va_ins_title", f"검사: {st.name}")
        target = f"{st.hz} Hz" if st.hz else "-"
        rate = f"{stats['rate']:.1f} Hz" if "rate" in stats else "-"
        age = stats.get("age", stats.get("stale"))
        if st.is_image:
            labels = INFO_ROWS
            source = " (시뮬)" if stream_types.from_simulator(st.template) else " (로컬)"
            note = view.reason_ko or (view.extra or "-")
            info = [stream_types.LABELS.get(st.stype, st.template) + source, view.src_size, rate, target, f"UDP {st.port}",
                    f"{view.frames:,}", f"{age:.2f} s 전" if age is not None else "-", note]
        else:
            labels = ["템플릿", "필드", "수신 주기", "목표 주기", "포트", "받은 메시지", "마지막 수신", "메시지 크기"]
            size = f"{view.msg_bytes} B" + (f" · 해석 실패 {view.bad}" if view.bad else "")
            if view.extra:
                size += f" · {view.extra}"
            info = [st.template, view.src_size, rate, target, f"UDP {st.port}",
                    f"{view.frames:,}", f"{age:.2f} s 전" if age is not None else "-", size]
        for n, k in enumerate(labels):
            dpg.set_value(f"va_infok{n}", k)
        for n, v in enumerate(info):
            dpg.set_value(f"va_info{n}", v)
        if "avg" in stats:
            late = stats.get("late")
            vals = [f"{stats['avg']:.1f} ms", f"{stats['min']:.1f} / {stats['max']:.1f} ms",
                    f"±{stats['jitter']:.1f} ms",
                    "-" if late is None else (f"{late}회 (최대 {stats['late_max']:.0f} ms)" if late else "없음")]
            color = C_WARN if late else C_TEXT
        else:
            vals, color = ["대기", "-", "-", "-"], C_FAINT
        for n, v in enumerate(vals):
            dpg.set_value(f"va_int{n}", v)
        dpg.configure_item("va_int3", color=C_WARN if color == C_WARN else (C_PASS if vals[3] == "없음" else C_TEXT))
        lidar = view.receiver if isinstance(view.receiver, sensor_views.LidarStream) else None
        dpg.configure_item("va_lidar", show=lidar is not None)
        if lidar is not None and not any(dpg.is_item_active(t) for t in ("va_li_range", "va_li_max")):
            dpg.set_value("va_li_range", lidar.range_m)
            dpg.set_value("va_li_color", lidar.color)
            dpg.set_value("va_li_max", lidar.max_points)
        depth = view.receiver if isinstance(view.receiver, camera_views.DepthStream) else None
        dpg.configure_item("va_depth", show=depth is not None)
        if depth is not None and not dpg.is_item_active("va_dp_max"):
            dpg.set_value("va_dp_color", depth.color)
            dpg.set_value("va_dp_scale", depth.scale)
            dpg.set_value("va_dp_max", depth.max_m)
        radar = view.receiver if isinstance(view.receiver, sensor_views.RadarStream) else None
        dpg.configure_item("va_radar", show=radar is not None)
        if radar is not None:
            dpg.set_value("va_radar_range", radar.range_choice)
        dpg.configure_item("va_btn_freeze_one", label="재개" if view.frozen else "정지")
        dpg.configure_item("va_btn_save", label="프레임 저장 (PNG)" if st.is_image else "현재 값 저장 (CSV)")

    # ---- actions ------------------------------------------------------------

    def _toggle_freeze_selected(self) -> None:
        if self.selected is not None and self.views[self.selected]:
            view = self.views[self.selected]
            view.frozen = not view.frozen

    def _freeze_all(self) -> None:
        open_views = [v for v in self.views if v]
        freeze = not all(v.frozen for v in open_views)
        for v in open_views:
            v.frozen = freeze
        dpg.configure_item("va_btn_freeze", label="모두 재개" if freeze else "모두 정지")

    def _save_selected(self) -> None:
        if self.selected is None or self.views[self.selected] is None:
            return
        view = self.views[self.selected]
        os.makedirs(CAPTURE_DIR, exist_ok=True)
        if not view.stream.is_image:
            self._save_message(view)
            return
        if view.last_frame is None:
            log_store.warn("보기", "저장할 프레임이 아직 없습니다")
            return
        name = f"{time.strftime('%Y%m%d_%H%M%S')}_{view.stream.name.replace(' ', '_')}.png"
        path = os.path.join(CAPTURE_DIR, name)
        cv2.imwrite(path, view.last_frame)
        log_store.info("보기", f"프레임 저장: {path}")

    def _save_message(self, view: View) -> None:
        if view.message is None:
            log_store.warn("보기", "저장할 메시지가 아직 없습니다")
            return
        rows = view.message.get("field_list", [])
        name = f"{time.strftime('%Y%m%d_%H%M%S')}_{view.stream.name.replace(' ', '_')}.csv"
        path = os.path.join(CAPTURE_DIR, name)
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write(",".join(r["variable_name"] for r in rows) + "\n")
            f.write(",".join(str(r["value"]) for r in rows) + "\n")
        log_store.info("보기", f"메시지 저장: {path}")
