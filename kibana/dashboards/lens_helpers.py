"""Lens visualization builders cho Kibana 8.x.

Mỗi function trả về 1 saved-object dict (chưa serialize). Caller compose vào
list rồi NDJSON-encode trong build.py.

Tham chiếu format Lens 8.x: kết hợp `attributes.state.datasourceStates.formBased`
+ `attributes.state.visualization`. References tới data view dùng tên
`indexpattern-datasource-layer-<layer-id>` để Lens biết layer nào dùng dataview nào.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

KIBANA_VERSION = "8.13.0"


def stable_id(prefix: str, name: str) -> str:
    """Deterministic ID cho saved object — re-import = update."""
    h = hashlib.md5(name.encode("utf-8")).hexdigest()[:16]
    return f"{prefix}-{h}"


def _kuery(query: str) -> dict[str, Any]:
    return {"query": query, "language": "kuery"}


# =============================================================================
# Data view (a.k.a. index pattern saved object)
# =============================================================================

def data_view(title: str, time_field: str = "@timestamp") -> dict[str, Any]:
    obj_id = stable_id("dv", title)
    return {
        "id": obj_id,
        "type": "index-pattern",
        "attributes": {
            "title": title,
            "timeFieldName": time_field,
            "name": title,
        },
        "references": [],
        "managed": False,
        "coreMigrationVersion": KIBANA_VERSION,
        "typeMigrationVersion": "8.0.0",
    }


# =============================================================================
# Lens helpers — common envelope
# =============================================================================

def _lens_envelope(
    title: str,
    visualization_type: str,
    state: dict[str, Any],
    dataview_id: str,
    layer_ids: list[str],
    description: str = "",
) -> dict[str, Any]:
    obj_id = stable_id("lens", title)
    references = [
        {
            "id": dataview_id,
            "name": f"indexpattern-datasource-layer-{layer_id}",
            "type": "index-pattern",
        }
        for layer_id in layer_ids
    ]
    # Lens cũng cần ref cho query/filters context
    references.append({
        "id": dataview_id,
        "name": f"indexpattern-datasource-current-indexpattern",
        "type": "index-pattern",
    })

    return {
        "id": obj_id,
        "type": "lens",
        "attributes": {
            "title": title,
            "description": description,
            "visualizationType": visualization_type,
            "state": state,
        },
        "references": references,
        "managed": False,
        "coreMigrationVersion": KIBANA_VERSION,
        "typeMigrationVersion": "8.9.0",
    }


# =============================================================================
# Lens Metric — KPI tile (single number)
# =============================================================================

def lens_metric(
    title: str,
    dataview_id: str,
    operation: str = "count",  # count | avg | sum | unique_count
    field: str | None = None,
    kuery: str = "",
    value_format: str = "0,0",
    subtitle: str = "",
    color: str = "#5B9BD5",
) -> dict[str, Any]:
    layer_id = "layer1"
    col_id = "col1"

    column: dict[str, Any] = {
        "label": subtitle or title,
        "dataType": "number",
        "operationType": operation,
        "isBucketed": False,
        "scale": "ratio",
        "params": {"format": {"id": "number", "params": {"pattern": value_format}}},
    }
    if operation == "count":
        column["sourceField"] = "___records___"
    elif field:
        column["sourceField"] = field
        # Avg/sum cần field type number
        if operation in ("avg", "sum"):
            column.setdefault("params", {})

    state = {
        "datasourceStates": {
            "formBased": {
                "layers": {
                    layer_id: {
                        "columnOrder": [col_id],
                        "columns": {col_id: column},
                        "incompleteColumns": {},
                    }
                }
            }
        },
        "visualization": {
            "layerId": layer_id,
            "layerType": "data",
            "metricAccessor": col_id,
            "color": color,
            "subtitle": subtitle,
        },
        "filters": [],
        "query": _kuery(kuery),
        "internalReferences": [],
        "adHocDataViews": {},
    }
    return _lens_envelope(title, "lnsMetric", state, dataview_id, [layer_id])


# =============================================================================
# Lens XY — line / bar / area chart
# =============================================================================

def lens_xy_time_series(
    title: str,
    dataview_id: str,
    split_field: str | None = None,  # vd "service.type" để split lines
    operation: str = "count",
    field: str | None = None,
    kuery: str = "",
    interval: str = "auto",
    series_type: str = "line",  # line | bar_stacked | bar | area
    description: str = "",
) -> dict[str, Any]:
    layer_id = "layer1"
    time_col = "tcol"
    metric_col = "mcol"
    split_col = "scol"

    columns: dict[str, Any] = {
        time_col: {
            "label": "@timestamp",
            "dataType": "date",
            "operationType": "date_histogram",
            "isBucketed": True,
            "scale": "interval",
            "sourceField": "@timestamp",
            "params": {"interval": interval, "includeEmptyRows": True, "dropPartials": False},
        },
        metric_col: {
            "label": title,
            "dataType": "number",
            "operationType": operation,
            "isBucketed": False,
            "scale": "ratio",
            "sourceField": field if field else "___records___",
            "params": {"format": {"id": "number", "params": {"pattern": "0,0"}}},
        },
    }
    column_order = [time_col, metric_col]

    if split_field:
        columns[split_col] = {
            "label": f"Top values of {split_field}",
            "dataType": "string",
            "operationType": "terms",
            "isBucketed": True,
            "scale": "ordinal",
            "sourceField": split_field,
            "params": {
                "size": 10,
                "orderBy": {"type": "column", "columnId": metric_col},
                "orderDirection": "desc",
                "otherBucket": False,
                "missingBucket": False,
                "parentFormat": {"id": "terms"},
            },
        }
        column_order = [split_col, time_col, metric_col]

    state = {
        "datasourceStates": {
            "formBased": {
                "layers": {
                    layer_id: {
                        "columnOrder": column_order,
                        "columns": columns,
                        "incompleteColumns": {},
                    }
                }
            }
        },
        "visualization": {
            "legend": {"isVisible": True, "position": "right"},
            "valueLabels": "hide",
            "fittingFunction": "None",
            "axisTitlesVisibilitySettings": {"x": False, "yLeft": True, "yRight": True},
            "tickLabelsVisibilitySettings": {"x": True, "yLeft": True, "yRight": True},
            "labelsOrientation": {"x": 0, "yLeft": 0, "yRight": 0},
            "gridlinesVisibilitySettings": {"x": True, "yLeft": True, "yRight": True},
            "preferredSeriesType": series_type,
            "layers": [
                {
                    "layerId": layer_id,
                    "layerType": "data",
                    "seriesType": series_type,
                    "xAccessor": time_col,
                    "accessors": [metric_col],
                    "splitAccessor": split_col if split_field else None,
                }
            ],
        },
        "filters": [],
        "query": _kuery(kuery),
        "internalReferences": [],
        "adHocDataViews": {},
    }
    return _lens_envelope(title, "lnsXY", state, dataview_id, [layer_id], description=description)


# =============================================================================
# Lens Datatable — bảng kèm sort
# =============================================================================

def lens_datatable_top_terms(
    title: str,
    dataview_id: str,
    term_field: str,
    metric_operation: str = "count",
    metric_field: str | None = None,
    size: int = 10,
    kuery: str = "",
    description: str = "",
) -> dict[str, Any]:
    layer_id = "layer1"
    bucket_col = "bcol"
    metric_col = "mcol"

    columns = {
        bucket_col: {
            "label": term_field,
            "dataType": "string",
            "operationType": "terms",
            "isBucketed": True,
            "scale": "ordinal",
            "sourceField": term_field,
            "params": {
                "size": size,
                "orderBy": {"type": "column", "columnId": metric_col},
                "orderDirection": "desc",
                "otherBucket": False,
                "missingBucket": False,
                "parentFormat": {"id": "terms"},
            },
        },
        metric_col: {
            "label": "Count" if metric_operation == "count" else metric_operation,
            "dataType": "number",
            "operationType": metric_operation,
            "isBucketed": False,
            "scale": "ratio",
            "sourceField": metric_field if metric_field else "___records___",
            "params": {"format": {"id": "number", "params": {"pattern": "0,0"}}},
        },
    }

    state = {
        "datasourceStates": {
            "formBased": {
                "layers": {
                    layer_id: {
                        "columnOrder": [bucket_col, metric_col],
                        "columns": columns,
                        "incompleteColumns": {},
                    }
                }
            }
        },
        "visualization": {
            "layerId": layer_id,
            "layerType": "data",
            "columns": [
                {"columnId": bucket_col, "isTransposed": False},
                {"columnId": metric_col, "isTransposed": False, "alignment": "right"},
            ],
            "rowHeight": "single",
            "rowHeightLines": 1,
            "headerRowHeight": "single",
            "headerRowHeightLines": 1,
        },
        "filters": [],
        "query": _kuery(kuery),
        "internalReferences": [],
        "adHocDataViews": {},
    }
    return _lens_envelope(title, "lnsDatatable", state, dataview_id, [layer_id], description=description)


# =============================================================================
# Saved search (Discover) — embed-able panel
# =============================================================================

def saved_search(
    title: str,
    dataview_id: str,
    columns: list[str],
    kuery: str = "",
    sort_field: str = "@timestamp",
    sort_dir: str = "desc",
    row_height: int = 1,
) -> dict[str, Any]:
    obj_id = stable_id("search", title)
    return {
        "id": obj_id,
        "type": "search",
        "attributes": {
            "title": title,
            "description": "",
            "hits": 0,
            "columns": columns,
            "sort": [[sort_field, sort_dir]],
            "version": 1,
            "kibanaSavedObjectMeta": {
                "searchSourceJSON": json.dumps({
                    "query": _kuery(kuery),
                    "filter": [],
                    "indexRefName": "kibanaSavedObjectMeta.searchSourceJSON.index",
                }),
            },
            "rowHeight": row_height,
            "headerRowHeight": 1,
        },
        "references": [
            {
                "id": dataview_id,
                "name": "kibanaSavedObjectMeta.searchSourceJSON.index",
                "type": "index-pattern",
            }
        ],
        "managed": False,
        "coreMigrationVersion": KIBANA_VERSION,
        "typeMigrationVersion": "8.0.0",
    }


# =============================================================================
# Markdown panel (header / instructions)
# =============================================================================

def markdown_panel(content: str, panel_title: str = "") -> dict[str, Any]:
    """Trả về cấu trúc panel embed thẳng vào dashboard, không tạo saved object riêng."""
    return {
        "type": "visualization",
        "embeddableConfig": {
            "savedVis": {
                "type": "markdown",
                "title": panel_title,
                "params": {"openLinksInNewTab": True, "fontSize": 12, "markdown": content},
                "data": {"aggs": [], "searchSource": {"query": {"query": "", "language": "kuery"}, "filter": []}},
            },
        },
        "title": panel_title,
        "panelIndex": "",  # filled bởi dashboard builder
    }
