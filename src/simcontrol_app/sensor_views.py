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


class LidarStream:
    is_3d = True
    """Left drag orbits, right drag pans, the wheel zooms, a double click goes back home (view_area)."""
    RENDER_HZ = 30.0
    HOME = camera3d.OrbitCamera(distance=28.0, yaw_deg=180.0, pitch_deg=55.0)

    def __init__(self, port: int, tmpl_path: str, on_frame: FrameFn, range_m: float = 50.0) -> None:
        self._on_frame = on_frame
        self.range_m = range_m
        self.camera = self.HOME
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

    TOP = camera3d.OrbitCamera(distance=90.0, yaw_deg=180.0, pitch_deg=89.0)

    def _on_packet(self, packet: dict) -> None:
        self.history.append((time.monotonic(), int(packet.get("point_count", 0)),
                             float(packet.get("chunk_loss", 0.0))))
        with self._lock:
            self._latest = packet

    def set_top(self, top: bool) -> None:
        self.camera = self.TOP if top else self.HOME
        self.redraw()

    def redraw(self) -> None:
        with self._lock:
            if self._latest is None:
                self._latest = self._shown

    def reset_camera(self) -> None:
        self.camera = self.TOP if self.camera.pitch_deg >= 88.0 else self.HOME
        self.redraw()

    def _render_loop(self) -> None:
        from panels import lidar_panel
        while not self._stop.wait(1.0 / self.RENDER_HZ):
            with self._lock:
                packet, self._latest = self._latest, None
            if packet is None:
                continue
            self._shown = packet
            with _lidar_render_lock:
                pts = packet.get("points")
                if pts is not None and len(pts):
                    # Colour by distance from the sensor: on flat ground height colours everything the same
                    pts = np.array(pts, dtype=np.float32, copy=True)
                    pts[:, 3] = np.hypot(pts[:, 0], pts[:, 1])
                rgba = lidar_panel.render_frame(pts, self.camera, self.range_m, "Intensity")
                img = (rgba.reshape(lidar_panel._CANVAS_H, lidar_panel._CANVAS_W, 4)[:, :, :3] * 255).astype(np.uint8)
            bgr = cv2.cvtColor(img, cv2.COLOR_RGB2BGR)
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
    H = 720
    HOME = camera3d.OrbitCamera(distance=60.0, yaw_deg=180.0, pitch_deg=35.0)

    def __init__(self, port: int, tmpl_path: str, detections: bool, on_frame: FrameFn) -> None:
        self._on_frame = on_frame
        self.detections = detections
        self.range_choice = "자동"
        self.range_m = 100.0
        self._smaller_since = 0.0
        self.mode = "위"            # "위" or "3D" (detections only)
        self.camera = self.HOME
        self.view: Optional[dict] = None
        self._parser = TemplateParser(tmpl_path)
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("0.0.0.0", port))
        self._thread = UDPThread(self._sock, self._parser.parse, self._on_data, lambda: None)
        self._last = 0.0
        self._draw_lock = threading.Lock()

    aspect = 1.6  # width / height of the view area, set by the view area

    @property
    def is_3d(self) -> bool:
        return self.mode == "3D"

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
        self.camera = self.HOME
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
        far = max([abs(p[0]) for p in pts] + [abs(p[1]) for p in pts] + [0.0])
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
        self.view = build_detection_view(parsed) if self.detections else build_object_view(parsed)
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
        n = len(pts)
        self._on_frame(img, f"{'검출' if self.detections else '객체'} {n} · 범위 {self.range_m:.0f} m")

    @property
    def W(self) -> int:  # noqa: N802 - canvas follows the view area aspect
        return int(self.H * max(0.5, min(4.0, self.aspect)))

    def _to_px(self, forward: float, left: float) -> tuple:
        scale = (self.H * 0.9) / self.range_m
        return int(self.W / 2 - left * scale), int(self.H * 0.95 - forward * scale)

    def _background(self) -> np.ndarray:
        img = np.full((self.H, self.W, 3), 24, dtype=np.uint8)
        origin = self._to_px(0.0, 0.0)
        scale = (self.H * 0.9) / self.range_m
        step = self.range_m / 4
        r = step
        while r <= self.range_m + 1e-6:
            cv2.circle(img, origin, int(r * scale), (55, 60, 70), 1, cv2.LINE_AA)
            cv2.putText(img, f"{r:.0f} m", (origin[0] + 4, origin[1] - int(r * scale) + 14),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.4, (110, 115, 125), 1, cv2.LINE_AA)
            r += step
        cv2.line(img, (origin[0], 0), (origin[0], self.H), (45, 50, 60), 1)
        cv2.drawMarker(img, origin, (230, 230, 230), cv2.MARKER_TRIANGLE_UP, 14, 2)
        return img

    def _draw_top(self, view: dict, pts: List[tuple]) -> np.ndarray:
        img = self._background()
        if self.detections:
            for f, l, _h, v in pts:
                cv2.circle(img, self._to_px(f, l), 3, doppler_bgr(v), -1, cv2.LINE_AA)
        else:
            palette = [(80, 220, 245), (90, 200, 120), (240, 160, 80), (200, 120, 240), (120, 160, 255)]
            for o in view["objects"]:
                h = o["classification_color_hash_rgba"]
                color = ((h >> 8) & 255, (h >> 16) & 255, (h >> 24) & 255) if h else \
                    palette[o.get("semantic_class_id", 0) % len(palette)]
                p = self._to_px(o["center_x_meters"], o["center_y_meters"])
                cv2.rectangle(img, (p[0] - 5, p[1] - 8), (p[0] + 5, p[1] + 8), color, 2)
                cv2.putText(img, str(o["object_id"]), (p[0] + 8, p[1] + 4), cv2.FONT_HERSHEY_SIMPLEX, 0.4,
                            (220, 220, 220), 1, cv2.LINE_AA)
        return img

    def _draw_3d(self, pts: List[tuple]) -> np.ndarray:
        from panels import lidar_panel
        img = lidar_panel.build_background(self.camera, self.range_m)
        if pts:
            xyz = np.array([(f, l, h) for f, l, h, _v in pts], dtype=np.float32)
            dop = np.array([0.0 if v is None else v for *_r, v in pts], dtype=np.float32)
            sx, sy, depth, keep = camera3d.project(xyz, self.camera, img.shape[1], img.shape[0])
            for x, y, v in zip(sx, sy, dop[keep]):
                color = doppler_bgr(float(v)) if self.detections else (80, 220, 245)
                cv2.circle(img, (int(x), int(y)), 3 if self.detections else 6, color, -1, cv2.LINE_AA)
        return img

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
