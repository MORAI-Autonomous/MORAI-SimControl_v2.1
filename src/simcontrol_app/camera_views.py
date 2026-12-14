"""Depth, Semantic and Instance camera streams for the view area (the old camera panel's receivers).

Each wraps a receiver thread and hands the view area a BGR image. Turning a depth map into colours
costs more than a frame is worth when it is not drawn, so the raw packet is passed on and turned into
an image only when the view draws it (the view area's overlay hook).
"""
from __future__ import annotations

from typing import Callable, Optional

import cv2
import numpy as np

from receivers.camera_depth_receiver import CameraDepthReceiver
from receivers.camera_semantic_receiver import CameraSemanticReceiver

# 시뮬레이터 is the editor's depth preview exactly (CameraDepth.usf): cv2 TURBO indexed by
# int((1 - depth / MaxDepth) * 255), sky black, MaxDepth 200 m by default (UDepthParameter)
DEPTH_COLORS = ["시뮬레이터 (Turbo)", "흑백"]
DEPTH_SCALES = ["MORAI 0-255", "Raw 32FC1"]
DEPTH_SCALE_M = 200.0 / 255.0   # MORAI depth: 0-255 over 0-200 m


def depth_to_bgr(depth_m: np.ndarray, max_m: float, color: str) -> np.ndarray:
    """Near is bright; no return (0) is black."""
    max_m = max(1e-3, float(max_m))
    valid = depth_m > 0.0
    norm = np.clip(depth_m / max_m, 0.0, 1.0)
    gray = ((1.0 - norm) * 255.0).astype(np.uint8)
    gray[~valid] = 0
    if color != "흑백":
        out = cv2.applyColorMap(gray, cv2.COLORMAP_TURBO)
        out[~valid] = 0
        return out
    return cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)


class DepthStream:
    """on_packet(raw, extra, render): render(raw) gives the BGR image when the view draws it."""

    def __init__(self, port: int, on_packet: Callable[[np.ndarray, str, Callable], None]) -> None:
        self.color = DEPTH_COLORS[0]
        self.scale = DEPTH_SCALES[0]
        self.max_m = 200.0
        self._on_packet = on_packet
        self._rx = CameraDepthReceiver(ip="0.0.0.0", port=port, on_packet=self._packet)

    def start(self) -> None:
        self._rx.start()

    def stop(self) -> None:
        self._rx.stop()

    def to_meters(self, raw: np.ndarray) -> np.ndarray:
        return raw if self.scale == "Raw 32FC1" else raw * DEPTH_SCALE_M

    def render(self, raw: np.ndarray) -> np.ndarray:
        return depth_to_bgr(self.to_meters(raw), self.max_m, self.color)

    def _packet(self, packet: dict) -> None:
        raw = packet.get("depth_raw")
        if raw is None:
            return
        m = self.to_meters(raw)
        valid = m[m > 0.0]
        near, far = (float(valid.min()), float(valid.max())) if valid.size else (0.0, 0.0)
        extra = f"{packet.get('encoding', '32FC1')} · {near:.1f}~{far:.1f} m"
        self._on_packet(raw, extra, self.render)


def size_text(n: int) -> str:
    """Bytes of one frame as sent, short enough for the inspector column."""
    if n >= 1 << 20:
        return f"{n / (1 << 20):.2f} MB"
    if n >= 1 << 10:
        return f"{n / (1 << 10):.1f} KB"
    return f"{n} B"


class SegmentationStream:
    """Semantic or Instance: the simulator's own colours, shown as they come."""

    def __init__(self, port: int, label: str, on_frame: Callable[[np.ndarray, str], None]) -> None:
        self.label = label
        self.label_colours = "RGB" not in label
        self._on_frame = on_frame
        self._rx = CameraSemanticReceiver(ip="0.0.0.0", port=port, on_packet=self._packet)

    def start(self) -> None:
        self._rx.start()

    def stop(self) -> None:
        self._rx.stop()

    def _packet(self, packet: dict) -> None:
        frame: Optional[np.ndarray] = packet.get("frame")
        if frame is None:
            return
        # Format and bytes of the frame as sent; the colour count means something for labels only
        extra = f"{packet.get('pixel_format', '')} · {size_text(int(packet.get('raw_size', 0)))}"
        if packet.get("unique_count") and self.label_colours:
            extra += f" · 색 {int(packet['unique_count'])}개"
        self._on_frame(frame, extra)


# ---- bounding boxes without an image ("Camera Bounding Box 2D / 3D") ---------------------------------

BOX_3D_EDGES = ((0, 1), (1, 2), (2, 3), (3, 0), (4, 5), (5, 6), (6, 7), (7, 4), (0, 4), (1, 5), (2, 6), (3, 7))
BOX_BG = (24, 24, 28)
LABEL_BGR = (60, 255, 90)  # neon green


def packed_bgr(value: int) -> tuple:
    """class_id / instance_id carry the simulator's 0x00RRGGBB colour; a black one is drawn grey."""
    v = int(value) & 0xFFFFFF
    b, g, r = v & 0xFF, (v >> 8) & 0xFF, (v >> 16) & 0xFF
    if not v:
        return (160, 160, 160)
    # Class colours are often dark (0xD00000); lift the brightest channel to 255 so boxes show on any background
    k = 255.0 / max(b, g, r)
    return (int(b * k), int(g * k), int(r * k))


def _label(canvas: np.ndarray, text: str, x: int, y: int) -> None:
    """Box label just above (x, y): neon-green text, like a name tag in a game, with a one-pixel shadow
    so it reads on a bright image without a plate behind it."""
    scale = max(0.45, canvas.shape[0] / 960)
    (tw, th), _ = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, scale, 1)
    y = max(th + 2, y - 5)
    x = min(max(0, x), canvas.shape[1] - tw - 2)
    cv2.putText(canvas, text, (x + 1, y + 1), cv2.FONT_HERSHEY_SIMPLEX, scale, (0, 0, 0), 1, cv2.LINE_AA)
    cv2.putText(canvas, text, (x, y), cv2.FONT_HERSHEY_SIMPLEX, scale, LABEL_BGR, 1, cv2.LINE_AA)


class BBoxStream:
    """Boxes of one camera, one datagram per message: the template's header, then one row per box.

    The row count is what follows the header (the templates carry no count field). 2D boxes are image
    pixels; 3D boxes are eight corners in the camera's optical frame (x right, y down, z forward, metres,
    as checked against the simulator), projected with the camera's focal length and principal point.
    """

    def __init__(self, port: int, tmpl_path: str, is_3d: bool,
                 on_boxes: Callable[[list, dict, int], None]) -> None:
        from receivers.template_parser import TemplateParser
        import socket
        import threading
        self.is_3d = is_3d
        self._on_boxes = on_boxes
        self.parser = TemplateParser(tmpl_path)
        head, rep = self.parser.fields_segment, self.parser.repeat_segment
        self._head_size = head.byte_size() if head else 0
        self._head_fmt = head.build_fmt() if head else ""
        self._head_fields = head.fields if head else []
        self._row_size = rep.byte_size() if rep else 0
        self._row_fmt = rep.build_fmt() if rep else ""
        self._row_fields = rep.fields if rep else []
        self.last: Optional[dict] = None  # {"header": {...}, "rows": [...], "seq": n}
        self._seq = 0
        self._stop = threading.Event()
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 20)
        self.sock.bind(("0.0.0.0", port))
        self.sock.settimeout(0.5)
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        try:
            self.sock.close()
        except OSError:
            pass

    def _run(self) -> None:
        import socket
        while not self._stop.is_set():
            try:
                data, _ = self.sock.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                return
            parsed = self.parse(data)
            if parsed is not None:
                self._seq += 1
                parsed["seq"] = self._seq
                self.last = parsed
                self._on_boxes(parsed["rows"], parsed["header"], len(data))

    def parse(self, data: bytes) -> Optional[dict]:
        import struct
        if len(data) < self._head_size or self._row_size <= 0:
            return None
        header = {}
        if self._head_fmt:
            for f, raw in zip(self._head_fields, struct.unpack_from(self._head_fmt, data, 0)):
                header[f.variable_name] = self.parser._decode(f, raw)
        body = data[self._head_size:]
        # A leading int32 count, if the sender adds one, shows as a 4-byte remainder
        if len(body) % self._row_size == 4:
            body = body[4:]
        rows = []
        for i in range(len(body) // self._row_size):
            vals = struct.unpack_from(self._row_fmt, body, i * self._row_size)
            rows.append({f.variable_name: self.parser._decode(f, v) for f, v in zip(self._row_fields, vals)})
        return {"header": header, "rows": rows}

    # -- drawing --

    def draw(self, canvas: np.ndarray, rows: list, cam: dict) -> int:
        """Draw the boxes on canvas (BGR, camera resolution); returns how many were drawn."""
        drawn = 0
        thick = max(2, canvas.shape[0] // 300)
        for i, r in enumerate(rows):
            colour = packed_bgr(r.get("class_id", 0))
            if self.is_3d:
                pts = self._project(r, cam)
                if pts is None:
                    continue
                for a, b in BOX_3D_EDGES:
                    cv2.line(canvas, pts[a], pts[b], colour, thick, cv2.LINE_AA)
                _label(canvas, self.box_text(i, r), min(p[0] for p in pts), min(p[1] for p in pts))
            else:
                try:
                    x0, y0 = int(round(r["bounding_box_2d.min.x"])), int(round(r["bounding_box_2d.min.y"]))
                    x1, y1 = int(round(r["bounding_box_2d.max.x"])), int(round(r["bounding_box_2d.max.y"]))
                except (KeyError, TypeError, ValueError):
                    continue
                if x1 <= x0 or y1 <= y0:
                    continue
                cv2.rectangle(canvas, (x0, y0), (x1, y1), colour, thick)
                _label(canvas, self.box_text(i, r), x0, y0)
            drawn += 1
        return drawn

    @staticmethod
    def box_text(i: int, r: dict) -> str:
        """Box label: its number in the list chart (from 1) and its class colour code."""
        return f"[{i + 1}] {int(r.get('class_id', 0)) & 0xFFFFFF:06X}"

    @staticmethod
    def _project(r: dict, cam: dict) -> Optional[list]:
        f, cx, cy = cam.get("focal", 0.0), cam.get("cx", 0.0), cam.get("cy", 0.0)
        if f <= 0:
            return None
        pts = []
        for i in range(1, 9):
            k = f"bounding_box_3D8_points.corner_points_{i}"
            try:
                x, y, z = float(r[f"{k}.x"]), float(r[f"{k}.y"]), float(r[f"{k}.z"])
            except (KeyError, TypeError, ValueError):
                return None
            if z <= 0.1:  # behind or at the camera
                return None
            pts.append((int(round(cx + f * x / z)), int(round(cy + f * y / z))))
        return pts

    def list_table(self, limit: int = 200) -> tuple:
        last = self.last
        if last is None:
            return "수신 대기", [], []
        rows = last["rows"]
        if self.is_3d:
            cols = ["#", "class", "instance", "앞 m", "오른쪽 m", "아래 m"]
            out = []
            for i, r in enumerate(rows[:limit]):
                xs = [float(r.get(f"bounding_box_3D8_points.corner_points_{k}.x", 0)) for k in range(1, 9)]
                ys = [float(r.get(f"bounding_box_3D8_points.corner_points_{k}.y", 0)) for k in range(1, 9)]
                zs = [float(r.get(f"bounding_box_3D8_points.corner_points_{k}.z", 0)) for k in range(1, 9)]
                out.append([str(i + 1), f"{int(r.get('class_id', 0)) & 0xFFFFFF:06X}",
                            f"{int(r.get('instance_id', 0)) & 0xFFFFFF:06X}",
                            f"{sum(zs) / 8:.1f}", f"{sum(xs) / 8:.1f}", f"{sum(ys) / 8:.1f}"])
        else:
            cols = ["#", "class", "instance", "x0", "y0", "x1", "y1"]
            out = [[str(i + 1), f"{int(r.get('class_id', 0)) & 0xFFFFFF:06X}",
                    f"{int(r.get('instance_id', 0)) & 0xFFFFFF:06X}",
                    f"{r.get('bounding_box_2d.min.x', 0):.0f}", f"{r.get('bounding_box_2d.min.y', 0):.0f}",
                    f"{r.get('bounding_box_2d.max.x', 0):.0f}", f"{r.get('bounding_box_2d.max.y', 0):.0f}"]
                   for i, r in enumerate(rows[:limit])]
        summary = f"#{last['seq']} · 박스 {len(rows)}개" + (f" · 앞 {limit}개만" if len(rows) > limit else "")
        return summary, cols, out
