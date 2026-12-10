from __future__ import annotations

"""Small widgets DearPyGui does not have.

add_switch: an on/off switch (rounded track + knob) with an optional label; click the track or
the label to flip it. get_switch / set_switch read and change it without calling the callback.
"""

from typing import Any, Callable, Dict, Optional

import dearpygui.dearpygui as dpg

TRACK_W, TRACK_H = 44, 24
KNOB_PAD = 3
C_ON = (52, 123, 255)
C_OFF = (68, 67, 80)
C_KNOB = (236, 238, 244)
C_LABEL = (231, 232, 238)
C_DISABLED = (120, 120, 130)

_state: Dict[str, Dict[str, Any]] = {}


def add_switch(tag: str, label: str = "", default: bool = False,
               callback: Optional[Callable[[bool], None]] = None, parent: int | str = 0) -> str:
    kwargs = {"parent": parent} if parent else {}
    with dpg.group(horizontal=True, tag=tag, **kwargs):
        with dpg.drawlist(width=TRACK_W, height=TRACK_H, tag=f"{tag}_dl"):
            dpg.draw_rectangle((0, 0), (TRACK_W, TRACK_H), rounding=TRACK_H / 2,
                               fill=C_OFF, color=C_OFF, tag=f"{tag}_track")
            r = TRACK_H / 2 - KNOB_PAD
            dpg.draw_circle((TRACK_H / 2, TRACK_H / 2), r, fill=C_KNOB, color=C_KNOB, tag=f"{tag}_knob")
        if label:
            dpg.add_text(label, tag=f"{tag}_label", color=C_LABEL)
    _state[tag] = {"value": bool(default), "callback": callback, "enabled": True}
    with dpg.item_handler_registry(tag=f"{tag}_handlers"):
        dpg.add_item_clicked_handler(callback=lambda s, a, u: _toggle(u), user_data=tag)
    dpg.bind_item_handler_registry(f"{tag}_dl", f"{tag}_handlers")
    if label:
        dpg.bind_item_handler_registry(f"{tag}_label", f"{tag}_handlers")
    _draw(tag)
    return tag


def get_switch(tag: str) -> bool:
    return bool(_state[tag]["value"])


def set_switch(tag: str, value: bool) -> None:
    _state[tag]["value"] = bool(value)
    _draw(tag)


def enable_switch(tag: str, enabled: bool) -> None:
    _state[tag]["enabled"] = enabled
    _draw(tag)


def _toggle(tag: str) -> None:
    st = _state.get(tag)
    if st is None or not st["enabled"]:
        return
    st["value"] = not st["value"]
    _draw(tag)
    if st["callback"] is not None:
        st["callback"](st["value"])


def _draw(tag: str) -> None:
    st = _state[tag]
    on, enabled = st["value"], st["enabled"]
    fill = C_ON if on else C_OFF
    if not enabled:
        fill = tuple(int(c * 0.6) for c in fill)
    dpg.configure_item(f"{tag}_track", fill=fill, color=fill)
    cx = TRACK_W - TRACK_H / 2 if on else TRACK_H / 2
    dpg.configure_item(f"{tag}_knob", center=(cx, TRACK_H / 2))
    if dpg.does_item_exist(f"{tag}_label"):
        dpg.configure_item(f"{tag}_label", color=C_LABEL if enabled else C_DISABLED)
