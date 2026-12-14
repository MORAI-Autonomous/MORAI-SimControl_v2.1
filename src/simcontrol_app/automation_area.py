"""Automation area: call any simulator API by name with a JSON request (GetApiInfo + GetApiSchema).

The list, the request skeleton and the response all come from the simulator, so a new API shows up here
without a change to SimControl. A call made here can be copied as the Python line that makes the same
call with the automation client.
"""
from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional

import dearpygui.dearpygui as dpg
from google.protobuf import descriptor as pb_descriptor

from simcontrol_app import log_store
from simcontrol_app.automation_test_tab import AutomationTestTab
from utils import ui_queue

C_TEXT = (231, 232, 238)
C_MUTED = (160, 162, 175)
C_FAINT = (120, 122, 135)
C_PASS = (80, 200, 120)
C_FAIL = (235, 90, 90)
C_WARN = (240, 170, 60)
LIST_W = 300
HISTORY_MAX = 50
RESPONSE_MAX_CHARS = 200_000  # a camera image in base64 would freeze the text box
CODE_MAX_LINES = 30_000       # lines in the code view; the rest is summarised
CODE_STR_MAX = 300            # long strings are cut in the code view (copy gives the whole response)
INDENT = "  "

# JSON colours of the VS Code Dark+ theme
J_KEY = (156, 220, 254)
J_STR = (206, 145, 120)
J_NUM = (181, 206, 168)
J_LIT = (86, 156, 214)    # true / false / null
J_PUNCT = (150, 150, 160)
J_HIT_BG = (70, 60, 25)       # lines that hold the search word
J_CUR_BG = (180, 120, 20)     # the line 다음 is on
J_GUIDE = (60, 62, 72)
J_LINENO = (95, 97, 110)
J_NOTE = (106, 153, 85)   # comment green
BRACKETS = [(255, 215, 0), (218, 112, 214), (23, 159, 255)]  # bracket pair colours by depth

# Opcode group (opcode >> 16) -> list heading
GROUPS = {
    0x0101: "System", 0x0102: "Time", 0x0104: "Entity", 0x0105: "Scenario", 0x0107: "Catalog",
    0x0108: "View", 0x0109: "Road", 0x010A: "Network", 0x010B: "Data Gen", 0x010C: "Continuous",
    0x010D: "Environment", 0x010E: "Traffic Signal",
}
# Calls that only read; anything else may change the simulator and gets the warning colour
READ_PREFIXES = ("Get", "List", "Find", "ScreenToWorld", "Capture")


@dataclass
class Call:
    op: str
    request: str
    response: str
    ok: bool
    ms: float
    at: float


def is_read_only(op: str) -> bool:
    return op.startswith(READ_PREFIXES)


def skeleton(desc: pb_descriptor.Descriptor, depth: int = 0) -> Dict[str, Any]:
    """Request template of a message: every field with a placeholder value (first enum name, one list item)."""
    out: Dict[str, Any] = {}
    for f in desc.fields:
        if f.type == f.TYPE_MESSAGE:
            if f.message_type.GetOptions().map_entry:
                value: Any = {}
            elif depth >= 3:
                value = {}
            else:
                value = skeleton(f.message_type, depth + 1)
        elif f.type == f.TYPE_ENUM:
            value = f.enum_type.values[0].name if f.enum_type.values else 0
        elif f.type == f.TYPE_BOOL:
            value = False
        elif f.type in (f.TYPE_STRING,):
            value = ""
        elif f.type == f.TYPE_BYTES:
            value = ""
        elif f.type in (f.TYPE_FLOAT, f.TYPE_DOUBLE):
            value = 0.0
        else:
            value = 0
        is_repeated = getattr(f, "is_repeated", None)
        repeated = is_repeated if isinstance(is_repeated, bool) else f.label == f.LABEL_REPEATED
        if repeated and not (f.type == f.TYPE_MESSAGE and f.message_type.GetOptions().map_entry):
            value = [value]
        out[f.name] = value
    return out


def python_line(op: str, fields: Dict[str, Any]) -> str:
    """The automation-client call that sends the same request."""
    if not fields:
        return f'client.call("{op}")'
    if all(k.isidentifier() and k not in ("op_name",) for k in fields):
        args = ", ".join(f"{k}={_py(v)}" for k, v in fields.items())
        return f'client.call("{op}", {args})'
    return f'client.call("{op}", **{_py(fields)})'


def _py(value: Any) -> str:
    """A JSON value as Python source (true -> True, null -> None)."""
    if isinstance(value, bool) or value is None:
        return repr(value)
    if isinstance(value, dict):
        return "{" + ", ".join(f"{json.dumps(k, ensure_ascii=False)}: {_py(v)}" for k, v in value.items()) + "}"
    if isinstance(value, list):
        return "[" + ", ".join(_py(v) for v in value) + "]"
    return json.dumps(value, ensure_ascii=False)


class AutomationArea:
    def __init__(self, call: Callable[..., Dict[str, Any]], get_client: Callable[[], Any]) -> None:
        self._call = call
        self._get_client = get_client
        self.selected: Optional[str] = None
        self.history: List[Call] = []
        self._ops_key: Optional[tuple] = None
        self._busy = False
        self._last_fields: Dict[str, Any] = {}
        self._open: Dict[int, bool] = {}     # group -> header open, kept across list rebuilds
        self._items: Dict[str, int] = {}     # API name -> its selectable
        self.mono_font = 0                   # set by the app: fixed-width font for JSON
        self.split = 0.5                     # request share of the request + response width
        self._size = (0, 0)
        self._pending: Optional[Dict[str, Any]] = None  # saved state waiting for the API list
        self.tab = "test"   # tests are the main use; single API calls come second
        self.tests = AutomationTestTab(self._target)

    # ---- build ----------------------------------------------------------------

    def _target(self) -> tuple:
        client = self._get_client()
        if client is not None:
            return client.host, client.port
        return dpg.get_value("in_host") if dpg.does_item_exist("in_host") else "127.0.0.1", \
            dpg.get_value("in_port") if dpg.does_item_exist("in_port") else 20000

    def _set_tab(self, key: str) -> None:
        self.tab = key
        dpg.configure_item("au_call_body", show=key == "call")
        self.tests.show(key == "test")
        for k in ("call", "test"):
            dpg.bind_item_theme(f"au_tab_{k}", "th_selected" if k == key else 0)

    def build(self, parent: int | str) -> None:
        with dpg.group(parent=parent, horizontal=True):
            dpg.add_button(tag="au_tab_test", label="Automation Test", callback=lambda: self._set_tab("test"))
            dpg.add_button(tag="au_tab_call", label="API 호출", callback=lambda: self._set_tab("call"))
        self._build_call(parent)
        self.tests.build(parent)
        self._set_tab(self.tab)

    def _build_call(self, parent: int | str) -> None:
        with dpg.group(parent=parent, horizontal=True, tag="au_call_body"):
            with dpg.child_window(tag="au_left", width=LIST_W, border=True):
                dpg.add_input_text(tag="au_search", hint="API 검색", width=-1, callback=lambda: self._fill_list())
                dpg.add_text("", tag="au_count", color=C_FAINT)
                with dpg.child_window(tag="au_list", height=-200, border=False):
                    pass
                dpg.add_separator()
                dpg.add_text("최근 호출", color=C_MUTED)
                with dpg.child_window(tag="au_history", height=-1, border=False):
                    pass
            with dpg.child_window(tag="au_mid", border=True):
                dpg.add_text("왼쪽에서 API 를 고르세요", tag="au_title", color=C_TEXT)
                dpg.add_text("", tag="au_types", color=C_FAINT)
                dpg.add_text("요청 (JSON)", color=C_MUTED)
                dpg.add_input_text(tag="au_request", multiline=True, width=-1, height=-90, tab_input=True)
                with dpg.group(horizontal=True):
                    dpg.add_button(tag="au_btn_call", label="호출", width=120, height=32, callback=self._send)
                    dpg.add_button(label="초기화", height=32, callback=lambda: self._select(self.selected))
                    dpg.add_button(label="Python 코드 복사", height=32, callback=self._copy_python)
                dpg.add_text("", tag="au_req_note", color=C_FAINT)
            # Drag this bar to share the width between request and response
            dpg.add_button(tag="au_split", label="", width=8)
            with dpg.tooltip("au_split"):
                dpg.add_text("끌어서 요청 / 응답 너비 조절")
            with dpg.child_window(tag="au_right", border=True):
                with dpg.group(horizontal=True):
                    dpg.add_text("응답", color=C_MUTED)
                    dpg.add_text("", tag="au_result")
                    dpg.add_button(label="복사", callback=lambda: dpg.set_clipboard_text(dpg.get_value("au_response")))
                with dpg.group(horizontal=True):
                    dpg.add_input_text(tag="au_resp_search", hint="응답에서 찾기 (키·값)", width=-260,
                                       callback=lambda: self._render_response(), on_enter=True)
                    dpg.add_button(label="다음", callback=lambda: self._next_hit())
                    dpg.add_radio_button(["코드", "원문"], tag="au_resp_mode", default_value="코드",
                                         horizontal=True, callback=lambda: self._render_response())
                dpg.add_text("", tag="au_resp_note", color=C_FAINT)
                with dpg.child_window(tag="au_resp_code", border=False, height=-1, horizontal_scrollbar=True):
                    pass
                dpg.add_input_text(tag="au_response", multiline=True, readonly=True, width=-1, height=-1, show=False)
        if self.mono_font:
            for tag in ("au_request", "au_response"):
                dpg.bind_item_font(tag, self.mono_font)

    def set_size(self, width: int, height: int) -> None:
        height -= 32  # tab buttons
        self._size = (width, height)
        self.tests.set_size(width, height)
        for tag in ("au_left", "au_mid", "au_right", "au_split"):
            dpg.configure_item(tag, height=height)
        self._apply_split()

    def _apply_split(self) -> None:
        width = self._size[0]
        both = max(600, width - LIST_W - 40)
        mid = int(both * self.split)
        dpg.configure_item("au_mid", width=mid)
        dpg.configure_item("au_right", width=both - mid)

    def _drag_split(self) -> None:
        # By how far the mouse moved since the press (child windows report no screen rectangle)
        both = max(600, self._size[0] - LIST_W - 40)
        x0, split0 = self._drag_from
        split = min(0.8, max(0.2, split0 + (dpg.get_mouse_pos(local=False)[0] - x0) / both))
        if abs(split - self.split) > 0.002:
            self.split = split
            self._apply_split()

    def tick(self, shown: bool) -> None:
        if not shown:
            return
        self.tests.tick()
        client = self._get_client()
        key = (id(client), len(getattr(client, "opcodes", {}) or {})) if client is not None else None
        if key != self._ops_key:
            self._ops_key = key
            self._fill_list()
            self._apply_pending()
        if getattr(self, "_scroll_pending", False):
            self._scroll_to_hit()
        # The bar's own press is not reliable in the main loop: track the mouse instead
        down = dpg.is_mouse_button_down(dpg.mvMouseButton_Left)
        if down and not getattr(self, "_dragging", False) and dpg.is_item_hovered("au_split"):
            self._dragging = True
            self._drag_from = (dpg.get_mouse_pos(local=False)[0], self.split)
        elif not down:
            self._dragging = False
        if getattr(self, "_dragging", False):
            self._drag_split()

    # ---- list -----------------------------------------------------------------

    def _ops(self) -> Dict[str, Dict[str, Any]]:
        client = self._get_client()
        ops = getattr(client, "opcodes", None) or {}
        # Legacy opcodes (top byte 0) have their own framing; the area calls Proto APIs only
        return {n: o for n, o in ops.items() if (o["opcode"] >> 24) != 0}

    def _fill_list(self) -> None:
        for g, tag in getattr(self, "_headers", {}).items():
            if dpg.does_item_exist(tag):
                self._open[g] = bool(dpg.get_value(tag))
        self._headers: Dict[int, int] = {}
        self._items = {}
        dpg.delete_item("au_list", children_only=True)
        ops = self._ops()
        if not ops:
            dpg.set_value("au_count", "시뮬레이터에 연결하면 API 목록이 나옵니다")
            return
        word = dpg.get_value("au_search").strip().lower()
        groups: Dict[int, List[str]] = {}
        for name, op in ops.items():
            if word and word not in name.lower():
                continue
            groups.setdefault(op["opcode"] >> 16, []).append(name)
        if self._pending is not None:
            self._open.update({int(g, 16): True for g in self._pending.get("open", [])})
        shown = sum(len(v) for v in groups.values())
        dpg.set_value("au_count", f"{shown} / {len(ops)}개")
        for g in sorted(groups):
            label = f"{GROUPS.get(g, 'Other')}  ({len(groups[g])})"
            with dpg.collapsing_header(label=label, parent="au_list",
                                       default_open=bool(word) or self._open.get(g, False)) as header:
                self._headers[g] = header
                for name in sorted(groups[g]):
                    self._items[name] = dpg.add_selectable(label=("  " if is_read_only(name) else "● ") + name,
                                       default_value=name == self.selected,
                                       callback=lambda s, a, u: self._select(u), user_data=name)

    # ---- saved state (user_state) ---------------------------------------------

    def export_state(self) -> Dict[str, Any]:
        for g, tag in getattr(self, "_headers", {}).items():
            if dpg.does_item_exist(tag):
                self._open[g] = bool(dpg.get_value(tag))
        if self._pending is not None:
            return self._pending  # not applied yet: keep what was saved
        return {
            "open": [f"{g:x}" for g, o in self._open.items() if o],
            "selected": self.selected or "",
            "request": dpg.get_value("au_request"),
            "search": dpg.get_value("au_search"),
            "resp_search": dpg.get_value("au_resp_search"),
            "mode": dpg.get_value("au_resp_mode"),
            "split": round(self.split, 3),
            "test_split": round(self.tests.split, 3),
            "tab": self.tab,
            # Requests only: responses can be megabytes (images)
            "history": [{"op": c.op, "request": c.request, "ok": c.ok, "ms": c.ms, "at": c.at}
                        for c in self.history[:20]],
        }

    def restore_state(self, state: Optional[Dict[str, Any]]) -> None:
        """Saved layout now; the picked API and its request once the API list is in (after connect)."""
        if not state:
            return
        self.split = float(state.get("split", 0.5))
        self.tests.split = float(state.get("test_split", self.tests.split))
        self.tests._relayout()
        self._set_tab(state.get("tab", "test"))
        self._apply_split()
        dpg.set_value("au_search", state.get("search", ""))
        dpg.set_value("au_resp_search", state.get("resp_search", ""))
        dpg.set_value("au_resp_mode", state.get("mode", "코드"))
        self.history = [Call(h["op"], h["request"], "(이전 실행의 호출 · 응답은 저장하지 않음)", h["ok"], h["ms"], h["at"])
                        for h in state.get("history", []) if "op" in h]
        self._fill_history()
        self._pending = state
        self._apply_pending()

    def _apply_pending(self) -> None:
        state = self._pending
        if state is None or not self._ops():
            return
        self._pending = None
        self._open.update({int(g, 16): True for g in state.get("open", [])})
        self._fill_list()
        name = state.get("selected", "")
        if name in self._ops():
            self._select(name)
            if state.get("request"):
                dpg.set_value("au_request", state["request"])

    def _select(self, name: Optional[str]) -> None:
        if not name:
            return
        op = self._ops().get(name)
        if op is None:
            return
        self.selected = name
        dpg.set_value("au_title", f"{name}   0x{op['opcode']:08X}")
        dpg.set_value("au_types", f"{op['request_type'] or '(요청 없음)'}  →  {op['response_type'] or '(응답 없음)'}"
                      + ("" if is_read_only(name) else "   · 시뮬레이터 상태를 바꿀 수 있음"))
        dpg.set_value("au_request", json.dumps(self._skeleton(op), ensure_ascii=False, indent=2))
        dpg.set_value("au_req_note", "보낸 필드는 그 값으로 적용됩니다. 바꾸지 않을 필드는 지우세요")
        dpg.bind_item_theme("au_btn_call", "th_primary" if is_read_only(name) else "th_danger")
        # Only the highlight moves; rebuilding the list would fold the groups
        for n, item in self._items.items():
            dpg.set_value(item, n == name)

    def _skeleton(self, op: Dict[str, Any]) -> Dict[str, Any]:
        if not op["request_type"]:
            return {}
        client = self._get_client()
        try:
            return skeleton(client.pool.FindMessageTypeByName(op["request_type"]))
        except Exception:
            return {}

    # ---- call -----------------------------------------------------------------

    def _parse_request(self) -> Optional[Dict[str, Any]]:
        text = dpg.get_value("au_request").strip() or "{}"
        try:
            fields = json.loads(text)
        except ValueError as e:
            dpg.set_value("au_req_note", f"JSON 오류: {e}")
            return None
        if not isinstance(fields, dict):
            dpg.set_value("au_req_note", "요청은 { } 객체여야 합니다")
            return None
        return fields

    def _send(self) -> None:
        if self._busy or not self.selected:
            return
        fields = self._parse_request()
        if fields is None:
            return
        op, text = self.selected, dpg.get_value("au_request")
        self._busy = True
        dpg.set_value("au_result", "호출 중…")
        dpg.configure_item("au_result", color=C_MUTED)

        def worker() -> None:
            start = time.perf_counter()
            try:
                res = self._call(op, **fields)
                ok, body = True, json.dumps(res, ensure_ascii=False, indent=2)
            except Exception as e:
                ok, body = False, f"{type(e).__name__}: {e}"
            ms = (time.perf_counter() - start) * 1000
            ui_queue.post(lambda: self._done(Call(op, text, body, ok, ms, time.time()), fields))

        threading.Thread(target=worker, daemon=True).start()

    def _done(self, call: Call, fields: Dict[str, Any]) -> None:
        self._busy = False
        self._last_fields = fields
        self.history.insert(0, call)
        del self.history[HISTORY_MAX:]
        self._show_call(call)
        self._fill_history()
        (log_store.info if call.ok else log_store.warn)(
            "Automation", f"{call.op} {'OK' if call.ok else '실패'} · {call.ms:.0f} ms")

    def _show_call(self, call: Call) -> None:
        body = call.response
        if len(body) > RESPONSE_MAX_CHARS:
            body = body[:RESPONSE_MAX_CHARS] + f"\n… ({len(call.response):,}자 중 앞부분만 표시, 복사는 전체)"
        dpg.set_value("au_response", body)
        try:
            self._resp_obj = json.loads(call.response) if call.ok else None
        except ValueError:
            self._resp_obj = None
        self._render_response()
        dpg.set_value("au_result", f"{'✓ OK' if call.ok else '✗ 실패'} · {call.op} · {call.ms:.0f} ms")
        dpg.configure_item("au_result", color=C_PASS if call.ok else C_FAIL)

    def _fill_history(self) -> None:
        dpg.delete_item("au_history", children_only=True)
        for i, c in enumerate(self.history):
            stamp = time.strftime("%H:%M:%S", time.localtime(c.at))
            dpg.add_selectable(label=f"{'✓' if c.ok else '✗'} {stamp}  {c.op}", parent="au_history",
                               callback=lambda s, a, u: self._recall(u), user_data=i)

    def _recall(self, index: int) -> None:
        if index >= len(self.history):
            return
        c = self.history[index]
        if c.op != self.selected:
            self._select(c.op)
        dpg.set_value("au_request", c.request)
        self._show_call(c)

    def _copy_python(self) -> None:
        if not self.selected:
            return
        fields = self._parse_request()
        if fields is None:
            return
        line = python_line(self.selected, fields)
        dpg.set_clipboard_text(line)
        dpg.set_value("au_req_note", "복사함: " + (line if len(line) < 120 else line[:117] + "…"))

    # ---- response view --------------------------------------------------------

    def _render_response(self) -> None:
        """Code view: the JSON as an editor shows it (line numbers, Dark+ colours, bracket colours by depth,
        indent guides). JSON held in a string (settings_json) is shown opened. 원문 is the plain text."""
        obj = getattr(self, "_resp_obj", None)
        code = dpg.get_value("au_resp_mode") == "코드" and obj is not None
        dpg.configure_item("au_resp_code", show=code)
        dpg.configure_item("au_response", show=not code)
        dpg.delete_item("au_resp_code", children_only=True)
        dpg.set_value("au_resp_note", "")
        self._hit_lines: List[int] = []
        self._hit_at = -1
        if not code:
            return
        lines = json_lines(obj)
        cut = len(lines) > CODE_MAX_LINES
        lines = lines[:CODE_MAX_LINES]
        word = dpg.get_value("au_resp_search").strip().lower()
        width = len(str(len(lines)))
        with dpg.table(parent="au_resp_code", header_row=False, clipper=True, policy=dpg.mvTable_SizingFixedFit,
                       borders_innerV=False, pad_outerX=False) as table:
            dpg.bind_item_theme(table, self._code_theme())
            if self.mono_font:
                dpg.bind_item_font(table, self.mono_font)
            dpg.add_table_column(width_fixed=True)
            dpg.add_table_column(width_stretch=True)
            for n, segs in enumerate(lines):
                hit = bool(word) and word in "".join(t for t, _c in segs).lower()
                if hit:
                    self._hit_lines.append(n)
                with dpg.table_row():
                    dpg.add_text(str(n + 1).rjust(width), color=J_LINENO)
                    with dpg.group(horizontal=True, horizontal_spacing=0):
                        for text, colour in segs:
                            dpg.add_text(text, color=colour)
        self._n_lines = len(lines)
        notes = [f"{len(lines):,}줄"]
        if word:
            notes.append(f"'{dpg.get_value('au_resp_search').strip()}' {len(self._hit_lines)}줄")
        if cut:
            notes.append(f"앞 {CODE_MAX_LINES:,}줄만 표시 · 전체는 원문 보기나 복사로")
        dpg.set_value("au_resp_note", " · ".join(notes))
        self._paint_hits()
        if self._hit_lines:
            self._next_hit()

    @staticmethod
    def _code_theme() -> str:
        """Editor-tight rows: no gap between lines, a little room after the line number."""
        if not dpg.does_item_exist("th_code_view"):
            with dpg.theme(tag="th_code_view"):
                with dpg.theme_component(dpg.mvAll):
                    dpg.add_theme_style(dpg.mvStyleVar_CellPadding, 6, 1)
                    dpg.add_theme_style(dpg.mvStyleVar_ItemSpacing, 0, 0)
        return "th_code_view"

    def _paint_hits(self) -> None:
        table = dpg.get_item_children("au_resp_code", 1)
        if not table:
            return
        for n in self._hit_lines:
            dpg.highlight_table_row(table[0], n, J_HIT_BG)

    def _next_hit(self) -> None:
        """Moves to the next hit below (wraps to the first); the current line gets the bright colour."""
        if not getattr(self, "_hit_lines", None):
            return
        table = dpg.get_item_children("au_resp_code", 1)
        if table and 0 <= self._hit_at < len(self._hit_lines):
            dpg.highlight_table_row(table[0], self._hit_lines[self._hit_at], J_HIT_BG)
        self._hit_at = (self._hit_at + 1) % len(self._hit_lines)
        line = self._hit_lines[self._hit_at]
        if table:
            dpg.highlight_table_row(table[0], line, J_CUR_BG)
        word = dpg.get_value("au_resp_search").strip()
        dpg.set_value("au_resp_note", f"'{word}' {self._hit_at + 1} / {len(self._hit_lines)}번째 · 줄 {line + 1} "
                      f"(주황 줄, 다음 = 아래로)")
        self._scroll_pending = True
        self._scroll_to_hit()

    def _scroll_to_hit(self) -> None:
        """Scrolls the code view so the current hit sits a third down. The row height comes from the
        scroll range, which is known only after the table has been drawn once: until then it retries on
        the next tick."""
        n_lines = getattr(self, "_n_lines", 0)
        view_h = dpg.get_item_rect_size("au_resp_code")[1]
        total = dpg.get_y_scroll_max("au_resp_code") + view_h
        if not n_lines or total <= view_h:
            return
        row_h = total / n_lines
        line = self._hit_lines[self._hit_at]
        dpg.set_y_scroll("au_resp_code", max(0.0, min(line * row_h - view_h / 3, total - view_h)))
        self._scroll_pending = False


def _embedded_json(value: Any) -> Any:
    """A string that holds a JSON object or list (settings_json and the like), parsed; else None."""
    if isinstance(value, str) and value[:1] in "{[" and len(value) > 1:
        try:
            inner = json.loads(value)
        except ValueError:
            return None
        return inner if isinstance(inner, (dict, list)) else None
    return None


def _scalar(value: Any) -> tuple:
    if isinstance(value, bool) or value is None:
        return json.dumps(value), J_LIT
    if isinstance(value, (int, float)):
        return json.dumps(value), J_NUM
    text = json.dumps(value, ensure_ascii=False)
    if len(text) > CODE_STR_MAX:
        text = text[:CODE_STR_MAX] + "…\""
    return text, J_STR


def json_lines(obj: Any) -> List[List[tuple]]:
    """The value as editor lines: each line a list of (text, colour) segments."""
    out: List[List[tuple]] = []

    def guides(depth: int) -> List[tuple]:
        return [("|  ", J_GUIDE)] * depth

    def emit(value: Any, depth: int, key: Optional[str], comma: bool) -> None:
        head = guides(depth)
        if key is not None:
            head = head + [(json.dumps(key, ensure_ascii=False), J_KEY), (": ", J_PUNCT)]
        inner = _embedded_json(value)
        body = inner if inner is not None else value
        tail = [(",", J_PUNCT)] if comma else []
        if isinstance(body, (dict, list)):
            open_b, close_b = ("{", "}") if isinstance(body, dict) else ("[", "]")
            colour = BRACKETS[depth % len(BRACKETS)]
            note = [("   // JSON string", J_NOTE)] if inner is not None else []
            if not body:
                out.append(head + [(open_b + close_b, colour)] + tail + note)
                return
            out.append(head + [(open_b, colour)] + note)
            items = list(body.items()) if isinstance(body, dict) else [(None, v) for v in body]
            for i, (k, v) in enumerate(items):
                emit(v, depth + 1, k, i < len(items) - 1)
                if len(out) > CODE_MAX_LINES:
                    return
            out.append(guides(depth) + [(close_b, colour)] + tail)
            return
        out.append(head + [_scalar(value)] + tail)

    emit(obj, 0, None, False)
    return out
