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
    """Bytes of one frame as sent: exact bytes, with KB / MB beside them."""
    if n >= 1 << 20:
        return f"{n:,} B ({n / (1 << 20):.2f} MB)"
    if n >= 1 << 10:
        return f"{n:,} B ({n / (1 << 10):.0f} KB)"
    return f"{n:,} B"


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
