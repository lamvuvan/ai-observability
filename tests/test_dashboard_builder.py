"""Smoke + invariants test cho Kibana dashboard builder.

Không gọi Kibana thật — chỉ verify NDJSON output structure đúng.
"""

from __future__ import annotations

import json

import pytest

from kibana.dashboards.build import (
    DV_AIRFLOW,
    DV_HDFS,
    DV_RCA,
    DV_SPARK,
    build_all,
    to_ndjson,
)
from kibana.dashboards.lens_helpers import stable_id


def test_stable_id_deterministic():
    a = stable_id("dv", "logs-airflow-*")
    b = stable_id("dv", "logs-airflow-*")
    c = stable_id("dv", "logs-spark-*")
    assert a == b
    assert a != c
    assert a.startswith("dv-")


def test_data_view_ids_match_constants():
    """build.py dùng constants DV_* — phải khớp với title đã đăng ký."""
    assert DV_AIRFLOW == stable_id("dv", "logs-airflow-*")
    assert DV_SPARK == stable_id("dv", "logs-spark-*")
    assert DV_HDFS == stable_id("dv", "logs-hdfs-*")
    assert DV_RCA == stable_id("dv", "rca-reports*")


def test_build_all_produces_expected_objects():
    objs = build_all()
    by_type: dict[str, list] = {}
    for o in objs:
        by_type.setdefault(o["type"], []).append(o)

    assert len(by_type["index-pattern"]) == 4
    assert len(by_type["dashboard"]) == 1
    # 10 lens viz + 1 saved search trong section đã chốt
    assert len(by_type["lens"]) == 10
    assert len(by_type["search"]) == 1


def test_dashboard_panels_match_references():
    objs = build_all()
    dash = next(o for o in objs if o["type"] == "dashboard")
    panels = json.loads(dash["attributes"]["panelsJSON"])
    refs = {r["name"]: r for r in dash["references"]}

    # Mọi panel có panelRefName phải có ref tương ứng
    for p in panels:
        ref_name = p.get("panelRefName")
        if ref_name:
            assert ref_name in refs, f"Missing ref for panel {ref_name}"
            assert refs[ref_name]["type"] == p["type"]


def test_dashboard_grid_no_overlap_within_row():
    """Trong cùng row (cùng y), các panel không overlap x."""
    objs = build_all()
    dash = next(o for o in objs if o["type"] == "dashboard")
    panels = json.loads(dash["attributes"]["panelsJSON"])

    by_row: dict[int, list] = {}
    for p in panels:
        g = p["gridData"]
        by_row.setdefault(g["y"], []).append(g)

    for y, row in by_row.items():
        row_sorted = sorted(row, key=lambda g: g["x"])
        for i in range(len(row_sorted) - 1):
            cur, nxt = row_sorted[i], row_sorted[i + 1]
            assert cur["x"] + cur["w"] <= nxt["x"], \
                f"Overlap in row y={y}: {cur} → {nxt}"


def test_dashboard_grid_within_24_columns():
    objs = build_all()
    dash = next(o for o in objs if o["type"] == "dashboard")
    panels = json.loads(dash["attributes"]["panelsJSON"])
    for p in panels:
        g = p["gridData"]
        assert g["x"] + g["w"] <= 24, f"Panel {g} exceeds 24 cols"


def test_dashboard_refresh_and_time_range():
    objs = build_all()
    dash = next(o for o in objs if o["type"] == "dashboard")
    attrs = dash["attributes"]
    assert attrs["timeRestore"] is True
    assert attrs["timeFrom"] == "now-24h"
    assert attrs["timeTo"] == "now"
    assert attrs["refreshInterval"]["value"] == 30_000
    assert attrs["refreshInterval"]["pause"] is False


def test_lens_objects_reference_existing_data_view():
    objs = build_all()
    dv_ids = {o["id"] for o in objs if o["type"] == "index-pattern"}
    for o in objs:
        if o["type"] in ("lens", "search"):
            for ref in o["references"]:
                if ref["type"] == "index-pattern":
                    assert ref["id"] in dv_ids, \
                        f"Object {o['attributes']['title']} refs missing data view {ref['id']}"


def test_to_ndjson_format():
    objs = build_all()
    out = to_ndjson(objs)
    lines = out.strip().split("\n")
    # Mỗi dòng là JSON valid
    parsed = [json.loads(line) for line in lines]
    # Dòng cuối là summary
    assert "exportedCount" in parsed[-1]
    assert parsed[-1]["exportedCount"] == len(objs)
    # Không có trailing comma / pretty print (NDJSON = 1 dòng/object)
    assert "\n" not in lines[0]


@pytest.mark.parametrize("title", [
    "Task failures (24h)",
    "DAGs with failures (24h)",
    "RCA reports (24h)",
    "Mean RCA latency (ms)",
    "Top failing DAGs (24h)",
    "Errors per DAG over time",
    "Recent task failures",
    "Airflow error rate",
    "Spark error rate",
    "HDFS error rate",
    "Top error hosts (24h)",
    "Pipeline Health Overview",
])
def test_each_required_object_present(title):
    objs = build_all()
    titles = [o["attributes"].get("title") for o in objs if "attributes" in o]
    assert title in titles
