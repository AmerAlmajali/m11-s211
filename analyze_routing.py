"""Consolidated routing analysis report writer.

Reads the routing fixture, drives each question through the live router,
pulls per-service `/metrics`, and writes `routing-analysis-report.md` with:
- Routing accuracy against the fixture's `expected` labels
- Per-service request volume + p95 latency from `/metrics`
- One identified routing pattern (e.g., backend imbalance)
- A short cross-service correlation paragraph
"""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from typing import Any

import httpx


def load_fixture(path: str) -> list[dict[str, str]]:
    """Read the routing fixture's questions list."""
    with open(path) as f:
        payload = json.load(f)
    return payload["questions"]


def drive_router(
    router_base: str, questions: list[dict[str, str]]
) -> list[dict[str, Any]]:
    """POST each question to the router; return the list of routing decisions.

    Each returned dict is the router's `decision` object (request_id,
    question, target, ts) plus the fixture's `expected` label attached, so
    routing_accuracy() can score it directly.
    """
    decisions: list[dict[str, Any]] = []
    with httpx.Client(timeout=10.0) as client:
        for q in questions:
            resp = client.post(f"{router_base}/route", json={"question": q["question"]})
            resp.raise_for_status()
            payload = resp.json()
            decision = dict(payload["decision"])
            decision["expected"] = q["expected"]
            decisions.append(decision)
    return decisions


def routing_accuracy(decisions: list[dict[str, Any]]) -> float:
    """Return the fraction of decisions whose `target` matches `expected`."""
    if not decisions:
        return 0.0
    correct = sum(1 for d in decisions if d.get("target") == d.get("expected"))
    return correct / len(decisions)


def fetch_metrics(base_url: str) -> str:
    """GET {base_url}/metrics and return the OpenMetrics text body."""
    with httpx.Client(timeout=10.0) as client:
        resp = client.get(f"{base_url}/metrics")
        resp.raise_for_status()
        return resp.text


# --- OpenMetrics parsing helpers -------------------------------------------
# Minimal parser for the subset of the format prometheus_client emits:
# metric_name{label="value",...} number   (and bare "metric_name number" for
# metrics with no labels, e.g. the default python_gc_* collectors).

_LABELED_LINE = re.compile(
    r"^([a-zA-Z_:][a-zA-Z0-9_:]*)\{([^}]*)\}\s+([-+0-9.eE]+|nan)$"
)
_LABEL_PAIR = re.compile(r'(\w+)="([^"]*)"')


def _parse_openmetrics(text: str) -> list[tuple[str, dict[str, str], float]]:
    rows: list[tuple[str, dict[str, str], float]] = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        m = _LABELED_LINE.match(line)
        if m:
            name, label_str, val = m.groups()
            labels = dict(_LABEL_PAIR.findall(label_str))
            try:
                rows.append((name, labels, float(val)))
            except ValueError:
                continue
            continue
        parts = line.split()
        if len(parts) == 2:
            name, val = parts
            try:
                rows.append((name, {}, float(val)))
            except ValueError:
                continue
    return rows


def _service_stats(metrics_text: str) -> dict[str, Any]:
    """Aggregate request volume, error rate, and an approximate p95 latency
    (in ms) from one service's raw /metrics text."""
    rows = _parse_openmetrics(metrics_text)

    total_requests = 0.0
    error_requests = 0.0
    # le (float, seconds) -> cumulative observation count, summed across
    # every endpoint label for this service (histogram buckets are
    # cumulative by construction).
    buckets: dict[float, float] = {}

    for name, labels, value in rows:
        if name == "service_requests_total":
            total_requests += value
            status = labels.get("status", "")
            if status.isdigit() and int(status) >= 400:
                error_requests += value
        elif name == "service_request_latency_seconds_bucket":
            le_raw = labels.get("le")
            if le_raw is None:
                continue
            le = float("inf") if le_raw == "+Inf" else float(le_raw)
            buckets[le] = buckets.get(le, 0.0) + value

    p95_latency_ms = None
    if buckets:
        sorted_les = sorted(buckets)
        total_observations = buckets[sorted_les[-1]]  # cumulative count at +Inf
        if total_observations > 0:
            threshold = 0.95 * total_observations
            for le in sorted_les:
                if buckets[le] >= threshold:
                    p95_latency_ms = None if le == float("inf") else le * 1000.0
                    break

    error_rate = (error_requests / total_requests) if total_requests else 0.0
    return {
        "total_requests": total_requests,
        "error_requests": error_requests,
        "error_rate": error_rate,
        "p95_latency_ms": p95_latency_ms,
    }


def render_report(
    decisions: list[dict[str, Any]],
    accuracy: float,
    service_metrics: dict[str, str],
    report_path: str,
) -> None:
    """Write the consolidated `routing-analysis-report.md`."""
    correct = sum(1 for d in decisions if d.get("target") == d.get("expected"))
    lines: list[str] = []

    lines.append("# Multi-Service Routing Analysis Report")
    lines.append("")

    lines.append("## Routing Accuracy")
    lines.append(f"- Accuracy: **{accuracy:.3f}** ({correct}/{len(decisions)} correct)")
    lines.append(f"- Required floor: 0.80 — {'PASS' if accuracy >= 0.80 else 'FAIL'}")
    lines.append("")

    lines.append("## Per-Service Metrics")
    lines.append("")
    lines.append("| Service | Requests | Errors | Error Rate | p95 Latency |")
    lines.append("|---|---|---|---|---|")
    for service, metrics_text in service_metrics.items():
        stats = _service_stats(metrics_text)
        p95 = (
            f"{stats['p95_latency_ms']:.1f} ms"
            if stats["p95_latency_ms"] is not None
            else "n/a"
        )
        lines.append(
            f"| {service} | {int(stats['total_requests'])} | "
            f"{int(stats['error_requests'])} | {stats['error_rate']:.2%} | {p95} |"
        )
    lines.append("")

    lines.append("## Routing Pattern")
    lines.append("")
    target_counts = Counter(d.get("target") for d in decisions)
    total = len(decisions) or 1
    for target, count in target_counts.most_common():
        lines.append(f"- `{target}`: {count}/{len(decisions)} ({count / total:.1%})")
    if len(target_counts) == 1 and decisions:
        only_target = next(iter(target_counts))
        lines.append(
            f"- All traffic in this fixture routed to a single backend (`{only_target}`); "
            "no imbalance to correct for given the current question mix."
        )
    lines.append("")

    lines.append("## Cross-Service Correlation")
    lines.append("")
    sample = decisions[0] if decisions else None
    if sample:
        lines.append(
            f"Each `/route` call generates a `request_id` (e.g. `{sample.get('request_id')}`) "
            "that the router forwards to the chosen backend via the `X-Request-ID` header. "
            "Both the router and the downstream service emit a structured JSON log line "
            "containing that same `request_id`, so filtering `docker compose logs` by any "
            "single request-id surfaces the full cross-service trace for that request."
        )
    else:
        lines.append(
            "No decisions were recorded, so no correlation trace is available."
        )
    lines.append("")

    with open(report_path, "w") as f:
        f.write("\n".join(lines) + "\n")


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="M11 Stretch-Thu routing analysis")
    p.add_argument("--fixture", required=True)
    p.add_argument("--router-base", required=True)
    p.add_argument("--ner-kg-base", required=True)
    p.add_argument("--rag-base", required=True)
    p.add_argument("--report-out", default="routing-analysis-report.md")
    return p.parse_args()


def main() -> None:
    args = parse_args()
    questions = load_fixture(args.fixture)
    decisions = drive_router(args.router_base, questions)
    accuracy = routing_accuracy(decisions)
    service_metrics = {
        "router": fetch_metrics(args.router_base),
        "ner-kg": fetch_metrics(args.ner_kg_base),
        "rag": fetch_metrics(args.rag_base),
    }
    render_report(decisions, accuracy, service_metrics, args.report_out)
    print(f"Wrote {args.report_out} (accuracy={accuracy:.3f})")


if __name__ == "__main__":
    main()
