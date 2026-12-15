"""LiDAR and radar streams for the view area: each is received and drawn into a BGR image, then shown
like a camera frame (same views, inspector, freeze and save).

- LiDAR (LiDAR PointCloud.tmpl): the old LiDAR panel's renderer (orbit camera, height colours), at most
  10 times a second on its own thread so the receive loop only stores the latest points.
- Radar (RadarObjectList.tmpl / RadarDetectionList.tmpl): a top view, forward up and left on the left,
  with range rings; objects coloured by class, detections by Doppler velocity.
"""
from __future__ import annotations

import math
from collections import deque
import socket
import threading
import time
from typing import Any, Callable, List, Optional

import cv2
import numpy as np

from simcontrol_app import diag

from panels.monitor_receiver import UDPThread
from receivers.lidar_receiver import LidarReceiver
from receivers.radar_sensor_data import build_detection_view, build_object_view
from receivers.template_parser import TemplateParser
from utils import camera3d

TPL_LIDAR = "LiDAR PointCloud.tmpl"
TPL_RADAR_OBJECTS = "RadarObjectList.tmpl"
TPL_RADAR_DETECTIONS = "RadarDetectionList.tmpl"
SENSOR_TEMPLATES = {TPL_LIDAR: "LiDAR", TPL_RADAR_OBJECTS: "레이더 객체", TPL_RADAR_DETECTIONS: "레이더 검출"}

FrameFn = Callable[[np.ndarray, str], None]   # (BGR image, extra text)

LIDAR_CANVAS_H = 600  # panels.lidar_panel canvas height
_lidar_render_lock = threading.Lock()  # the LiDAR renderer draws into module buffers


def _ground_polyline(img: np.ndarray, pts: np.ndarray, camera, color: tuple) -> None:
    sx, sy, _d, keep = camera3d.project(pts, camera, img.shape[1], img.shape[0])
    idx = np.flatnonzero(keep)
    if idx.size < 2:
        return
    # Break the line where points were dropped (behind the camera or off screen)
    breaks = np.flatnonzero(np.diff(idx) > 1) + 1
    for xs, ys in zip(np.split(sx, breaks), np.split(sy, breaks)):
        if len(xs) >= 2:
            cv2.polylines(img, [np.stack([xs, ys], 1).astype(np.int32)], False, color, 1, cv2.LINE_AA)


def render_3d(width: int, height: int, camera, range_m: float, xyz: Optional[np.ndarray],
              colors: Optional[np.ndarray], dot: int = 1) -> np.ndarray:
    """Ground grid, range rings and coloured points (BGR uint8, one per point) at any canvas size."""
    img = np.zeros((height, width, 3), dtype=np.uint8)
    half = 5
    t = np.linspace(-range_m, range_m, 121, dtype=np.float32)
    for i in range(-half, half + 1):
        o = range_m * i / half
        _ground_polyline(img, np.stack([t, np.full_like(t, o), np.zeros_like(t)], 1), camera, (45, 50, 60))
        _ground_polyline(img, np.stack([np.full_like(t, o), t, np.zeros_like(t)], 1), camera, (45, 50, 60))
    a = np.linspace(0, 2 * math.pi, 181, dtype=np.float32)
    for r in (range_m / 4, range_m / 2, range_m * 3 / 4, range_m):
        _ground_polyline(img, np.stack([r * np.cos(a), r * np.sin(a), np.zeros_like(a)], 1), camera, (70, 75, 90))
    for axis, color in zip(np.eye(3, dtype=np.float32) * 2.0, ((80, 80, 230), (80, 220, 100), (255, 150, 90))):
        _ground_polyline(img, np.stack([np.zeros(3, np.float32), axis * 0.5, axis]), camera, color)
    if xyz is not None and len(xyz):
        sx, sy, depth, keep = camera3d.project(xyz, camera, width, height)
        if depth.size:
            c = colors[keep]
            order = np.argsort(depth)[::-1]  # far first, near drawn over
            sx, sy, c = sx[order], sy[order], c[order]
            img[sy, sx] = c
            if dot > 1:
                img[sy + 1, sx] = c
                img[sy, sx + 1] = c
                img[sy + 1, sx + 1] = c
    return img


def annotate_3d(img: np.ndarray, camera, range_m: float, caption: str = "") -> None:
    """Guide text over a 3D view: ring distances, the forward / left directions and a caption (ASCII only)."""
    h, w = img.shape[:2]
    font = 0.38 + 0.12 * min(2.0, h / 400)
    label = (150, 155, 165)
    anchors = [((r, 0.0, 0.0), f"{r:g} m") for r in (range_m / 4, range_m / 2, range_m * 3 / 4, range_m)]
    anchors += [((range_m * 1.06, 0.0, 0.0), "FRONT +x"), ((0.0, range_m * 1.06, 0.0), "LEFT +y"),
                ((0.0, -range_m * 1.06, 0.0), "RIGHT")]
    xyz = np.array([a for a, _t in anchors], dtype=np.float32)
    sx, sy, _depth, keep = camera3d.project(xyz, camera, w, h)
    texts = [t for (_a, t), k in zip(anchors, keep) if k]
    for x, y, text in zip(sx, sy, texts):
        bold = text[0].isalpha()
        cv2.putText(img, text, (int(x) + 4, int(y) - 4), cv2.FONT_HERSHEY_SIMPLEX, font * (1.0 if bold else 0.9),
                    (210, 210, 215) if bold else label, 1, cv2.LINE_AA)
    if caption:
        cv2.putText(img, caption, (10, 20), cv2.FONT_HERSHEY_SIMPLEX, font * 0.9, (200, 200, 205), 1, cv2.LINE_AA)
    cv2.putText(img, "drag: orbit   right drag: pan   wheel: zoom   double click: reset", (10, h - 10),
                cv2.FONT_HERSHEY_SIMPLEX, font * 0.8, (110, 115, 125), 1, cv2.LINE_AA)


VIEWS_3D = ["3D", "위", "앞", "옆"]
ASCII_NAMES = {"위": "Top", "앞": "Front", "옆": "Side", "거리": "distance", "높이": "height", "강도": "intensity"}   # common View Types of the point views (LiDAR, radar)
LIDAR_COLORS = ["거리", "높이", "강도"]


def camera_for(view: str, range_m: float) -> "camera3d.OrbitCamera":
    """Camera of a common View Type; "3D" looks from behind and above."""
    d = max(10.0, range_m)
    if view == "위":
        # Just far enough for the range circle to fill the height (60 deg vertical field of view)
        return camera3d.OrbitCamera(distance=d / math.tan(math.radians(30.0)) * 1.05, yaw_deg=180.0, pitch_deg=89.0)
    # Front / side from slightly above: level, a flat scan collapses into one line
    if view == "앞":
        return camera3d.OrbitCamera(distance=d * 0.9, yaw_deg=0.0, pitch_deg=18.0)
    if view == "옆":
        return camera3d.OrbitCamera(distance=d * 0.9, yaw_deg=270.0, pitch_deg=18.0)
    return camera3d.OrbitCamera(distance=d * 0.6, yaw_deg=180.0, pitch_deg=55.0)


def class_bgr(class_id: int) -> tuple:
    """A steady, well separated colour per class id (golden-angle hue)."""
    hue = int((class_id * 137.508) % 360) // 2
    bgr = cv2.cvtColor(np.uint8([[[hue, 170, 245]]]), cv2.COLOR_HSV2BGR)[0, 0]
    return int(bgr[0]), int(bgr[1]), int(bgr[2])


def turbo(values: np.ndarray, low: float, high: float) -> np.ndarray:
    gray = np.clip((values - low) * (255.0 / max(high - low, 1e-6)), 0, 255).astype(np.uint8)
    return cv2.applyColorMap(gray.reshape(-1, 1), cv2.COLORMAP_TURBO).reshape(-1, 3)


class LidarStream:
    """Left drag orbits, right drag pans, the wheel zooms, a double click goes back home (view_area)."""
    is_3d = True
    size = (960, 600)  # canvas, set to the view area's pixel size by the view area
    RENDER_HZ = 30.0
    HOME = camera3d.OrbitCamera(distance=28.0, yaw_deg=180.0, pitch_deg=55.0)

    def __init__(self, port: int, tmpl_path: str, on_frame: FrameFn, range_m: float = 50.0) -> None:
        self._on_frame = on_frame
        self.range_m = range_m
        self.view = "3D"
        self.color = "거리"
        self.camera = camera_for(self.view, range_m)
        self.history: deque = deque(maxlen=600)  # (time, point count, loss 0..1)
        self._latest: Optional[dict] = None
        self._shown: Optional[dict] = None  # last packet, drawn again when the camera moves
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._rx = LidarReceiver(ip="0.0.0.0", port=port, on_packet=self._on_packet, tmpl_path=tmpl_path,
                                 max_points=600_000)
        self._render = threading.Thread(target=self._render_loop, daemon=True, name=f"lidar-render-{port}")

    def start(self) -> None:
        self._rx.start()
        self._render.start()

    def stop(self) -> None:
        self._stop.set()
        self._rx.stop()

    TOP = camera3d.OrbitCamera(distance=95.0, yaw_deg=180.0, pitch_deg=89.0)

    def _on_packet(self, packet: dict) -> None:
        self.history.append((time.monotonic(), int(packet.get("point_count", 0)),
                             float(packet.get("chunk_loss", 0.0))))
        with self._lock:
            self._latest = packet

    def set_view(self, view: str) -> None:
        self.view = view
        self.camera = camera_for(view, self.range_m)
        self.redraw()

    @property
    def max_points(self) -> int:
        return self._rx.max_points

    @max_points.setter
    def max_points(self, n: int) -> None:
        self._rx.max_points = max(1000, int(n))

    def redraw(self) -> None:
        with self._lock:
            if self._latest is None:
                self._latest = self._shown

    def reset_camera(self) -> None:
        self.camera = camera_for(self.view, self.range_m)
        self.redraw()

    def _render_loop(self) -> None:
        while not self._stop.wait(1.0 / self.RENDER_HZ):
            with self._lock:
                packet, self._latest = self._latest, None
            if packet is None:
                continue
            self._shown = packet
            pts = packet.get("points")
            xyz = colors = None
            if pts is not None and len(pts):
                pts = np.asarray(pts, dtype=np.float32)
                dist = np.hypot(pts[:, 0], pts[:, 1])
                inside = dist <= self.range_m
                xyz = pts[inside, :3]
                if self.color == "높이":
                    z = pts[inside, 2]
                    colors = turbo(z, *np.percentile(z, [2, 98])) if z.size else None
                elif self.color == "강도":
                    i = pts[inside, 3]
                    colors = turbo(i, *np.percentile(i, [2, 98])) if i.size else None
                else:
                    # Distance from the sensor: on flat ground height colours everything the same
                    colors = turbo(dist[inside], 0.0, self.range_m)
            w, h = self.size
            t0 = time.perf_counter()
            bgr = render_3d(w, h, self.camera, self.range_m, xyz, colors, dot=2 if h > 400 else 1)
            took = time.perf_counter() - t0
            if took > 0.2:  # freeze diagnostics (logs/simcontrol_trace.log)
                diag.write(f"lidar render {took * 1000:.0f}ms · {0 if xyz is None else len(xyz)} points · {w}x{h}")
            shown = 0 if xyz is None else len(xyz)
            annotate_3d(bgr, self.camera, self.range_m, f"{ASCII_NAMES.get(self.view, self.view)}  |  {shown:,} points  |  range {self.range_m:g} m"
                        f"  |  color: {ASCII_NAMES.get(self.color, self.color)}")
            loss = float(packet.get("chunk_loss", 0.0)) * 100
            extra = f"점 {int(packet.get('point_count', 0)):,} · 손실 {loss:.1f}%"
            self._on_frame(bgr, extra)


RANGE_STEPS = (25.0, 50.0, 100.0, 200.0, 300.0, 500.0)
RANGE_CHOICES = ["자동", "50 m", "100 m", "200 m", "300 m"]


def doppler_bgr(v: float) -> tuple:
    if v > 0.3:
        return (80, 120, 255)   # away: red
    if v < -0.3:
        return (255, 180, 80)   # approaching: blue
    return (80, 220, 245)       # about stationary: yellow


class RadarStream:
    """Top view (forward up, left on the left, range rings) or, for detections, a 3D view like LiDAR.
    Keeps the latest parsed view for the inspector list."""
    HOME = camera3d.OrbitCamera(distance=60.0, yaw_deg=180.0, pitch_deg=35.0)

    def __init__(self, port: int, tmpl_path: str, detections: bool, on_frame: FrameFn) -> None:
        self._on_frame = on_frame
        self.detections = detections
        self.range_choice = "자동"
        self.range_m = 0.0  # set by the first packet
        self._smaller_since = 0.0
        self.mode = "위"            # "위" = 2D top view, else a common 3D View Type
        self.camera = self.HOME
        self.view: Optional[dict] = None    # latest packet
        self.shown: Optional[dict] = None   # packet in the picture; the list follows it
        self._seq = 0
        self._parser = TemplateParser(tmpl_path)
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("0.0.0.0", port))
        self._thread = UDPThread(self._sock, self._parser.parse, self._on_data, lambda: None)
        self._last = 0.0
        self._draw_lock = threading.Lock()


    @property
    def is_3d(self) -> bool:
        return self.mode != "위"

    def set_view(self, view: str) -> None:
        self.mode = view
        if view != "위":
            self.camera = camera_for(view, self.range_m or 50.0)
        self.redraw()

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._thread.stop()
        try:
            self._sock.close()
        except OSError:
            pass

    def redraw(self) -> None:
        if self.view is not None:
            threading.Thread(target=self._draw, daemon=True).start()

    def reset_camera(self) -> None:
        self.camera = camera_for(self.mode, self.range_m or 50.0)
        self.redraw()

    # ---- data -------------------------------------------------------------------------------

    def _points(self, view: dict) -> List[tuple]:
        """(forward, left, height, doppler or None) per item."""
        if self.detections:
            return [(d["forward_meters"], d["lateral_meters"], d["height_meters"],
                     d["doppler_velocity_meters_per_second"]) for d in view["detections"]]
        return [(o["center_x_meters"], o["center_y_meters"], o["center_z_meters"], None) for o in view["objects"]]

    def _update_range(self, pts: List[tuple]) -> None:
        if self.range_choice != "자동":
            self.range_m = float(self.range_choice.split()[0])
            return
        # 95 % of the points decide, so a few far returns do not squeeze the rest into a corner
        dist = sorted(max(abs(p[0]), abs(p[1])) for p in pts)
        far = dist[min(len(dist) - 1, int(len(dist) * 0.95))] if dist else 0.0
        need = next((r for r in RANGE_STEPS if r >= far * 1.05), RANGE_STEPS[-1])
        now = time.monotonic()
        if need >= self.range_m:
            self.range_m, self._smaller_since = need, 0.0
        elif not self._smaller_since:
            self._smaller_since = now
        elif now - self._smaller_since > 3.0:  # shrink only after it stays smaller for a while
            self.range_m, self._smaller_since = need, 0.0

    def _on_data(self, parsed: Any) -> None:
        now = time.monotonic()
        if now - self._last < 0.05:
            return
        self._last = now
        view = build_detection_view(parsed) if self.detections else build_object_view(parsed)
        self._seq += 1
        view["seq"] = self._seq
        self.view = view
        self._update_range(self._points(self.view))
        self._draw()

    # ---- drawing ----------------------------------------------------------------------------

    def _draw(self) -> None:
        view = self.view
        if view is None:
            return
        with self._draw_lock:
            pts = self._points(view)
            img = self._draw_3d(pts) if self.is_3d else self._draw_top(view, pts)
            cv2.putText(img, f"#{view['seq']}", (img.shape[1] - 70, 18), cv2.FONT_HERSHEY_SIMPLEX, 0.45,
                        (110, 115, 125), 1, cv2.LINE_AA)
            self.shown = view  # the list shows this same packet
        n = len(pts)
        self._on_frame(img, f"{'검출' if self.detections else '객체'} {n} · 범위 {self.range_m:.0f} m")

    size = (720, 450)  # canvas, set to the view area's pixel size by the view area

    @property
    def W(self) -> int:  # noqa: N802
        return max(160, int(self.size[0]))

    @property
    def H(self) -> int:  # noqa: N802
        return max(120, int(self.size[1]))

    MARGIN_L, MARGIN_B, MARGIN_T = 56, 34, 26   # axis labels left / bottom, legend row on top

    @property
    def _scale(self) -> float:
        # Range ahead plus one grid step behind the sensor
        return (self.H - self.MARGIN_B - self.MARGIN_T) * 0.96 / self.range_m

    @property
    def _grid_step(self) -> float:
        return self._nice_step((self.H - self.MARGIN_B - self.MARGIN_T) * 0.96 / self.range_m)

    def _origin(self) -> tuple:
        # The sensor sits on the bottom edge (forward 0)
        return (self.MARGIN_L + (self.W - self.MARGIN_L) // 2, self.H - self.MARGIN_B)

    def _to_px(self, forward: float, left: float) -> tuple:
        ox, oy = self._origin()
        return int(ox - left * self._scale), int(oy - forward * self._scale)

    @staticmethod
    def _nice_step(scale: float, min_px: float = 60.0) -> float:
        for step in (1, 2, 2.5, 5, 10, 20, 25, 50, 100, 200, 250, 500):
            if step * scale >= min_px:
                return float(step)
        return 1000.0

    def _background(self) -> np.ndarray:
        img = np.full((self.H, self.W, 3), 24, dtype=np.uint8)
        ox, oy = self._origin()
        scale = self._scale
        font = 0.35 + 0.15 * min(2.0, self.H / 400)
        grid, axis, label = (40, 44, 52), (75, 80, 95), (140, 145, 155)
        left_px, bottom_px = self.MARGIN_L, self.H - self.MARGIN_B
        step = self._grid_step
        # Lateral extent ends on a whole tick on both sides, so the end labels sit at the plot edges
        px_step = step * scale
        kmax = max(1, int(min(ox - left_px, self.W - 20 - ox) // px_step))
        x_lo, x_hi = int(ox - kmax * px_step), int(ox + kmax * px_step)
        # Grid: forward lines (horizontal) and lateral lines (vertical), labelled on the axes
        bottom_px = self.H - self.MARGIN_B
        k = 0
        while True:
            y = int(oy - k * step * scale)
            if y < self.MARGIN_T:
                break
            cv2.line(img, (x_lo, y), (x_hi, y), axis if k == 0 else grid, 1)
            fw = cv2.getTextSize(f"{k * step:g}", cv2.FONT_HERSHEY_SIMPLEX, font * 0.9, 1)[0][0]
            cv2.putText(img, f"{k * step:g}", (x_lo - fw - 6, y + 5), cv2.FONT_HERSHEY_SIMPLEX, font * 0.9, label, 1,
                        cv2.LINE_AA)
            k += 1
        k = 0
        while k <= kmax:
            dx = int(k * step * scale)
            for sign in ((1,) if k == 0 else (1, -1)):
                x = ox - sign * dx
                if left_px <= x < self.W:
                    cv2.line(img, (x, self.MARGIN_T), (x, bottom_px), axis if k == 0 else grid, 1)
                    text = f"{sign * k * step:+g}" if k else "0"
                    tw = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, font * 0.9, 1)[0][0]
                    cv2.putText(img, text, (x - tw // 2, bottom_px + 16), cv2.FONT_HERSHEY_SIMPLEX, font * 0.9,
                                label, 1, cv2.LINE_AA)
            k += 1
        cv2.line(img, (x_lo, self.MARGIN_T), (x_lo, bottom_px), axis, 1)
        cv2.line(img, (x_lo, bottom_px), (x_hi, bottom_px), axis, 1)
        cv2.putText(img, "forward (m)", (6, 14), cv2.FONT_HERSHEY_SIMPLEX, font * 0.85, label, 1, cv2.LINE_AA)
        t = "lateral (m), left +"
        tw = cv2.getTextSize(t, cv2.FONT_HERSHEY_SIMPLEX, font * 0.85, 1)[0][0]
        cv2.putText(img, t, (ox - tw // 2, self.H - 4), cv2.FONT_HERSHEY_SIMPLEX, font * 0.85, label, 1,
                    cv2.LINE_AA)
        # Range rings on top of the grid
        r_step = self.range_m / 4
        r = r_step
        while r <= self.range_m + 1e-6:
            # Front half only: the radar looks forward, and the full ring would cross the lateral labels
            cv2.ellipse(img, (ox, oy), (int(r * scale),) * 2, 0, 180, 360, (60, 66, 80), 1, cv2.LINE_AA)
            # Number only, at the ring's right foot: the centre line is where the objects usually are
            cv2.putText(img, f"{r:g}", (ox + int(r * scale) + 3, oy - 5), cv2.FONT_HERSHEY_SIMPLEX, font * 0.8,
                        (110, 115, 125), 1, cv2.LINE_AA)
            r += r_step
        cv2.drawMarker(img, (ox, oy), (230, 230, 230), cv2.MARKER_TRIANGLE_UP, 14, 2)
        return img

    def _legend(self, img: np.ndarray, entries: List[tuple], x0: Optional[int] = None, y0: int = 22) -> None:
        """Colour key in the top left corner (cv2 text is ASCII only)."""
        font = 0.35 + 0.15 * min(2.0, self.H / 400)
        line = int(18 * font / 0.45)
        x0 = self.MARGIN_L + 10 if x0 is None else x0
        w = max(cv2.getTextSize(t, cv2.FONT_HERSHEY_SIMPLEX, font, 1)[0][0] for t, _c in entries) + 34
        cv2.rectangle(img, (x0, y0), (x0 + w, y0 + line * len(entries) + 8), (36, 38, 46), -1)
        cv2.rectangle(img, (x0, y0), (x0 + w, y0 + line * len(entries) + 8), (70, 75, 90), 1)
        for n, (text, color) in enumerate(entries):
            y = y0 + 6 + line * n + line // 2
            cv2.rectangle(img, (x0 + 8, y - 5), (x0 + 18, y + 5), color, -1)
            cv2.putText(img, text, (x0 + 26, y + 5), cv2.FONT_HERSHEY_SIMPLEX, font, (220, 220, 220), 1,
                        cv2.LINE_AA)

    def _legend_row(self, img: np.ndarray, title: str, entries: List[tuple]) -> None:
        """Colour key in one row above the plot, after the forward axis title."""
        font = 0.4 + 0.1 * min(2.0, self.H / 400)
        y = self.MARGIN_T // 2 + 5
        x = self.MARGIN_L + 70
        cv2.putText(img, title, (x, y), cv2.FONT_HERSHEY_SIMPLEX, font, (140, 145, 155), 1, cv2.LINE_AA)
        x += cv2.getTextSize(title, cv2.FONT_HERSHEY_SIMPLEX, font, 1)[0][0] + 12
        for text, color in entries:
            cv2.rectangle(img, (x, y - 10), (x + 10, y), color, -1)
            cv2.putText(img, text, (x + 15, y), cv2.FONT_HERSHEY_SIMPLEX, font, (220, 220, 220), 1, cv2.LINE_AA)
            x += 15 + cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, font, 1)[0][0] + 16

    def _clamped(self, forward: float, left: float) -> tuple:
        """Pixel of a point, and whether it lies outside the drawn range (then pinned to the edge)."""
        x, y = self._to_px(forward, left)
        m = 6
        x0, y1 = self.MARGIN_L + m, self.H - self.MARGIN_B - m
        inside = x0 <= x < self.W - m and m <= y < y1
        return (min(max(x, x0), self.W - m - 1), min(max(y, m), y1)), not inside

    def _draw_top(self, view: dict, pts: List[tuple]) -> np.ndarray:
        img = self._background()
        k = max(1.0, self.H / 360)
        font = 0.35 + 0.15 * min(2.0, self.H / 400)
        if self.detections:
            r = max(2, int(2 * k))
            for f, l, _h, v in pts:
                p, out = self._clamped(f, l)
                if out:
                    cv2.drawMarker(img, p, doppler_bgr(v), cv2.MARKER_TRIANGLE_UP, r * 4, 1)
                else:
                    cv2.circle(img, p, r, doppler_bgr(v), -1, cv2.LINE_AA)
            self._legend_row(img, "doppler", [("away > +0.3", doppler_bgr(1.0)),
                                              ("approach < -0.3", doppler_bgr(-1.0)), ("about 0", doppler_bgr(0.0))])
        else:
            palette = [(80, 220, 245), (90, 200, 120), (240, 160, 80), (200, 120, 240), (120, 160, 255)]
            classes: dict = {}
            for o in view["objects"]:
                h = o["classification_color_hash_rgba"]
                color = ((h >> 8) & 255, (h >> 16) & 255, (h >> 24) & 255) if h else \
                    class_bgr(o.get("semantic_class_id", 0))
                classes[o.get("semantic_class_id", 0)] = color
                p, _out = self._clamped(o["center_x_meters"], o["center_y_meters"])
                bw, bh = int(5 * k), int(8 * k)
                cv2.rectangle(img, (p[0] - bw, p[1] - bh), (p[0] + bw, p[1] + bh), color, 2)
                cv2.putText(img, o['object_id'][:4],
                            (p[0] + bw + 4, p[1] + 4), cv2.FONT_HERSHEY_SIMPLEX, font, (225, 225, 225), 1,
                            cv2.LINE_AA)
            if classes:
                self._legend_row(img, "class", [(str(c), col) for c, col in sorted(classes.items())])
        return img

    def _draw_3d(self, pts: List[tuple]) -> np.ndarray:
        img = render_3d(self.W, self.H, self.camera, self.range_m, None, None)
        pts = [p for p in pts if max(abs(p[0]), abs(p[1])) <= self.range_m]  # beyond the grid they float
        if pts:
            xyz = np.array([(f, l, h) for f, l, h, _v in pts], dtype=np.float32)
            dop = np.array([0.0 if v is None else v for *_r, v in pts], dtype=np.float32)
            sx, sy, depth, keep = camera3d.project(xyz, self.camera, self.W, self.H)
            r = max(2, int(2 * self.H / 360))
            for x, y, v in zip(sx, sy, dop[keep]):
                color = doppler_bgr(float(v)) if self.detections else (80, 220, 245)
                cv2.circle(img, (int(x), int(y)), r if self.detections else r * 2, color, -1, cv2.LINE_AA)
        kind = "detections" if self.detections else "objects"
        annotate_3d(img, self.camera, self.range_m, f"{ASCII_NAMES.get(self.mode, self.mode)}  |  {len(pts)} {kind} in range {self.range_m:g} m")
        if self.detections:
            self._legend(img, [("away  (doppler > +0.3)", doppler_bgr(1.0)),
                               ("approach  (< -0.3)", doppler_bgr(-1.0)), ("about 0", doppler_bgr(0.0))],
                         x0=10, y0=32)
        return img

    def list_table(self, limit: int = 200) -> tuple:
        """(summary, column names, rows of text) for the list chart: the packet in the picture."""
        view = self.shown
        if view is None:
            return "수신 대기", [], []
        if self.detections:
            items = sorted(view["detections"], key=lambda d: d["range_meters"])
            cols = ["거리 m", "방위 °", "고각 °", "도플러 m/s", "RCS m²", "강도 dB"]
            rows = [[f"{d['range_meters']:.1f}", f"{math.degrees(d['azimuth_radians']):.1f}",
                     f"{math.degrees(d['elevation_radians']):.1f}",
                     f"{d['doppler_velocity_meters_per_second']:.2f}",
                     f"{d['radar_cross_section_square_meters']:.1f}",
                     f"{d.get('return_intensity_decibels', 0.0):.1f}"] for d in items[:limit]]
        else:
            items = view["objects"]
            cols = ["ID", "class", "앞 m", "왼 m", "높이 m", "속도 앞", "속도 왼"]
            rows = [[o["object_id"], str(o.get("semantic_class_id", 0)), f"{o['center_x_meters']:.1f}",
                     f"{o['center_y_meters']:.1f}", f"{o['center_z_meters']:.1f}",
                     f"{o['velocity_x_meters_per_second']:.1f}", f"{o['velocity_y_meters_per_second']:.1f}"]
                    for o in items[:limit]]
        summary = (f"#{view['seq']} · RX {view['seconds']}.{view['nanos']:09d} · reported {view['reported_count']} · "
                   f"parsed {len(items)}" + (f" · 가까운 {limit}개만" if len(items) > limit else ""))
        return summary, cols, rows

    def list_text(self, limit: int = 200) -> str:
        view = self.view
        if view is None:
            return "수신 대기"
        head = f"RX {view['seconds']}.{view['nanos']:09d}\nreported {view['reported_count']} · parsed "
        if self.detections:
            rows = view["detections"]
            lines = [f"{d['range_meters']:7.1f} m  az {math.degrees(d['azimuth_radians']):6.1f}°  "
                     f"el {math.degrees(d['elevation_radians']):5.1f}°  dop {d['doppler_velocity_meters_per_second']:6.2f}  "
                     f"RCS {d['radar_cross_section_square_meters']:5.1f}  {d.get('return_intensity_decibels', 0.0):5.1f} dB"
                     for d in sorted(rows, key=lambda d: d["range_meters"])[:limit]]
            cols = "  거리       방위      고각     도플러   RCS     강도"
        else:
            rows = view["objects"]
            lines = [f"{o['object_id']:>8}  c{o.get('semantic_class_id', 0):<4} "
                     f"({o['center_x_meters']:6.1f}, {o['center_y_meters']:6.1f})  "
                     f"v ({o['velocity_x_meters_per_second']:5.1f}, {o['velocity_y_meters_per_second']:5.1f})"
                     for o in rows[:limit]]
            cols = "  ID       class  위치 (앞, 왼)      속도"
        more = f"\n… {len(rows) - limit}개 더" if len(rows) > limit else ""
        return head + f"{len(rows)}\n\n{cols}\n" + "\n".join(lines) + more
