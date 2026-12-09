# DearPyGUI Rules

## Buttons and show/hide instead of tab bars

This project uses buttons with `show`/`hide` instead of `dpg.add_tab_bar`, because tab bars caused
width and scroll-area layout problems.

```python
def _select_tab(name: str) -> None:
    dpg.configure_item("panel_a", show=(name == "a"))
    dpg.configure_item("panel_b", show=(name == "b"))
```

```python
with dpg.group(horizontal=True):
    dpg.add_button(label=" Tab A ", callback=lambda: _select_tab("a"))
    dpg.add_button(label=" Tab B ", callback=lambda: _select_tab("b"))
```

---

## No Unicode icons

Special Unicode characters can break with the default DearPyGUI font on some systems. Button labels
are plain ASCII text, for example:

- `Reset Defaults`
- `Start`
- `Stop`

---

## Dynamic textures

Camera and debug frames are shown with a `dynamic_texture`.

```python
blank = [0.0] * (W * H * 4)
with dpg.texture_registry():
    dpg.add_dynamic_texture(W, H, blank, tag="my_texture")
```

Updates pass an RGBA float32 1D array.

```python
ui_queue.post(lambda d=rgba_f32: dpg.set_value("my_texture", d))
```

On Python 3.13 a `threading.Thread` subclass must not use internal names such as `_handle()` as
method names: they clash with the base class.

---

## Guard with does_item_exist

A callback or asynchronous update may run after its dynamic UI was deleted. Always check
`dpg.does_item_exist()` first.

```python
if dpg.does_item_exist("my_tag"):
    dpg.set_value("my_tag", value)
```

---

## Where to use the scroll API

Call `set_y_scroll` and `get_y_scroll_max` only on a `ChildWindow` or `Window`. Calling them on an
`InputText` can raise a DPG error.

---

## collapsing_header

Use `collapsing_header` to separate features within one section.

```python
with dpg.collapsing_header(label="Manual Control", default_open=True):
    ...
```

---

## Rebuilding dynamic UI

UI whose item count changes (such as one row per vehicle) is rebuilt by clearing its container group.

```python
dpg.add_group(tag="my_container")
```

```python
def _rebuild(count: int) -> None:
    dpg.delete_item("my_container", children_only=True)
    for i in range(count):
        with dpg.group(parent="my_container"):
            dpg.add_input_text(tag=f"my_input_{i}")
```

Notes:

- After `children_only=True`, pass `parent=` explicitly again.
- Update functions that refer to dynamic tags need a `does_item_exist()` check.

---

## Slider helper pattern

Shared helpers such as `_slider()` and `_slider_int()` in `src/panels/lane_control_panel.py` keep the
UI consistent. They usually include:

- label
- slider/input widget
- tooltip
- conditional `show`

---

## Viewport resize rule

Do not change the layout inside the viewport resize callback. The callback only sets a dirty flag;
the main loop applies the layout.

```python
def _mark_layout_dirty():
    global _layout_dirty
    _layout_dirty = True

dpg.set_viewport_resize_callback(_mark_layout_dirty)
```

This avoids broken hit-testing, scrolling and layout while the window is moved or resized.
