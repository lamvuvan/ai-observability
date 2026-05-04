"""Dashboard layout helper.

Kibana dashboard saved object có 2 cấu trúc quan trọng:
  - `attributes.panelsJSON` — string JSON chứa list panel + grid layout
  - `references` — link mỗi panel tới saved object (lens/search)

Grid system: w=24 cột, h tính theo "row units". Mỗi panel có {x, y, w, h}.
"""

from __future__ import annotations

import json
from typing import Any

from kibana.dashboards.lens_helpers import KIBANA_VERSION, stable_id


def dashboard(
    title: str,
    description: str,
    panels: list[dict[str, Any]],
    refresh_interval_ms: int = 30_000,
    time_from: str = "now-24h",
    time_to: str = "now",
    tags: list[str] | None = None,
) -> dict[str, Any]:
    """Build dashboard saved object.

    `panels` mỗi item có dạng:
      {"object_id": str, "object_type": "lens"|"search"|"visualization",
       "title": str, "x":int, "y":int, "w":int, "h":int,
       "embeddableConfig": dict (optional)}
    """
    obj_id = stable_id("dashboard", title)
    refs: list[dict[str, str]] = []
    panel_objs: list[dict[str, Any]] = []
    for i, p in enumerate(panels):
        panel_idx = str(i)
        ref_name = f"panel_{panel_idx}"
        panel_obj: dict[str, Any] = {
            "version": KIBANA_VERSION,
            "type": p["object_type"],
            "gridData": {
                "x": p["x"], "y": p["y"], "w": p["w"], "h": p["h"],
                "i": panel_idx,
            },
            "panelIndex": panel_idx,
            "embeddableConfig": p.get("embeddableConfig", {"enhancements": {}}),
            "title": p.get("title", ""),
        }
        if p["object_type"] in ("lens", "search", "visualization"):
            panel_obj["panelRefName"] = ref_name
            refs.append({
                "id": p["object_id"],
                "name": ref_name,
                "type": p["object_type"],
            })
        panel_objs.append(panel_obj)

    return {
        "id": obj_id,
        "type": "dashboard",
        "attributes": {
            "title": title,
            "description": description,
            "panelsJSON": json.dumps(panel_objs),
            "optionsJSON": json.dumps({
                "useMargins": True,
                "syncColors": True,
                "syncCursor": True,
                "syncTooltips": False,
                "hidePanelTitles": False,
            }),
            "version": 1,
            "timeRestore": True,
            "timeFrom": time_from,
            "timeTo": time_to,
            "refreshInterval": {
                "pause": False,
                "value": refresh_interval_ms,
            },
            "tags": tags or ["ai-observability", "story-4"],
            "kibanaSavedObjectMeta": {
                "searchSourceJSON": json.dumps({
                    "query": {"language": "kuery", "query": ""},
                    "filter": [],
                }),
            },
        },
        "references": refs,
        "managed": False,
        "coreMigrationVersion": KIBANA_VERSION,
        "typeMigrationVersion": "8.9.0",
    }
