"""Validation harness — đo độ chính xác RCA agent.

Hai mode:

  1. **Replay** — chạy agent trên 1 dataset offline (`tests/fixtures/rca_eval_dataset.jsonl`)
     và so sánh output với gold label. Mỗi line dataset là JSON:
         {
           "input": <RCATask dict>,
           "expected": {
             "root_cause_category": "data_quality",
             "is_transient": false,
             "severity_min": "MEDIUM"   // optional, accept any ≥ MEDIUM
           },
           "logs_to_inject": [...]      // log lines fake để toolbox trả về (dependency injection)
         }

     Output: confusion matrix theo `root_cause_category`, accuracy chính xác category,
     accuracy `is_transient`, mean confidence của câu đúng vs câu sai.

  2. **Label** — query rca-reports gần đây chưa có `validation.human_label`,
     in ra console cho human label, ghi lại field validation.* qua ES update.
     Đây là feedback loop để mở rộng dataset replay.

Chạy:
    rca-validate replay --dataset tests/fixtures/rca_eval_dataset.jsonl
    rca-validate label --since 7d --limit 20
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from elasticsearch import Elasticsearch

from rca.config import settings
from rca.schema import RCAReport, RCATask, RootCauseCategory, Severity

logger = logging.getLogger("rca.validation")


_SEVERITY_RANK = {"LOW": 0, "MEDIUM": 1, "HIGH": 2, "CRITICAL": 3}


# =============================================================================
# Replay mode
# =============================================================================

def _load_dataset(path: Path) -> list[dict[str, Any]]:
    items = []
    with path.open() as f:
        for i, line in enumerate(f, 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            try:
                items.append(json.loads(line))
            except json.JSONDecodeError as e:
                raise ValueError(f"{path}:{i} bad JSON: {e}") from e
    return items


def _build_offline_agent(injected_logs: dict[str, list[dict[str, Any]]]):
    """Tạo RCAAgent với tools fake — không gọi ES thật."""
    from rca.agent import RCAAgent
    from rca.llm_client import RCALLMClient
    from rca.storage import RCAStorage
    from rca.tools import RCAToolbox

    class FakeES:
        def search(self, index: str, body: dict, **_kw):  # noqa: D401
            key = (index, body.get("query", {}).get("bool", {}).get("filter", []).__repr__()[:50])
            del key
            hits = injected_logs.get(index, [])
            return {
                "hits": {
                    "total": {"value": len(hits)},
                    "hits": [{"_source": h} for h in hits[: body.get("size", 50)]],
                },
                "aggregations": {"by_run": {"buckets": []}},
            }
        def index(self, **_kw):
            return {"_id": "validation-stub"}

    class FakeStorage(RCAStorage):
        def __init__(self):  # noqa: D401
            pass
        def write_report(self, report: RCAReport) -> str:
            return "validation-stub"
        def emit_result_event(self, report: RCAReport, es_document_id: str) -> str:
            return "validation-stub-evt"

    def _toolbox_factory(_es, task):
        return RCAToolbox(FakeES(), task)  # type: ignore[arg-type]

    return RCAAgent(
        es_client=FakeES(),  # type: ignore[arg-type]
        llm=RCALLMClient(),
        storage=FakeStorage(),
        toolbox_factory=_toolbox_factory,
    )


def _meets_severity(actual: Severity, min_required: str | None) -> bool:
    if not min_required:
        return True
    return _SEVERITY_RANK[actual.value] >= _SEVERITY_RANK[min_required.upper()]


def cmd_replay(args: argparse.Namespace) -> int:
    dataset = _load_dataset(Path(args.dataset))
    logger.info("Loaded %d eval items from %s", len(dataset), args.dataset)

    cm: dict[str, Counter[str]] = defaultdict(Counter)
    transient_correct = 0
    transient_total = 0
    severity_pass = 0
    confidences_correct: list[float] = []
    confidences_wrong: list[float] = []

    for i, item in enumerate(dataset, 1):
        input_dict = item["input"]
        expected = item["expected"]
        injected = item.get("logs_to_inject", {})

        task = RCATask.model_validate(input_dict)
        agent = _build_offline_agent(injected)
        report, _ = agent.handle(task)

        exp_cat = expected["root_cause_category"]
        cm[exp_cat][report.root_cause_category.value] += 1

        if "is_transient" in expected:
            transient_total += 1
            if report.is_transient == expected["is_transient"]:
                transient_correct += 1

        if _meets_severity(report.severity, expected.get("severity_min")):
            severity_pass += 1

        if report.root_cause_category.value == exp_cat:
            confidences_correct.append(report.confidence)
        else:
            confidences_wrong.append(report.confidence)

        print(
            f"[{i}/{len(dataset)}] expected={exp_cat:<22} got={report.root_cause_category.value:<22} "
            f"conf={report.confidence:.2f} severity={report.severity.value} transient={report.is_transient}"
        )

    # Summary
    total = len(dataset)
    correct_cat = sum(cm[exp][exp] for exp in cm if exp in cm[exp])
    print()
    print("=" * 70)
    print("RCA validation summary")
    print("=" * 70)
    print(f"Total           : {total}")
    print(f"Category accuracy: {correct_cat}/{total} = {correct_cat/total:.1%}")
    if transient_total:
        print(f"Transient accuracy: {transient_correct}/{transient_total} = {transient_correct/transient_total:.1%}")
    print(f"Severity ≥ expected: {severity_pass}/{total} = {severity_pass/total:.1%}")
    if confidences_correct:
        print(f"Mean confidence (correct): {sum(confidences_correct)/len(confidences_correct):.2f}")
    if confidences_wrong:
        print(f"Mean confidence (wrong)  : {sum(confidences_wrong)/len(confidences_wrong):.2f}")

    print("\nConfusion matrix (expected → predicted):")
    cats = sorted({c.value for c in RootCauseCategory})
    header = " " * 22 + "".join(f"{c[:10]:>11}" for c in cats)
    print(header)
    for exp in cats:
        row = f"{exp:<22}"
        for pred in cats:
            row += f"{cm[exp].get(pred, 0):>11}"
        print(row)

    # Pass criteria gate
    pass_threshold = args.min_accuracy
    accuracy = correct_cat / total if total else 0.0
    if accuracy < pass_threshold:
        print(f"\n❌ FAIL: accuracy {accuracy:.1%} < threshold {pass_threshold:.1%}")
        return 1
    print(f"\n✅ PASS: accuracy {accuracy:.1%} ≥ threshold {pass_threshold:.1%}")
    return 0


# =============================================================================
# Label mode (human-in-the-loop)
# =============================================================================

def cmd_label(args: argparse.Namespace) -> int:
    es = Elasticsearch(
        hosts=settings.es_hosts,
        basic_auth=(settings.es_username, settings.es_password),
        verify_certs=settings.es_verify_certs,
    )
    since = datetime.now(tz=timezone.utc) - _parse_duration(args.since)

    body = {
        "size": args.limit,
        "sort": [{"@timestamp": "desc"}],
        "query": {
            "bool": {
                "filter": [
                    {"range": {"@timestamp": {"gte": since.isoformat()}}},
                ],
                "must_not": [{"exists": {"field": "validation.human_label"}}],
            }
        },
    }
    resp = es.search(index=settings.es_rca_reports_index, body=body)
    hits = resp["hits"]["hits"]
    if not hits:
        print(f"No unlabeled RCA reports since {since.isoformat()}")
        return 0

    print(f"Found {len(hits)} unlabeled report(s).\n")
    for hit in hits:
        src = hit["_source"]
        print("=" * 70)
        print(f"rca_id    : {src['rca_id']}")
        print(f"dag/task  : {src['dag_id']} / {src['task_id']}  run={src['run_id']}")
        print(f"category  : {src['root_cause_category']}  severity: {src['severity']}  "
              f"confidence: {src['confidence']:.2f}  transient: {src['is_transient']}")
        print(f"summary   : {src['summary']}")
        print()

        cats = sorted({c.value for c in RootCauseCategory})
        for i, c in enumerate(cats, 1):
            print(f"  {i:2d}. {c}")
        ans = input("Correct category (number, or 's' skip, 'q' quit): ").strip()
        if ans.lower() == "q":
            break
        if ans.lower() == "s":
            continue
        try:
            human_label = cats[int(ans) - 1]
        except (ValueError, IndexError):
            print("invalid, skipping")
            continue
        notes = input("Notes (optional): ").strip()

        update_body = {
            "doc": {
                "validation": {
                    "human_label": human_label,
                    "human_correct": (human_label == src["root_cause_category"]),
                    "human_notes": notes or None,
                    "labeled_at": datetime.now(tz=timezone.utc).isoformat(),
                    "labeled_by": args.labeler,
                }
            }
        }
        es.update(index=hit["_index"], id=hit["_id"], body=update_body)
        print(f"✓ labeled rca_id={src['rca_id']}\n")
    return 0


def _parse_duration(s: str) -> timedelta:
    if s.endswith("d"):
        return timedelta(days=int(s[:-1]))
    if s.endswith("h"):
        return timedelta(hours=int(s[:-1]))
    raise ValueError(f"bad duration: {s} (use Nd or Nh)")


# =============================================================================
# CLI entrypoint
# =============================================================================

def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(prog="rca-validate")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_replay = sub.add_parser("replay", help="Replay eval dataset and compute accuracy")
    p_replay.add_argument("--dataset", default=settings.eval_dataset_path)
    p_replay.add_argument("--min-accuracy", type=float, default=0.7,
                          help="Threshold to PASS (default 0.7)")
    p_replay.set_defaults(func=cmd_replay)

    p_label = sub.add_parser("label", help="Interactive human labeling on recent RCA reports")
    p_label.add_argument("--since", default="7d")
    p_label.add_argument("--limit", type=int, default=10)
    p_label.add_argument("--labeler", default="me")
    p_label.set_defaults(func=cmd_label)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
