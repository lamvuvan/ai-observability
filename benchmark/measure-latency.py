#!/usr/bin/env python3
"""Đo end-to-end latency: từ lúc 1 dòng log được append vào file → đến khi doc visible ở ES.

Cách dùng:
    ES_URL=https://es-node-1:9200 ES_USER=admin ES_PASS=xxx \
        python3 measure-latency.py \
            --log-file /opt/airflow/logs/probe/probe.log \
            --index logs-airflow-worker \
            --duration 3600 \
            --interval 30

Mỗi `interval` giây script sẽ:
  1. Append 1 dòng log unique (có probe_id).
  2. Poll ES query theo `probe.id` tối đa 120s hoặc tới khi thấy doc.
  3. Ghi `(t_written, t_visible, latency_ms)` vào CSV.

Khi kết thúc, in p50/p95/p99 và số sample miss.
"""

import argparse
import csv
import os
import sys
import time
import uuid
from datetime import datetime, timezone

import requests  # pip install requests
from requests.auth import HTTPBasicAuth


def ts_iso(t: float) -> str:
    return datetime.fromtimestamp(t, tz=timezone.utc).isoformat(timespec="milliseconds")


def probe_line(probe_id: str, t: float) -> str:
    # Format giống Airflow task log để pipeline parse được. Mức INFO để không bật alert.
    return f"[{ts_iso(t)}] {{probe}} INFO - probe_id={probe_id} latency-measurement\n"


def wait_for_doc(es_url: str, auth, index: str, probe_id: str, timeout: int) -> float | None:
    """Poll ES search, return t_visible (epoch) hoặc None nếu timeout."""
    query = {
        "size": 1,
        "query": {"term": {"message.keyword": {"value": f"probe_id={probe_id} latency-measurement"}}},
        "sort": [{"@timestamp": "desc"}],
    }
    deadline = time.time() + timeout
    while time.time() < deadline:
        r = requests.post(
            f"{es_url}/{index}/_search",
            auth=auth,
            json=query,
            timeout=5,
            verify=True,
        )
        if r.status_code == 200 and r.json().get("hits", {}).get("total", {}).get("value", 0) > 0:
            return time.time()
        time.sleep(1.0)
    return None


def percentile(values: list[float], p: float) -> float:
    if not values:
        return float("nan")
    values = sorted(values)
    k = (len(values) - 1) * p
    f = int(k)
    c = min(f + 1, len(values) - 1)
    return values[f] + (values[c] - values[f]) * (k - f)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--log-file", required=True, help="File để append probe lines")
    ap.add_argument("--index", required=True, help="ES index/data stream để search")
    ap.add_argument("--duration", type=int, default=3600, help="Tổng thời gian chạy (s)")
    ap.add_argument("--interval", type=int, default=30, help="Mỗi N giây append 1 probe")
    ap.add_argument("--per-probe-timeout", type=int, default=120)
    ap.add_argument("--out", default="latency-results.csv")
    args = ap.parse_args()

    es_url = os.environ["ES_URL"].rstrip("/")
    auth = HTTPBasicAuth(os.environ["ES_USER"], os.environ["ES_PASS"])

    os.makedirs(os.path.dirname(args.log_file) or ".", exist_ok=True)

    latencies: list[float] = []
    missed = 0

    with open(args.out, "w", newline="") as csvf:
        w = csv.writer(csvf)
        w.writerow(["probe_id", "t_written_iso", "t_visible_iso", "latency_ms", "missed"])

        end_time = time.time() + args.duration
        i = 0
        while time.time() < end_time:
            i += 1
            probe_id = uuid.uuid4().hex
            t_written = time.time()
            with open(args.log_file, "a") as f:
                f.write(probe_line(probe_id, t_written))
                f.flush()
                os.fsync(f.fileno())

            t_visible = wait_for_doc(es_url, auth, args.index, probe_id, args.per_probe_timeout)
            if t_visible is None:
                missed += 1
                w.writerow([probe_id, ts_iso(t_written), "", "", 1])
                print(f"[{i}] MISS probe={probe_id}", flush=True)
            else:
                lat_ms = (t_visible - t_written) * 1000.0
                latencies.append(lat_ms)
                w.writerow([probe_id, ts_iso(t_written), ts_iso(t_visible), f"{lat_ms:.0f}", 0])
                print(f"[{i}] {lat_ms:7.0f} ms  probe={probe_id}", flush=True)

            # Sleep phần còn lại của interval (nếu round trip < interval)
            slept = time.time() - t_written
            if slept < args.interval:
                time.sleep(args.interval - slept)

    print("\n=== Summary ===")
    print(f"samples     : {len(latencies)}")
    print(f"missed      : {missed}")
    if latencies:
        print(f"p50         : {percentile(latencies, 0.50):.0f} ms")
        print(f"p95         : {percentile(latencies, 0.95):.0f} ms")
        print(f"p99         : {percentile(latencies, 0.99):.0f} ms")
        print(f"max         : {max(latencies):.0f} ms")
    print(f"\nResults → {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
