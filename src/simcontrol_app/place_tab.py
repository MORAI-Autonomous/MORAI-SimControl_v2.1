from __future__ import annotations

"""Object placement tab of the send area.

Pick a model from GetObjectCatalog, find a place with FindPlacement (where the simulator camera
looks, or ahead of a vehicle) and create it with CreateEntity. Several objects are lined up one
behind the other along the lane. Objects made while playing exist for this run only (runtime
objects); in the editing mode they become part of the scenario when the suite is saved.

The list below is the simulator's own (ListEntities), read again after every change and whenever the
run or the mode changes, so it shows what is really there.
"""

import threading
from typing import Any, Callable, Dict, List, Optional

import dearpygui.dearpygui as dpg

from simcontrol_app import log_store
from utils import ui_queue

C_TEXT = (231, 232, 238)
C_MUTED = (160, 162, 175)
C_FAINT = (120, 122, 135)
C_WARN = (240, 170, 60)
C_PASS = (80, 200, 120)

TYPES = [("ENTITY_TYPE_VEHICLE", "차량"), ("ENTITY_TYPE_PEDESTRIAN", "보행자"),
         ("ENTITY_TYPE_OBSTACLE", "장애물"), ("ENTITY_TYPE_ANIMAL", "동물")]
TYPE_LABELS = dict(TYPES + [("ENTITY_TYPE_SENSOR", "센서"), ("ENTITY_TYPE_AERIAL_VEHICLE", "드론"),
                             ("ENTITY_TYPE_ROBOT", "로봇")])
CONTROL_SOURCES = ["INTERNAL_AI", "EXTERNAL_AD", "MANUAL", "NONE"]
PLACE_MODES = [("view", "카메라가 보는 곳"), ("ahead", "차량 앞")]
LEFT_W = 360


class PlaceTab:
    def __init__(self, call: Callable[..., Dict[str, Any]], is_connected: Callable[[], bool]) -> None:
        self._call = call
        self._is_connected = is_connected
        self.catalog: List[Dict[str, Any]] = []
        self.vehicles: List[str] = []
        self.entities: List[Dict[str, Any]] = []  # ListEntities, sensors left out
        self._last_status: Optional[tuple] = None
        self.place_mode = "view"
        self._busy = False

    # ---- build ----------------------------------------------------------------

    def build(self, parent: int | str) -> None:
        with dpg.group(horizontal=True, tag="pt_body", parent=parent, show=False):
            with dpg.child_window(tag="pt_left", width=LEFT_W, border=True):
                with dpg.group(horizontal=True):
                    dpg.add_text("무엇을", color=C_TEXT)
                    dpg.add_button(label="새로 고침", callback=self.refresh)
                dpg.add_text("", tag="pt_cat_note", color=C_FAINT, wrap=LEFT_W - 20)
                dpg.add_text("종류", color=C_MUTED)
                dpg.add_radio_button([label for _, label in TYPES], tag="pt_type", default_value="차량",
                                     horizontal=True, callback=lambda: self._fill_models())
                dpg.add_text("모델", color=C_MUTED)
                self._stepped_combo("pt_model", -1)
                with dpg.group(tag="pt_vehicle_opts"):
                    dpg.add_text("Control Source (누가 운전하나)", color=C_MUTED)
                    dpg.add_radio_button(CONTROL_SOURCES, tag="pt_cs", default_value="INTERNAL_AI")
                    dpg.add_text("EXTERNAL_AD 로 만들면 보내기 > 차량 제어로 움직일 수 있습니다 "
                                 "(제어 수신 네트워크는 따로 필요).", color=C_FAINT, wrap=LEFT_W - 20)
                with dpg.group(horizontal=True):
                    dpg.add_text("개수", color=C_MUTED)
                    dpg.add_input_int(tag="pt_count", default_value=1, width=120, min_value=1, max_value=20,
                                      min_clamped=True, max_clamped=True)
                    dpg.add_text("간격", color=C_MUTED)
                    dpg.add_input_float(tag="pt_gap", default_value=10.0, width=120, step=1.0, format="%.0f m",
                                        min_value=2.0, min_clamped=True)
                with dpg.group(horizontal=True):
                    dpg.add_text("ID 앞부분", color=C_MUTED)
                    dpg.add_input_text(tag="pt_prefix", default_value="simctl_obj", width=-1)
            with dpg.child_window(tag="pt_right", border=False):
                with dpg.child_window(tag="pt_where_card", height=220, border=True):
                    dpg.add_text("어디에", color=C_TEXT)
                    with dpg.group(horizontal=True):
                        for key, label in PLACE_MODES:
                            dpg.add_button(tag=f"pt_mode_{key}", label=label,
                                           callback=lambda s, a, u: self._set_place_mode(u), user_data=key)
                    with dpg.group(tag="pt_view_opts"):
                        dpg.add_text("시뮬레이터 화면 가운데의 차로에 놓습니다. 카메라를 먼저 원하는 곳으로 옮기세요.",
                                     color=C_FAINT, wrap=700)
                    with dpg.group(tag="pt_ahead_opts", show=False):
                        with dpg.group(horizontal=True):
                            dpg.add_text("기준 차량", color=C_MUTED)
                            self._stepped_combo("pt_ref", 200)
                            dpg.add_text("앞으로", color=C_MUTED)
                            dpg.add_input_float(tag="pt_ahead", default_value=20.0, width=140, step=5.0,
                                                format="%.0f m")
                            dpg.add_text("차로", color=C_MUTED)
                            dpg.add_combo(["왼쪽 2", "왼쪽 1", "같은 차로", "오른쪽 1", "오른쪽 2"],
                                          tag="pt_lane", default_value="같은 차로", width=140)
                        dpg.add_text("음수면 뒤쪽입니다.", color=C_FAINT)
                    with dpg.group(horizontal=True):
                        dpg.add_button(tag="pt_btn_place", label="배치", width=200, callback=self._on_place)
                        dpg.bind_item_theme("pt_btn_place", "th_primary")
                        dpg.add_text("", tag="pt_status", color=C_MUTED)
                with dpg.child_window(tag="pt_list_card", height=-1, border=True):
                    with dpg.group(horizontal=True):
                        dpg.add_text("지금 시나리오의 객체", color=C_TEXT)
                        dpg.add_text("", tag="pt_list_count", color=C_FAINT)
                        dpg.add_button(label="새로 고침", callback=self.reload_entities)
                        dpg.add_button(label="런타임 객체 모두 지우기", callback=self._delete_runtime)
                    dpg.add_text("런타임: 재생 중에 추가된 객체로, 정지하거나 모드를 바꾸면 사라집니다. "
                                 "시나리오: 편집 모드에서 놓은 객체로, Suite 를 저장하면 남습니다.",
                                 color=C_FAINT, wrap=700)
                    dpg.add_group(tag="pt_list")
        self._set_place_mode("view")

    @staticmethod
    def _stepped_combo(tag: str, width: int) -> None:
        """[<] combo [>]: the buttons step through the items, wrapping at the ends."""
        def step(_s: Any, _a: Any, delta: int) -> None:
            items = dpg.get_item_configuration(tag).get("items") or []
            if not items:
                return
            cur = dpg.get_value(tag)
            i = items.index(cur) if cur in items else -delta
            dpg.set_value(tag, items[(i + delta) % len(items)])
        with dpg.group(horizontal=True):
            dpg.add_button(label="<", width=28, callback=step, user_data=-1)
            dpg.add_combo([], tag=tag, width=(width - 72) if width > 0 else -36)
            dpg.add_button(label=">", width=28, callback=step, user_data=1)

    def show(self, visible: bool) -> None:
        dpg.configure_item("pt_body", show=visible)
        if visible and self._is_connected():
            if not self.catalog:
                self.refresh()
            else:
                self.reload_entities()

    def set_size(self, width: int, height: int) -> None:
        dpg.configure_item("pt_left", height=height - 50)
        dpg.configure_item("pt_right", width=width - LEFT_W - 16, height=height - 50)

    # ---- catalog --------------------------------------------------------------

    def refresh(self) -> None:
        if not self._is_connected():
            dpg.set_value("pt_cat_note", "시뮬레이터에 연결되어 있지 않습니다")
            return
        dpg.set_value("pt_cat_note", "불러오는 중…")

        def worker() -> None:
            try:
                cat = self._call("GetObjectCatalog").get("objects", [])
            except Exception as exc:
                ui_queue.post(lambda e=exc: dpg.set_value("pt_cat_note", f"실패: {e}"))
                return
            ui_queue.post(lambda: self._apply_catalog(cat))
        threading.Thread(target=worker, daemon=True).start()
        self.reload_entities()

    def _apply_catalog(self, catalog: List[Dict[str, Any]]) -> None:
        self.catalog = catalog
        dpg.set_value("pt_cat_note", f"모델 {len(catalog)}개")
        self._fill_models()

    def reload_entities(self, *_: Any) -> None:
        if not self._is_connected():
            return

        def worker() -> None:
            try:
                ents = self._call("ListEntities").get("entities", [])
            except Exception as exc:
                ui_queue.post(lambda e=exc: dpg.set_value("pt_list_count", f"목록을 받지 못했습니다: {e}"))
                return
            ui_queue.post(lambda: self._apply_entities(ents))
        threading.Thread(target=worker, daemon=True).start()

    def _apply_entities(self, ents: List[Dict[str, Any]]) -> None:
        # Sensors ride on their vehicle: left out of the list and of the reference vehicles
        self.entities = [e for e in ents if e.get("entity_id") and e.get("type") != "ENTITY_TYPE_SENSOR"]
        self.vehicles = [e["entity_id"] for e in self.entities if e.get("type") == "ENTITY_TYPE_VEHICLE"]
        dpg.configure_item("pt_ref", items=self.vehicles)
        if self.vehicles and dpg.get_value("pt_ref") not in self.vehicles:
            dpg.set_value("pt_ref", self.vehicles[0])
        self._draw_list()

    def _type_key(self) -> str:
        label = dpg.get_value("pt_type")
        return next((k for k, l in TYPES if l == label), TYPES[0][0])

    def _fill_models(self) -> None:
        tkey = self._type_key()
        items = [f"{o.get('display_name') or o.get('name')} ({o.get('name')})"
                 for o in self.catalog if o.get("type") == tkey]
        dpg.configure_item("pt_model", items=items)
        dpg.set_value("pt_model", items[0] if items else "")
        dpg.configure_item("pt_vehicle_opts", show=tkey == "ENTITY_TYPE_VEHICLE")

    def _model_name(self) -> str:
        text = dpg.get_value("pt_model") or ""
        return text[text.rfind("(") + 1:-1] if text.endswith(")") else text

    # ---- placement -------------------------------------------------------------

    def _set_place_mode(self, mode: str) -> None:
        self.place_mode = mode
        for key, _ in PLACE_MODES:
            dpg.bind_item_theme(f"pt_mode_{key}", "th_selected" if key == mode else 0)
        dpg.configure_item("pt_view_opts", show=mode == "view")
        dpg.configure_item("pt_ahead_opts", show=mode == "ahead")

    def _first_query(self) -> Dict[str, Any]:
        if self.place_mode == "view":
            return {"in_view": {"target": "PLACEMENT_TARGET_LANE"}}
        lane = ["왼쪽 2", "왼쪽 1", "같은 차로", "오른쪽 1", "오른쪽 2"].index(dpg.get_value("pt_lane")) - 2
        return {"relative": {"entity_id": dpg.get_value("pt_ref"), "ahead_m": float(dpg.get_value("pt_ahead")),
                             "lane_offset": lane}}

    def _on_place(self) -> None:
        if self._busy:
            return
        model = self._model_name()
        if not model:
            dpg.set_value("pt_status", "모델을 고르세요")
            return
        if self.place_mode == "ahead" and not dpg.get_value("pt_ref"):
            dpg.set_value("pt_status", "기준 차량을 고르세요")
            return
        tkey = self._type_key()
        count = int(dpg.get_value("pt_count"))
        gap = float(dpg.get_value("pt_gap"))
        prefix = (dpg.get_value("pt_prefix") or "simctl_obj").strip()
        cs = dpg.get_value("pt_cs")
        first = self._first_query()
        taken = {e["entity_id"] for e in self.entities}
        self._busy = True
        dpg.set_value("pt_status", "배치 중…")
        dpg.configure_item("pt_status", color=C_MUTED)

        def worker() -> None:
            made: List[str] = []
            error = ""
            try:
                prev = ""
                for i in range(count):
                    query = first if i == 0 else {"relative": {"entity_id": prev, "ahead_m": -gap, "lane_offset": 0}}
                    pose = self._call("FindPlacement", **query).get("pose", {})
                    n = 1
                    while f"{prefix}_{n}" in taken:
                        n += 1
                    eid = f"{prefix}_{n}"
                    taken.add(eid)
                    req: Dict[str, Any] = {"entity_id": eid, "entity_type": tkey, "model_name": model,
                                           "initial_transform": pose}
                    if tkey == "ENTITY_TYPE_VEHICLE":
                        req["vehicle_config"] = {"control_source": f"VEHICLE_CONTROL_SOURCE_{cs}"}
                    self._call("CreateEntity", **req)
                    made.append(eid)
                    prev = eid
            except Exception as exc:
                error = str(exc)
            ui_queue.post(lambda: self._placed_done(made, error, count))
        threading.Thread(target=worker, daemon=True).start()

    def _placed_done(self, made: List[str], error: str, wanted: int) -> None:
        self._busy = False
        for eid in made:
            log_store.info("보내기", f"배치 {eid}")
        if error:
            hint = ""
            if "WRONG_MODE" in error and "while playing" in error:
                hint = " · 이 시뮬레이터 버전은 재생 중 보행자 · 장애물 배치를 지원하지 않습니다 (편집 모드에서 배치)"
            elif "PLACEMENT_NOT_FOUND" in error:
                hint = " · 놓을 차로를 찾지 못했습니다. 카메라를 도로 쪽으로 옮기거나 거리를 바꿔 보세요"
            log_store.error("보내기", f"배치 실패: {error}")
            dpg.set_value("pt_status", f"{len(made)}/{wanted}개 배치 · 실패: {error}{hint}")
            dpg.configure_item("pt_status", color=C_WARN)
        else:
            dpg.set_value("pt_status", f"{len(made)}개 배치")
            dpg.configure_item("pt_status", color=C_PASS)
        self.reload_entities()

    def on_status(self, status: Dict[str, Any]) -> None:
        """Read the list again when the run, the mode or the scenario changes (runtime objects come and go)."""
        key = (status.get("mode", ""), status.get("state", ""), status.get("scenario_name", ""))
        prev, self._last_status = self._last_status, key
        if prev is None or prev == key:
            return
        self.reload_entities()
        # The scene is rebuilt after a stop or a mode change; read once more when it has settled
        threading.Timer(1.5, lambda: ui_queue.post(self.reload_entities)).start()

    # ---- list -------------------------------------------------------------------

    def _draw_list(self) -> None:
        dpg.delete_item("pt_list", children_only=True)
        runtime = sum(1 for e in self.entities if not e.get("persistent"))
        dpg.set_value("pt_list_count", f"{len(self.entities)}개 · 런타임 {runtime}개")
        if not self.entities:
            dpg.add_text("객체가 없습니다", parent="pt_list", color=C_FAINT)
            return
        with dpg.table(parent="pt_list", header_row=True, row_background=True,
                       policy=dpg.mvTable_SizingStretchProp):
            dpg.add_table_column(label="이름", init_width_or_weight=1.0)
            dpg.add_table_column(label="종류", init_width_or_weight=0.5)
            dpg.add_table_column(label="모델", init_width_or_weight=1.2)
            dpg.add_table_column(label="구분", init_width_or_weight=0.5)
            dpg.add_table_column(label="", init_width_or_weight=0.4)
            for e in self.entities:
                persistent = bool(e.get("persistent"))
                with dpg.table_row():
                    dpg.add_text(e["entity_id"])
                    dpg.add_text(TYPE_LABELS.get(e.get("type", ""), "-"), color=C_MUTED)
                    dpg.add_text(e.get("model_name", ""), color=C_MUTED)
                    dpg.add_text("시나리오" if persistent else "런타임", color=C_FAINT if persistent else C_WARN)
                    dpg.add_button(label="지우기", callback=lambda s, a, u: self._delete([u]),
                                   user_data=e["entity_id"])

    def _delete_runtime(self) -> None:
        self._delete([e["entity_id"] for e in self.entities if not e.get("persistent")])

    def _delete(self, ids: List[str]) -> None:
        if not ids:
            return

        def worker() -> None:
            gone, error = [], ""
            for eid in ids:
                try:
                    self._call("DeleteEntity", entity_id=eid)
                    gone.append(eid)
                except Exception as exc:
                    if "NOT_FOUND" in str(exc):
                        gone.append(eid)  # already gone (scenario stopped, or removed elsewhere)
                    else:
                        error = str(exc)
            ui_queue.post(lambda: self._deleted(gone, error))
        threading.Thread(target=worker, daemon=True).start()

    def _deleted(self, gone: List[str], error: str) -> None:
        for eid in gone:
            log_store.info("보내기", f"지움 {eid}")
        if error:
            log_store.error("보내기", f"지우기 실패: {error}")
        self.reload_entities()
