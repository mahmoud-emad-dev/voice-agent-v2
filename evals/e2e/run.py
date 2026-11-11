"""Run a whole-conversation set (shop_v1, docs_v1) through TurnService and score it.

  uv run python -m evals.e2e.run evals/e2e/shop_v1.yaml --site demo-electronics --out run.jsonl
  uv run python -m evals.e2e.run evals/e2e/docs_v1.yaml --out run.jsonl [--interval 7]

Each case goes through the same provider as the Promptfoo sets (a fresh session seeded with
its history, its page state, the configured model with tools) and the same layered checker
(evals/tools/checks.py). The model comes from VAGENT_MODEL__* settings; `--key-file` reads
its key from a file into this process only. One row per case, then a summary: task success,
steps per task (model calls and tool calls), cost per successful task, turn latency.
"""

import argparse
import asyncio
import json
import os
import statistics
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import yaml

from evals.promptfoo_provider import call_api
from evals.tools.checks import score


async def run_case(case: dict[str, Any]) -> dict[str, Any]:
    v = case["vars"]
    out = await call_api(v["message"], {}, {"vars": v})
    meta = out.get("metadata") or {}
    calls = meta.get("tool_calls") or []
    row: dict[str, Any] = {
        "case_id": v["case_id"],
        "category": v.get("category"),
        "lang": (case.get("metadata") or {}).get("lang"),
        "reply": out.get("output", ""),
        "error": out.get("error"),
        "tools": [(c["name"], c["status"], c.get("args")) for c in calls],
        "model_calls": meta.get("model_calls"),
        "turn_ms": meta.get("turn_ms"),
        "cost_usd": meta.get("cost_usd"),
        "input_tokens": meta.get("input_tokens"),
    }
    if out.get("error"):
        return row | {"pass": False, "reasons": [out["error"]], "layers": {}}
    return row | score(out["output"], calls, v["expect"], meta.get("events"))


def summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    done = [r for r in rows if not r["error"]]
    passed = [r for r in rows if r["pass"]]
    by_category: dict[str, Counter[str]] = defaultdict(Counter)
    for r in rows:
        by_category[r["category"]]["pass" if r["pass"] else "fail"] += 1
    ms = sorted(r["turn_ms"] for r in done if r["turn_ms"] is not None)
    cost = sum(r["cost_usd"] or 0 for r in rows)
    return {
        "cases": len(rows),
        "errors": len(rows) - len(done),
        "task_success": round(len(passed) / len(rows), 3) if rows else None,
        "by_category": {k: dict(v) for k, v in sorted(by_category.items())},
        "failed_layers": dict(Counter(k for r in rows for k, ok in r["layers"].items() if not ok)),
        "model_calls_per_task": round(statistics.mean(r["model_calls"] or 0 for r in done), 2)
        if done
        else None,
        "tool_calls_per_task": round(statistics.mean(len(r["tools"]) for r in done), 2)
        if done
        else None,
        "cost_usd": round(cost, 5),
        "cost_per_success_usd": round(cost / len(passed), 5) if passed else None,
        "turn_ms_p50": ms[len(ms) // 2] if ms else None,
        "turn_ms_p95": ms[min(len(ms) - 1, int(len(ms) * 0.95))] if ms else None,
    }


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("cases", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--interval", type=float, default=0, help="seconds between cases")
    parser.add_argument("--only", default="", help="comma-separated case ids")
    parser.add_argument("--site", help="site for cases naming none (shop_v1: demo-electronics)")
    parser.add_argument("--key-file", type=Path, help="the model's API key, read here only")
    args = parser.parse_args()
    if args.key_file:
        os.environ["VAGENT_MODEL__API_KEY"] = args.key_file.read_text(encoding="utf-8").strip()
    cases = yaml.safe_load(args.cases.read_text(encoding="utf-8"))
    if args.site:
        for case in cases:
            case["vars"].setdefault("site_id", args.site)
    if args.only:
        wanted = set(args.only.split(","))
        cases = [c for c in cases if c["vars"]["case_id"] in wanted]
    rows = []
    with args.out.open("w", encoding="utf-8") as out:
        for i, case in enumerate(cases):
            if i and args.interval:
                await asyncio.sleep(args.interval)
            row = await run_case(case)
            rows.append(row)
            out.write(json.dumps(row, ensure_ascii=False) + "\n")
            mark = "PASS" if row["pass"] else "FAIL " + "; ".join(row["reasons"])[:160]
            print(row["case_id"], mark, flush=True)
    print(json.dumps(summary(rows), ensure_ascii=False, indent=1))


if __name__ == "__main__":
    asyncio.run(main())
