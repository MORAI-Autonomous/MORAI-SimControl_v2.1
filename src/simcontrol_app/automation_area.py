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
TREE_MAX_ITEMS = 4000         # rows drawn in the tree view; the rest is summarised
TREE_STR_MAX = 300            # long strings are cut in the tree (copy gives the whole response)
TREE_LIST_MAX = 200           # items shown per list

# JSON colours of the VS Code Dark+ theme
J_KEY = (156, 220, 254)
J_STR = (206, 145, 120)
J_NUM = (181, 206, 168)
J_LIT = (86, 156, 214)    # true / false / null
J_PUNCT = (150, 150, 160)
J_HIT = (255, 215, 0)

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

    # ---- build ----------------------------------------------------------------

    def build(self, parent: int | str) -> None:
        with dpg.group(parent=parent, horizontal=True):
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
            with dpg.child_window(tag="au_right", border=True):
                with dpg.group(horizontal=True):
                    dpg.add_text("응답", color=C_MUTED)
                    dpg.add_text("", tag="au_result")
                    dpg.add_button(label="복사", callback=lambda: dpg.set_clipboard_text(dpg.get_value("au_response")))
                with dpg.group(horizontal=True):
                    dpg.add_input_text(tag="au_resp_search", hint="응답에서 찾기 (키·값)", width=-170,
                                       callback=lambda: self._render_response())
                    dpg.add_radio_button(["트리", "텍스트"], tag="au_resp_mode", default_value="트리",
                                         horizontal=True, callback=lambda: self._render_response())
                dpg.add_text("", tag="au_resp_note", color=C_FAINT)
                with dpg.child_window(tag="au_resp_tree", border=False, height=-1, horizontal_scrollbar=True):
                    pass
                dpg.add_input_text(tag="au_response", multiline=True, readonly=True, width=-1, height=-1, show=False)

    def set_size(self, width: int, height: int) -> None:
        side = max(300, (width - LIST_W - 24) // 2)
        for tag in ("au_left", "au_mid", "au_right"):
            dpg.configure_item(tag, height=height)
        dpg.configure_item("au_mid", width=side)
        dpg.configure_item("au_right", width=side)

    def tick(self, shown: bool) -> None:
        if not shown:
            return
        client = self._get_client()
        key = (id(client), len(getattr(client, "opcodes", {}) or {})) if client is not None else None
        if key != self._ops_key:
            self._ops_key = key
            self._fill_list()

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
        """Tree view with Dark+ colours; text view is the indented JSON. The search keeps only the branches
        whose key or value holds the word and opens them."""
        tree_mode = dpg.get_value("au_resp_mode") == "트리" and getattr(self, "_resp_obj", None) is not None
        dpg.configure_item("au_resp_tree", show=tree_mode)
        dpg.configure_item("au_response", show=not tree_mode)
        dpg.delete_item("au_resp_tree", children_only=True)
        dpg.set_value("au_resp_note", "")
        if not tree_mode:
            return
        word = dpg.get_value("au_resp_search").strip().lower()
        self._budget = TREE_MAX_ITEMS
        self._hits = 0
        self._node("au_resp_tree", None, self._resp_obj, word, depth=0)
        notes = []
        if word:
            notes.append(f"'{dpg.get_value('au_resp_search').strip()}' {self._hits}곳")
        if self._budget <= 0:
            notes.append(f"앞 {TREE_MAX_ITEMS}줄만 표시 · 전체는 텍스트 보기나 복사로")
        dpg.set_value("au_resp_note", " · ".join(notes))

    @staticmethod
    def _matches(key: Optional[str], value: Any, word: str) -> bool:
        if not word:
            return True
        if key is not None and word in str(key).lower():
            return True
        if isinstance(value, dict):
            return any(AutomationArea._matches(k, v, word) for k, v in value.items())
        if isinstance(value, list):
            return any(AutomationArea._matches(None, v, word) for v in value)
        return word in json.dumps(value, ensure_ascii=False).lower()

    @staticmethod
    def _embedded_json(value: Any) -> Any:
        """A string that holds a JSON object or list (settings_json and the like), parsed; else None."""
        if isinstance(value, str) and value[:1] in "{[" and len(value) > 1:
            try:
                inner = json.loads(value)
            except ValueError:
                return None
            return inner if isinstance(inner, (dict, list)) else None
        return None

    def _node(self, parent: Any, key: Optional[str], value: Any, word: str, depth: int) -> None:
        if self._budget <= 0 or not self._matches(key, value, word):
            return
        self._budget -= 1
        inner = self._embedded_json(value)
        label_key = "" if key is None else (f"[{key}]" if isinstance(key, int) else str(key))
        if isinstance(value, (dict, list)) or inner is not None:
            body = inner if inner is not None else value
            count = len(body)
            kind = ("{…}" if isinstance(body, dict) else f"[{count}]") + ("  JSON 문자열" if inner is not None else "")
            label = f"{label_key}  {kind}" if label_key else kind
            opened = depth < 2 or bool(word)
            with dpg.tree_node(label=label, parent=parent, default_open=opened) as node:
                dpg.bind_item_theme(node, self._key_theme())
                items = body.items() if isinstance(body, dict) else enumerate(body)
                for i, (k, v) in enumerate(items):
                    if isinstance(body, list) and i >= TREE_LIST_MAX:
                        dpg.add_text(f"… {count - TREE_LIST_MAX}개 더", parent=node, color=J_PUNCT)
                        break
                    self._node(node, k, v, word, depth + 1)
            return
        with dpg.group(horizontal=True, parent=parent, horizontal_spacing=4):
            if label_key:
                hit_key = bool(word) and word in label_key.lower()
                dpg.add_text(label_key, color=J_HIT if hit_key else J_KEY)
                dpg.add_text(":", color=J_PUNCT)
            text, colour = self._leaf(value)
            hit = bool(word) and word in text.lower()
            self._hits += 1 if word and (hit or word in label_key.lower()) else 0
            item = dpg.add_text(text, color=J_HIT if hit else colour)
            if isinstance(value, str) and len(value) > TREE_STR_MAX:
                with dpg.tooltip(item):
                    dpg.add_text(f"{len(value):,}자 · 전체는 복사로", color=C_MUTED)

    @staticmethod
    def _leaf(value: Any) -> tuple:
        if isinstance(value, bool) or value is None:
            return json.dumps(value), J_LIT
        if isinstance(value, (int, float)):
            return json.dumps(value), J_NUM
        text = json.dumps(value, ensure_ascii=False)
        if len(text) > TREE_STR_MAX:
            text = text[:TREE_STR_MAX] + "…\""
        return text, J_STR

    def _key_theme(self) -> Any:
        if not dpg.does_item_exist("th_json_node"):
            with dpg.theme(tag="th_json_node"):
                with dpg.theme_component(dpg.mvTreeNode):
                    dpg.add_theme_color(dpg.mvThemeCol_Text, J_KEY)
        return "th_json_node"
