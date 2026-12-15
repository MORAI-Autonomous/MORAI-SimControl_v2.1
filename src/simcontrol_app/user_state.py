from __future__ import annotations

"""What the user set up, kept between runs (one JSON file per user).

Settings and layout only: nothing that moves the simulator (sending, playback, driving, recording)
starts again by itself. Values the simulator holds (time mode) are read from it, not kept here.

The app collects a snapshot about once a second; a changed snapshot is written after a short quiet
spell and again on exit. A missing, unreadable or other-version file starts from the defaults.
"""

import inspect
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

import dearpygui.dearpygui as dpg

from simcontrol_app import log_store, widgets

VERSION = 1
SAVE_AFTER_SEC = 1.5
RECENT_SUITES = 5

# Plain input widgets kept by tag. A tag missing from the UI is skipped, so a renamed field only loses
# its saved value. Combos filled from the simulator (vehicles) keep a saved value that is in the list.
WIDGET_TAGS = (
    # send: vehicle control
    "sa_hz",
    # send: object placement
    "pt_type", "pt_cs", "pt_count", "pt_gap", "pt_prefix", "pt_ahead",
    # replay
    "rp_fp_swa_max", "rp_fp_mode", "rp_fp_save", "rp_tp_rate",
    # examples: path follow
    "pf_source", "pf_csv", "pf_closed", "pf_speed",
    # examples: chaser
    "cs_mode", "cs_factor", "cs_fixed", "cs_max", "cs_trigger", "cs_stop",
    # recorder
    "rec_hz",
)
SWITCH_TAGS = ("sa_sw_send", "sa_sw_input")
# Picks of the suite's own objects: kept per suite, so another suite starts from its own (or the defaults)
SUITE_WIDGET_TAGS = ("pt_ref", "rp_fp_vehicle", "cs_chaser", "cs_target")

_data: Dict[str, Any] = {}
_saved_text = ""
_dirty_at: Optional[float] = None


def file_path() -> Path:
    if sys.platform.startswith("win"):
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / "MORAI" / "SimControl"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "morai-simcontrol"
    return base / "state.json"


def load() -> None:
    global _data, _saved_text
    path = file_path()
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        _data = {}
        return
    except OSError as exc:
        log_store.warn("설정", f"저장된 설정을 읽지 못해 기본값으로 시작합니다: {exc}")
        _data = {}
        return
    try:
        data = json.loads(text)
    except ValueError:
        log_store.warn("설정", f"저장된 설정 파일이 깨져 기본값으로 시작합니다: {path}")
        _data = {}
        return
    if not isinstance(data, dict) or data.get("version") != VERSION:
        log_store.info("설정", "저장된 설정의 버전이 달라 기본값으로 시작합니다")
        _data = {}
        return
    _data, _saved_text = data, text


def get(key: str, default: Any = None) -> Any:
    return _data.get(key, default)


def update(values: Dict[str, Any]) -> None:
    """Merge a snapshot; a change is written after SAVE_AFTER_SEC without further change."""
    global _dirty_at
    changed = False
    for k, v in values.items():
        if _data.get(k) != v:
            _data[k] = v
            changed = True
    if changed:
        _dirty_at = time.monotonic()


def tick() -> None:
    if _dirty_at is not None and time.monotonic() - _dirty_at >= SAVE_AFTER_SEC:
        save()


def save() -> None:
    global _dirty_at, _saved_text
    _dirty_at = None
    _data["version"] = VERSION
    text = json.dumps(_data, ensure_ascii=False, indent=1, sort_keys=True)
    if text == _saved_text:
        return
    path = file_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
        _saved_text = text
    except OSError as exc:
        log_store.warn("설정", f"설정을 저장하지 못했습니다: {exc}")


def reset() -> None:
    """Forget everything; the defaults apply from the next start."""
    global _data, _dirty_at, _saved_text
    _data, _dirty_at, _saved_text = {}, None, ""
    try:
        file_path().unlink()
    except FileNotFoundError:
        pass
    except OSError as exc:
        log_store.warn("설정", f"설정 파일을 지우지 못했습니다: {exc}")


def add_recent_suite(path: str) -> None:
    recent: List[str] = [p for p in get("recent_suites", []) if p != path]
    update({"recent_suites": [path] + recent[:RECENT_SUITES - 1], "suite": path})


# ---- widgets ---------------------------------------------------------------------------------------

def capture_widgets(tags: Iterable[str] = WIDGET_TAGS, switches: Iterable[str] = SWITCH_TAGS) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for tag in tags:
        if dpg.does_item_exist(tag):
            out[tag] = dpg.get_value(tag)
    for tag in switches:
        if dpg.does_item_exist(tag):
            out[tag] = widgets.get_switch(tag)
    return out


def apply_widgets(values: Dict[str, Any], switches: Iterable[str] = SWITCH_TAGS) -> None:
    """Set saved values and run each widget's callback, so dependent fields follow as after a click."""
    switches = set(switches)
    for tag, value in values.items():
        if not dpg.does_item_exist(tag):
            continue
        try:
            if tag in switches:
                if widgets.get_switch(tag) != bool(value):
                    widgets._set_from_click(tag, bool(value))
                continue
            if dpg.get_value(tag) == value:
                continue
            dpg.set_value(tag, value)
            _run_callback(tag, value)
        except Exception as exc:  # a value of the wrong type for a changed widget
            log_store.warn("설정", f"저장된 값을 적용하지 못했습니다: {tag} ({exc})")


def _run_callback(tag: str, value: Any) -> None:
    cb = dpg.get_item_callback(tag)
    if cb is None:
        return
    args = (tag, value, dpg.get_item_user_data(tag))
    try:
        n = len([p for p in inspect.signature(cb).parameters.values()
                 if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)])
    except (TypeError, ValueError):
        n = 3
    cb(*args[:n])
