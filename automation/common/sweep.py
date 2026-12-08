"""Sweep targets: every map, object model and network template the simulator offers, as test parameters.

The sweep suites (suites/sweep/) take one parameter per item, so each map, model or template is its own
test with its own result. The items come from the simulator's catalogs when the tests are collected,
over a short connection of their own, and only when a sweep marker is selected (a quick run never
asks). --only and --limit narrow the items.
"""

from __future__ import annotations

import fnmatch
from typing import Any, Dict, List, Optional

from morai_client import ApiClient

# Marker -> fixture name the sweep tests take one item of.
SWEEP_FIXTURES = {
    "map_item": "maps",
    "vehicle_item": "vehicles",
    "pedestrian_item": "pedestrians",
    "obstacle_item": "obstacles",
    "sensor_item": "sensors",
    "template_item": "networks",
}
# Group markers that also select the markers above.
GROUP_OF = {"vehicles": "objects", "pedestrians": "objects", "obstacles": "objects", "sensors": "objects"}

_cache: Dict[str, List[Dict[str, Any]]] = {}


def selected(config, marker: str) -> bool:
    """Whether -m can select tests marked `marker` (or its group, or sweep). No -m selects all."""
    expr = config.option.markexpr or ""
    if not expr:
        return True
    names = {marker, GROUP_OF.get(marker, ""), "sweep"}
    words = expr.replace("(", " ").replace(")", " ").split()
    for i, word in enumerate(words):
        if word in names and (i == 0 or words[i - 1] != "not"):
            return True
    return False


def _fetch(config, marker: str) -> List[Dict[str, Any]]:
    if marker in _cache:
        return _cache[marker]
    opts = config.option
    with ApiClient(opts.host, opts.port, timeout=30) as client:
        client.load_schema()
        if marker == "maps":
            items = [dict(m, _id=m.get("display_name") or m.get("name")) for m in
                     client.call("GetMapCatalog").get("maps", [])]
        elif marker == "networks":
            templates = client.call("GetNetworkTemplates").get("templates", [])
            if not templates and client.call("GetScenarioStatus").get("suite"):
                # The simulator lists templates only in the editing mode (an empty list while playing);
                # the network tests run in editing anyway.
                client.call("SetScenarioMode", mode="SCENARIO_MODE_EDIT")
                templates = client.call("GetNetworkTemplates").get("templates", [])
            items = [dict(t, _id=t.get("name")) for t in templates]
        else:
            entity_type = {"vehicles": "ENTITY_TYPE_VEHICLE", "pedestrians": "ENTITY_TYPE_PEDESTRIAN",
                           "obstacles": "ENTITY_TYPE_OBSTACLE", "sensors": "ENTITY_TYPE_SENSOR"}[marker]
            items = [dict(o, _id=o.get("name")) for o in
                     client.call("GetObjectCatalog", types=[entity_type]).get("objects", [])]
    _cache[marker] = items
    return items


def items_for(config, marker: str) -> List[Dict[str, Any]]:
    """The items of one sweep, narrowed by --only (name patterns, comma separated) and --limit."""
    try:
        items = _fetch(config, marker)
    except OSError as e:
        raise RuntimeError(f"cannot read the {marker} list from the simulator: {e}") from e
    patterns = [p.strip() for p in (config.option.only or "").split(",") if p.strip()]
    if patterns:
        items = [i for i in items if any(fnmatch.fnmatch(i["_id"], p) or fnmatch.fnmatch(i.get("name", ""), p)
                                         for p in patterns)]
    limit: Optional[int] = config.option.limit
    return items[:limit] if limit else items
