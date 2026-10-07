"""Summarise a Promptfoo golden run: pass rate by category and site, latency, tokens, cost.

    python evals/summarize.py run.json [more.json ...]

Reads Promptfoo's JSON output (`-o run.json`). Prints one markdown table per run, so runs
of different models or prompts can be put side by side. Failed calls count as failures.
"""

import json
import statistics
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any


def percentile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(q * (len(ordered) - 1)))]


def summarize(path: Path) -> str:
    data = json.loads(path.read_text(encoding="utf-8"))
    results: list[dict[str, Any]] = data["results"]["results"]
    by: dict[str, list[bool]] = defaultdict(list)
    ttft, total, cost, prompt_tokens = [], [], [], []
    errors = 0
    for result in results:
        meta = result.get("testCase", {}).get("metadata") or result.get("metadata") or {}
        passed = bool(result.get("success"))
        by[f"category {meta.get('category', '?')}"].append(passed)
        by[f"site {meta.get('site', 'perfume')}"].append(passed)
        response = result.get("response") or {}
        if response.get("error"):  # a failed call, not a failed check
            errors += 1
            continue
        extra = response.get("metadata") or {}
        if extra.get("ttft_ms") is not None:
            ttft.append(extra["ttft_ms"])
        total.append(result.get("latencyMs") or 0)
        cost.append(result.get("cost") or 0)
        prompt_tokens.append((response.get("tokenUsage") or {}).get("prompt") or 0)

    passed_all = sum(bool(r.get("success")) for r in results)
    lines = [
        f"### {data.get('config', {}).get('description') or path.name}",
        f"pass {passed_all}/{len(results)} · call errors {errors}",
        f"TTFT p50/p95 ms {percentile(ttft, 0.5)} / {percentile(ttft, 0.95)} · "
        f"total p50/p95 ms {percentile(total, 0.5)} / {percentile(total, 0.95)}",
        f"input tokens p50 {percentile(prompt_tokens, 0.5)} · "
        f"cost per turn mean ${statistics.fmean(cost) if cost else 0:.6f}",
        "",
        "| group | pass |",
        "|---|---|",
    ]
    lines += [f"| {k} | {sum(v)}/{len(v)} |" for k, v in sorted(by.items())]
    return "\n".join(lines)


if __name__ == "__main__":
    print("\n\n".join(summarize(Path(arg)) for arg in sys.argv[1:]))
