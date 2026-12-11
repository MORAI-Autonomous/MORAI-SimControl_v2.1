from __future__ import annotations

"""Small widgets DearPyGui does not have.

add_switch: an on/off switch (rounded track + knob) with an optional label; click the switch or
the label to flip it. get_switch / set_switch read and change it without calling the callback.

The switch is an image button over textures drawn once with numpy: drawlists do not report clicks
reliably, buttons do.
"""

from typing import Any, Callable, Dict, Optional

import dearpygui.dearpygui as dpg
import numpy as np

TRACK_W, TRACK_H = 44, 24
KNOB_PAD = 3
SUPERSAMPLE = 4
C_ON = (52, 123, 255)
C_OFF = (68, 67, 80)
C_KNOB = (236, 238, 244)
C_LABEL = (231, 232, 238)
C_DISABLED = (120, 120, 130)

_state: Dict[str, Dict[str, Any]] = {}
_textures: Dict[str, str] = {}


def _render(on: bool, enabled: bool) -> np.ndarray:
    s = SUPERSAMPLE
    w, h = TRACK_W * s, TRACK_H * s
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32) + 0.5
    r = h / 2
    # Track: a capsule (distance to the segment between the two end centres).
    cx = np.clip(xx, r, w - r)
    track = (xx - cx) ** 2 + (yy - r) ** 2 <= r * r
    knob_r = r - KNOB_PAD * s
    kx = w - r if on else r
    knob = (xx - kx) ** 2 + (yy - r) ** 2 <= knob_r * knob_r
    fill = np.array(C_ON if on else C_OFF, np.float32)
    if not enabled:
        fill *= 0.6
    img = np.zeros((h, w, 4), np.float32)
    img[track, :3] = fill / 255.0
    img[track, 3] = 1.0
    img[knob, :3] = np.array(C_KNOB, np.float32) / 255.0
    img[knob, 3] = 1.0
    img = img.reshape(TRACK_H, s, TRACK_W, s, 4).mean(axis=(1, 3))
    return img.ravel()


def _texture(on: bool, enabled: bool) -> str:
    key = f"switch_tex_{int(on)}{int(enabled)}"
    if key not in _textures:
        if not dpg.does_item_exist("switch_tex_registry"):
            dpg.add_texture_registry(tag="switch_tex_registry")
        dpg.add_static_texture(TRACK_W, TRACK_H, _render(on, enabled), tag=key, parent="switch_tex_registry")
        if not dpg.does_item_exist("th_switch"):
            with dpg.theme(tag="th_switch"):
                with dpg.theme_component(dpg.mvImageButton):
                    for col in (dpg.mvThemeCol_Button, dpg.mvThemeCol_ButtonHovered, dpg.mvThemeCol_ButtonActive):
                        dpg.add_theme_color(col, (0, 0, 0, 0))
                    dpg.add_theme_style(dpg.mvStyleVar_FramePadding, 0, 0)
        _textures[key] = key
    return _textures[key]


def add_switch(tag: str, label: str = "", default: bool = False,
               callback: Optional[Callable[[bool], None]] = None, parent: int | str = 0,
               off_label: str = "") -> str:
    """off_label: a two-way switch ("한 번 ⬤ 주기"); off_label sits on the left, label on the right,
    and the active side is drawn bright."""
    _state[tag] = {"value": bool(default), "callback": callback, "enabled": True, "two_way": bool(off_label)}
    tex = _texture(bool(default), True)
    for other in ((True, True), (False, True), (True, False), (False, False)):
        _texture(*other)
    kwargs = {"parent": parent} if parent else {}
    with dpg.group(horizontal=True, tag=tag, **kwargs):
        if off_label:
            dpg.add_button(label=off_label, tag=f"{tag}_off", callback=lambda s, a, u: _set_from_click(u, False),
                           user_data=tag)
            dpg.bind_item_theme(f"{tag}_off", _label_theme())
        dpg.add_image_button(tex, tag=f"{tag}_btn", width=TRACK_W, height=TRACK_H,
                             callback=lambda s, a, u: _toggle(u), user_data=tag)
        dpg.bind_item_theme(f"{tag}_btn", "th_switch")
        if label:
            click = (lambda s, a, u: _set_from_click(u, True)) if off_label else (lambda s, a, u: _toggle(u))
            dpg.add_button(label=label, tag=f"{tag}_label", callback=click, user_data=tag)
            dpg.bind_item_theme(f"{tag}_label", _label_theme())
    _draw(tag)
    return tag


def _label_theme() -> str:
    if not dpg.does_item_exist("th_switch_label"):
        with dpg.theme(tag="th_switch_label"):
            with dpg.theme_component(dpg.mvButton):
                for col in (dpg.mvThemeCol_Button, dpg.mvThemeCol_ButtonHovered, dpg.mvThemeCol_ButtonActive):
                    dpg.add_theme_color(col, (0, 0, 0, 0))
                dpg.add_theme_style(dpg.mvStyleVar_FramePadding, 2, 2)
    return "th_switch_label"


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


def _set_from_click(tag: str, value: bool) -> None:
    st = _state.get(tag)
    if st is not None and st["value"] != value:
        _toggle(tag)


def _draw(tag: str) -> None:
    st = _state[tag]
    # A two-way switch keeps its track blue: both sides are valid choices, not on/off.
    on_look = True if st.get("two_way") else st["value"]
    tex = _texture(on_look, st["enabled"]) if not st.get("two_way") else _two_way_texture(st["value"], st["enabled"])
    dpg.configure_item(f"{tag}_btn", texture_tag=tex)
    if st.get("two_way"):
        bright, dim = C_LABEL, C_DISABLED
        _label_color(f"{tag}_off", dim if st["value"] else bright)
        _label_color(f"{tag}_label", bright if st["value"] else dim)


def _two_way_texture(right: bool, enabled: bool) -> str:
    key = f"switch2_tex_{int(right)}{int(enabled)}"
    if key not in _textures:
        _texture(True, True)  # makes the registry and theme
        img = _render(True, enabled)
        if not right:
            # Same blue track, knob on the left.
            img = _render_knob_left(enabled)
        dpg.add_static_texture(TRACK_W, TRACK_H, img, tag=key, parent="switch_tex_registry")
        _textures[key] = key
    return _textures[key]


def _render_knob_left(enabled: bool) -> np.ndarray:
    img = _render(True, enabled).reshape(TRACK_H, TRACK_W, 4)
    return img[:, ::-1, :].ravel()


def _label_color(tag: str, color) -> None:
    if not dpg.does_item_exist(tag):
        return
    theme = f"th_switch_label_{color[0]}"
    if not dpg.does_item_exist(theme):
        with dpg.theme(tag=theme):
            with dpg.theme_component(dpg.mvButton):
                for col in (dpg.mvThemeCol_Button, dpg.mvThemeCol_ButtonHovered, dpg.mvThemeCol_ButtonActive):
                    dpg.add_theme_color(col, (0, 0, 0, 0))
                dpg.add_theme_color(dpg.mvThemeCol_Text, color)
                dpg.add_theme_style(dpg.mvStyleVar_FramePadding, 2, 2)
    dpg.bind_item_theme(tag, theme)


def browse_file(target_tag: str, title: str, filetypes: list, on_error: Optional[Callable[[str], None]] = None) -> None:
    """Open the system's file dialog (tkinter, on its own thread) and put the chosen path into target_tag."""
    import os
    import threading

    from utils import ui_queue

    current = (dpg.get_value(target_tag) or "").strip().strip('"')
    start = os.path.dirname(current) if current else ""

    def worker() -> None:
        try:
            import tkinter
            from tkinter import filedialog
            root = tkinter.Tk()
            root.withdraw()
            root.attributes("-topmost", True)
            path = filedialog.askopenfilename(parent=root, title=title, initialdir=start or None,
                                              filetypes=filetypes + [("모든 파일", "*.*")])
            root.destroy()
        except Exception as exc:
            if on_error:
                ui_queue.post(lambda e=str(exc): on_error(e))
            return
        if path:
            ui_queue.post(lambda p=os.path.normpath(path): dpg.set_value(target_tag, p))
    threading.Thread(target=worker, daemon=True).start()
