"""LiDAR and radar streams for the view area: each is received and drawn into a BGR image, then shown
like a camera frame (same views, inspector, freeze and save).

- LiDAR (LiDAR PointCloud.tmpl): the old LiDAR panel's renderer (orbit camera, height colours), at most
  10 times a second on its own thread so the receive loop only stores the latest points.
- Radar (RadarObjectList.tmpl / RadarDetectionList.tmpl): a top view, forward up and left on the left,
  with range rings; objects coloured by class, detections by Doppler velocity.
"""
from __future__ import annotations

import socket
import threading
import time
from typing import Any, Callable, Optional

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
    """Left drag orbits, right drag pans, the wheel zooms, a double click goes back home (view_area)."""
    RENDER_HZ = 30.0
    HOME = camera3d.OrbitCamera(distance=28.0, yaw_deg=180.0, pitch_deg=55.0)

    def __init__(self, port: int, tmpl_path: str, on_frame: FrameFn, range_m: float = 50.0) -> None:
        self._on_frame = on_frame
        self.range_m = range_m
        self.camera = self.HOME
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

    def _on_packet(self, packet: dict) -> None:
        with self._lock:
            self._latest = packet

    def redraw(self) -> None:
        with self._lock:
            if self._latest is None:
                self._latest = self._shown

    def reset_camera(self) -> None:
        self.camera = self.HOME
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


class RadarStream:
    W, H = 720, 720

    def __init__(self, port: int, tmpl_path: str, detections: bool, on_frame: FrameFn,
                 range_m: float = 100.0) -> None:
        self._on_frame = on_frame
        self._detections = detections
        self.range_m = range_m
        self._parser = TemplateParser(tmpl_path)
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("0.0.0.0", port))
        self._thread = UDPThread(self._sock, self._parser.parse, self._on_data, lambda: None)
        self._last = 0.0

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._thread.stop()
        try:
            self._sock.close()
        except OSError:
            pass

    def _to_px(self, forward: float, left: float) -> tuple:
        scale = (self.H * 0.9) / self.range_m
        return int(self.W / 2 - left * scale), int(self.H * 0.95 - forward * scale)

    def _background(self) -> np.ndarray:
        img = np.full((self.H, self.W, 3), 24, dtype=np.uint8)
        origin = self._to_px(0.0, 0.0)
        scale = (self.H * 0.9) / self.range_m
        step = 25.0 if self.range_m > 60 else 10.0
        r = step
        while r <= self.range_m:
            cv2.circle(img, origin, int(r * scale), (55, 60, 70), 1, cv2.LINE_AA)
            cv2.putText(img, f"{r:.0f} m", (origin[0] + 4, origin[1] - int(r * scale) + 14),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.4, (110, 115, 125), 1, cv2.LINE_AA)
            r += step
        cv2.line(img, (origin[0], 0), (origin[0], self.H), (45, 50, 60), 1)
        cv2.drawMarker(img, origin, (230, 230, 230), cv2.MARKER_TRIANGLE_UP, 14, 2)
        return img

    def _on_data(self, parsed: Any) -> None:
        now = time.monotonic()
        if now - self._last < 0.05:
            return
        self._last = now
        img = self._background()
        if self._detections:
            view = build_detection_view(parsed)
            for d in view["detections"]:
                v = d["doppler_velocity_meters_per_second"]
                color = (80, 120, 255) if v < -0.3 else ((255, 180, 80) if v > 0.3 else (80, 220, 245))
                cv2.circle(img, self._to_px(d["forward_meters"], d["lateral_meters"]), 3, color, -1, cv2.LINE_AA)
            extra = f"검출 {len(view['detections'])}"
        else:
            view = build_object_view(parsed)
            for o in view["objects"]:
                h = o["classification_color_hash_rgba"]
                if h:
                    color = ((h >> 8) & 255, (h >> 16) & 255, (h >> 24) & 255)
                else:
                    palette = [(80, 220, 245), (90, 200, 120), (240, 160, 80), (200, 120, 240), (120, 160, 255)]
                    color = palette[o.get("semantic_class_id", 0) % len(palette)]
                p = self._to_px(o["center_x_meters"], o["center_y_meters"])
                cv2.rectangle(img, (p[0] - 5, p[1] - 8), (p[0] + 5, p[1] + 8), color, 2)
                cv2.putText(img, str(o["object_id"]), (p[0] + 8, p[1] + 4), cv2.FONT_HERSHEY_SIMPLEX, 0.4,
                            (220, 220, 220), 1, cv2.LINE_AA)
            extra = f"객체 {len(view['objects'])}"
        self._on_frame(img, extra)
