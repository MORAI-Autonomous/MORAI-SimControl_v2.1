"""What a stream carries, decided from its template's fields rather than from its name.

The simulator's ListNetworks names each interface's template ("Radar Object List", "Camera Depth").
The template file here is found by the name inside it (messageTemplate.name), so file names need not
match. Its fields then say what the stream is: the image field of a camera template is
camera_attributes.<kind>.image_data, a LiDAR template has lidar_attributes..., and so on. Two
templates can share a byte layout (Semantic and Instance are both BGRA8 images), so the fields are
the only reliable way to tell them apart.

A newer simulator sends each template itself (GetNetworkTemplates include_content): that
copy is written to a cache folder and used before the local file, so the fields are the ones the
simulator sends with. An older simulator sends no content; the local file stands in then. When both
exist and their fields differ, the template is marked so the viewer can say so.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import threading
from typing import Dict, List, Optional

from utils.template_paths import iter_template_paths, resolve_template_path

RGB = "rgb"            # JPEG (camera_attributes.compressed)
RGB_RAW = "rgb_raw"    # uncompressed BGRA8 (camera_attributes.rgb)
H264 = "h264"
RTP_VIDEO = "rtp_video"  # CameraRtpVideo: H.264 / H.265 over RTP, no template file
RGB_BBOX = "rgb_bbox"
DEPTH = "depth"
SEMANTIC = "semantic"
INSTANCE = "instance"
BBOX_2D = "bbox_2d"
BBOX_3D = "bbox_3d"
LIDAR = "lidar"
RADAR_OBJECTS = "radar_objects"
RADAR_DETECTIONS = "radar_detections"
MESSAGE = "message"     # any other template: shown as a field table
UNKNOWN = "unknown"     # no template file here

CAMERA = (RGB, RGB_RAW, H264, RTP_VIDEO, RGB_BBOX, DEPTH, SEMANTIC, INSTANCE, BBOX_2D, BBOX_3D)
LABELS = {RGB: "카메라 Compressed", RGB_RAW: "카메라 RGB Raw", H264: "카메라 H.264", RTP_VIDEO: "카메라 RTP 영상", RGB_BBOX: "카메라 RGB+BBox", DEPTH: "카메라 Depth",
          SEMANTIC: "카메라 Semantic", INSTANCE: "카메라 Instance", BBOX_2D: "카메라 BBox 2D",
          BBOX_3D: "카메라 BBox 3D", LIDAR: "LiDAR", RADAR_OBJECTS: "레이더 객체", RADAR_DETECTIONS: "레이더 검출",
          MESSAGE: "메시지", UNKNOWN: "템플릿 없음"}

# The camera settings_json key that turns on the output a stream type reads; a camera with it off sends
# nothing for that field (GetEntitySettings tells which)
OUTPUT_KEYS = {RGB: "imageType_Compressed", RGB_RAW: "imageType_Rgb", H264: "imageType_H264",
               DEPTH: "imageType_Depth", SEMANTIC: "imageType_Semantic", INSTANCE: "imageType_Instance"}
OUTPUT_NAMES = {RGB: "Compressed", RGB_RAW: "RGB", H264: "H.264", DEPTH: "Depth", SEMANTIC: "Semantic",
                INSTANCE: "Instance"}

_lock = threading.Lock()
_by_name: Optional[Dict[str, str]] = None
_kinds: Dict[str, str] = {}
_remote: Dict[str, str] = {}       # template name -> cached copy of the simulator's template
_differs: Dict[str, bool] = {}     # template name -> simulator's fields differ from the local file
CACHE_DIR = os.path.join(tempfile.gettempdir(), "simcontrol_templates")


def _load(path: str) -> dict:
    with open(path, encoding="utf-8-sig") as f:
        return json.load(f)


def _index() -> Dict[str, str]:
    """Template name inside each local file -> path (built once)."""
    global _by_name
    with _lock:
        if _by_name is None:
            found: Dict[str, str] = {}
            for path in iter_template_paths() or ():
                try:
                    name = _load(path).get("messageTemplate", {}).get("name")
                except (OSError, ValueError):
                    continue
                if name:
                    found.setdefault(str(name), path)
            _by_name = found
        return _by_name


# Built-in templates the simulator renamed: a simulator before the rename, or a suite saved before
# it, still reports the old name
RENAMED = {"Camera RGB": "Camera Compressed"}


def use_simulator_templates(templates: List[dict]) -> int:
    """Keep the simulator's own templates (GetNetworkTemplates with include_content). Returns how many."""
    os.makedirs(CACHE_DIR, exist_ok=True)
    kept = 0
    for t in templates:
        name, content = str(t.get("name", "")), t.get("content_json") or ""
        if not name or not content:
            continue
        try:
            sim = json.loads(content)
        except ValueError:
            continue
        path = os.path.join(CACHE_DIR, re.sub(r'[\\/:*?"<>|]', "_", name) + ".tmpl")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(sim, f, ensure_ascii=False, indent=1)
        local = local_template(name)
        try:
            differs = bool(local) and _variables(_load(local)) != _variables(sim)
        except (OSError, ValueError):
            differs = False
        with _lock:
            _remote[name] = path
            _differs[name] = differs
            _kinds.pop(path, None)
        kept += 1
    return kept


def from_simulator(name: str) -> bool:
    return RENAMED.get(name, name) in _remote


def differs_from_local(name: str) -> bool:
    return _differs.get(RENAMED.get(name, name), False)


def find_template(name: str) -> Optional[str]:
    """Template file of a simulator template name: the simulator's own copy, else the local file."""
    name = RENAMED.get(name, name)
    with _lock:
        remote = _remote.get(name)
    return remote or local_template(name)


def local_template(name: str) -> Optional[str]:
    """Local file of a template name: by the name inside the file, then by file name."""
    name = RENAMED.get(name, name)
    path = _index().get(name)
    if path:
        return path
    return resolve_template_path(name if name.endswith(".tmpl") else name + ".tmpl")


def _variables(template: dict) -> List[str]:
    out: List[str] = []
    for seg in template.get("messageTemplate", {}).get("segmentList", []) or []:
        for field in seg.get("fieldList", []) or []:
            out.append(str(field.get("variableName", "")))
    return out


def classify_fields(variables: List[str]) -> str:
    v = set(variables)
    joined = " ".join(variables)
    if "camera_attributes.depth.image_data" in v:
        return DEPTH
    if "camera_attributes.semantic.image_data" in v:
        return SEMANTIC
    if "camera_attributes.instance.image_data" in v:
        return INSTANCE
    if "camera_attributes.rgb.image_data" in v:
        return RGB_RAW
    if "camera_attributes.h264.data" in v:
        return H264
    has_jpg = "camera_attributes.compressed.image_data" in v
    has_box = "bounding_box_2d." in joined or "bounding_box_3D8_points." in joined
    if has_jpg:
        return RGB_BBOX if has_box else RGB
    if "bounding_box_3D8_points." in joined:
        return BBOX_3D
    if "bounding_box_2d." in joined:
        return BBOX_2D
    if "lidar_attributes.lidar_sensor_data.point_cloud.data" in v:
        return LIDAR
    if "radar_attributes.radar_sensor_data.detection_count" in v:
        return RADAR_DETECTIONS
    if "radar_attributes.radar_sensor_data.object_count" in v:
        return RADAR_OBJECTS
    return MESSAGE


def classify(path: Optional[str]) -> str:
    if not path:
        return UNKNOWN
    with _lock:
        if path in _kinds:
            return _kinds[path]
    try:
        kind = classify_fields(_variables(_load(path)))
    except (OSError, ValueError):
        kind = UNKNOWN
    with _lock:
        _kinds[path] = kind
    return kind


# Interfaces the simulator builds without a .tmpl (the template name alone says what they send)
BUILT_IN = {"camerartpvideo": RTP_VIDEO}


def type_of(template_name: str) -> str:
    """Stream type of a template name: a built-in interface, else from its template's fields."""
    return BUILT_IN.get(template_name.lower()) or classify(find_template(template_name))


def kind_of(template_name: str) -> str:
    return type_of(template_name)


def group(kind: str) -> str:
    """Interface list column: 카메라 / LiDAR / 레이더 / 메시지."""
    if kind in CAMERA:
        return "카메라"
    if kind == LIDAR:
        return "LiDAR"
    if kind in (RADAR_OBJECTS, RADAR_DETECTIONS):
        return "레이더"
    return "메시지"
