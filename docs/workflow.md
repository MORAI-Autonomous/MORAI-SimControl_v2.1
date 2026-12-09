# Development Workflow

## Steps

1. Understand the request.
   Find the related files and functions first.

2. Keep the change small.
   Check whether a minimal change is enough.

3. Implement.
   Read an existing file before changing it.

4. Check the rules.
   - `from __future__ import annotations`
   - UI changes from a background thread go through `ui_queue.post()`
   - ASCII labels in DearPyGUI ([dearpygui.md](dearpygui.md))
   - the panel `init(callback)` pattern

5. Verify.
   Syntax check, related tests, and documentation updates.

---

## Common mistakes

| Situation | Wrong | Right |
|---|---|---|
| UI change from a background thread | calling `dpg.set_value()` directly | `ui_queue.post()` |
| Type hints on Python 3.8 | assuming newer syntax | `from __future__ import annotations` |
| DearPyGUI tabs | `add_tab_bar` | buttons + show/hide |
| Button labels | Unicode icons | ASCII text |
| Panel dependencies | importing the main module | `init(callback)` |
| Dynamic UI tags | assuming the item exists | `does_item_exist()` check |
| Large files | reading the whole file | search first, read only the needed part |
| Logging every tick | calling `log.append()` repeatedly | `status_cb` + `set_value()` |

---

## Changing a legacy TCP interface

1. Edit `src/transport/message_schema.py`
2. `python tools/gen/gen_tcp_docs.py`
3. `python tools/gen/gen_tcp_docs.py --check`
4. `python -m pytest tests/test_tcp_payloads.py`

`docs/tcp-api.md` is generated; do not edit it by hand. See also
[tcp-interface-checklist.md](tcp-interface-checklist.md).

---

## Fixed Step performance

Look at the client and the simulator separately. On the client side, check first:

- excessive TCP send/receive logging
- `log.append()` on every tick
- O(n) path searches
- unnecessary callback chains

`tools/measure/` has the RTF and determinism measurement tools.
