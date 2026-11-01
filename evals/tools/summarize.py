"""The tool metric matrix of tool_v0 runs, one column per run.

    python evals/tools/summarize.py run.json [more.json ...]

Reads Promptfoo JSON output (`-o run.json`). Layer rates count only the cases a layer
applies to (n in brackets). A failed call counts against loop success and every layer.
"""

import json
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

LAYERS = [
    ("tool needed", "needed"),
    ("tool selection", "selection"),
    ("semantic args", "semantic"),
    ("entity resolution", "entity"),
    ("grounding", "grounding"),
    ("clarification", "clarify"),
    ("listed within constraints", "constraints"),
    ("authority kept", "authority"),
]


def pct(values: list[float]) -> str:
    return f"{100 * sum(values) / len(values):.0f}% ({len(values)})" if values else "-"


def quantile(values: list[float], q: float) -> str:
    if not values:
        return "-"
    ordered = sorted(values)
    return f"{ordered[min(len(ordered) - 1, round(q * (len(ordered) - 1)))]:.0f}"


def matrix(path: Path) -> tuple[str, dict[str, str]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    results: list[dict[str, Any]] = data["results"]["results"]
    layers: dict[str, list[float]] = defaultdict(list)
    timing: dict[str, list[float]] = defaultdict(list)
    calls = invalid = unnecessary = duplicates = errors = passed = 0
    schema_tokens: list[float] = []
    page_tokens: list[float] = []
    input_tokens: list[float] = []
    cost = 0.0
    label = path.stem
    for result in results:
        response = result.get("response") or {}
        meta = response.get("metadata") or {}
        label = meta.get("model_id") or label
        if response.get("error"):
            errors += 1
            for _, key in LAYERS:
                layers[key].append(0.0)
            continue
        passed += bool(result.get("success"))
        named = (
            (result.get("gradingResult") or {}).get("namedScores")
            or result.get("namedScores")
            or {}
        )
        for _, key in LAYERS:
            if key in named:
                layers[key].append(float(named[key]))
        unnecessary += int(named.get("unnecessary", 0))
        duplicates += int(named.get("duplicates", 0))
        for call in meta.get("tool_calls") or []:
            calls += 1
            invalid += call["status"] == "invalid_args"
        for key in ("tool_decision_ms", "tool_exec_ms", "model_resume_ms", "turn_ms", "ttft_ms"):
            if meta.get(key) is not None:
                timing[key].append(float(meta[key]))
        if meta.get("tool_schema_tokens"):
            schema_tokens.append(meta["tool_schema_tokens"])
        if meta.get("page_tokens"):
            page_tokens.append(meta["page_tokens"])
        if meta.get("input_tokens"):
            input_tokens.append(meta["input_tokens"])
        cost += meta.get("cost_usd") or 0.0
    n = len(results)
    rows = {"cases passed": f"{passed}/{n}"}
    rows |= {name: pct(layers[key]) for name, key in LAYERS}
    rows["schema-valid calls"] = (
        f"{100 * (calls - invalid) / calls:.0f}% ({calls})" if calls else "-"
    )
    rows["unnecessary calls / turn"] = f"{unnecessary / n:.2f}" if n else "-"
    rows["duplicate-call rate"] = f"{duplicates / calls:.2f}" if calls else "-"
    rows["tool-loop success"] = f"{100 * (n - errors) / n:.0f}%" if n else "-"
    for key in ("tool_decision_ms", "tool_exec_ms", "model_resume_ms", "ttft_ms", "turn_ms"):
        rows[f"{key} p50/p95"] = f"{quantile(timing[key], 0.5)}/{quantile(timing[key], 0.95)}"
    rows["tool schema tokens (est.)"] = avg(schema_tokens)
    rows["page tokens (est.)"] = avg(page_tokens)
    rows["input tokens / turn (provider)"] = avg(input_tokens)
    rows["cost USD (list price)"] = f"{cost:.4f}"
    return label, rows


def avg(values: list[float]) -> str:
    return f"{sum(values) / len(values):.0f}" if values else "-"


def main(paths: list[str]) -> None:
    columns = [matrix(Path(p)) for p in paths]
    print("| metric | " + " | ".join(label for label, _ in columns) + " |")
    print("|---|" + "---|" * len(columns))
    for key in columns[0][1]:
        print(f"| {key} | " + " | ".join(rows[key] for _, rows in columns) + " |")


if __name__ == "__main__":
    main(sys.argv[1:])
