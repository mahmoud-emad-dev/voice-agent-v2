"""Score the router on a routing_v0 split, and the role tool subsets on the tool sets.

    uv run python evals/routing/run.py dev|heldout [--mode rules|small_model] [--json out.json]
    uv run python evals/routing/run.py tools

`dev`/`heldout`: macro-F1 over sales/support/general, the confusion matrix, and where each
decision came from (rule, previous role, model, default). small_model calls the configured
text model for the messages the rules cannot place (settings as for the service);
--model-only sends every message to it, to compare the model with the rules.
`tools`: for every case of tool_v0, cart_v0 and tool_v1, the role the router picks and
whether that role is offered the tools the case expects (role tool-subset correctness).
"""

import argparse
import asyncio
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

import yaml

from vagent.application.routing import Route, Router
from vagent.domain.roles import ROLES, RoleName

HERE = Path(__file__).parent
LABELS: tuple[RoleName, ...] = ("sales", "support", "general")
COMMERCE_ROLES: tuple[RoleName, ...] = ("general", "sales", "support")


def macro_f1(pairs: list[tuple[str, str]]) -> tuple[float, dict[str, float]]:
    """Macro-F1 over LABELS of (expected, got) pairs, with each label's F1."""
    per: dict[str, float] = {}
    for label in LABELS:
        tp = sum(1 for e, g in pairs if e == label and g == label)
        fp = sum(1 for e, g in pairs if e != label and g == label)
        fn = sum(1 for e, g in pairs if e == label and g != label)
        per[label] = 2 * tp / (2 * tp + fp + fn) if tp else 0.0
    return sum(per.values()) / len(per), per


async def score_split(split: str, router: Router, model_only: bool = False) -> dict[str, Any]:
    cases = yaml.safe_load((HERE / f"routing_v0_{split}.yaml").read_text(encoding="utf-8"))
    rows = []
    for case in cases:
        if model_only:
            route: Route = await router.classify(case["message"], COMMERCE_ROLES)
        else:
            route = await router.route(case["message"], COMMERCE_ROLES, case.get("previous"))
        rows.append(
            {"id": case["id"], "expect": case["expect"], "got": route.role}
            | {"source": route.source, "cue": route.cue, "model_ms": route.model_ms}
        )
    f1, per = macro_f1([(r["expect"], r["got"]) for r in rows])
    return {
        "split": split,
        "mode": "model_only" if model_only else router.mode,
        "cases": len(rows),
        "macro_f1": round(f1, 3),
        "f1": {k: round(v, 3) for k, v in per.items()},
        "accuracy": round(sum(r["expect"] == r["got"] for r in rows) / len(rows), 3),
        "sources": dict(Counter(r["source"] for r in rows)),
        "confusion": dict(Counter(f"{r['expect']}->{r['got']}" for r in rows)),
        "errors": [r for r in rows if r["expect"] != r["got"]],
        "rows": rows,
    }


async def score_tools(router: Router) -> dict[str, Any]:
    root = HERE.parent / "tools"
    rows = []
    for name in ("tool_v0", "cart_v0", "tool_v1"):
        for case in yaml.safe_load((root / f"{name}.yaml").read_text(encoding="utf-8")):
            v = case["vars"]
            needed = set(v.get("expect", {}).get("tools", []))
            route = await router.route(v["message"], COMMERCE_ROLES)
            offered = ROLES[route.role].tools
            missing = sorted(needed - offered) if offered is not None else []
            rows.append({"id": v["case_id"], "role": route.role, "needs": sorted(needed),
                         "missing": missing})  # fmt: skip
    ok = sum(not r["missing"] for r in rows)
    return {
        "cases": len(rows),
        "subset_correct": round(ok / len(rows), 3),
        "roles": dict(Counter(r["role"] for r in rows)),
        "errors": [r for r in rows if r["missing"]],
    }


def _classifier() -> Any:
    from vagent.bootstrap import build_model  # the service's own model, as configured
    from vagent.config.settings import Settings

    return build_model(Settings().model)


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("split", choices=["dev", "heldout", "tools"])
    parser.add_argument("--mode", choices=["rules", "small_model"], default="rules")
    # Every message to the small model, no rules: the comparison for the rules.
    parser.add_argument("--model-only", action="store_true")
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()
    model = args.mode == "small_model" or args.model_only
    classifier = _classifier() if model else None
    router = Router("small_model" if model else "rules", classifier)
    try:
        if args.split == "tools":
            result = await score_tools(router)
        else:
            result = await score_split(args.split, router, args.model_only)
    finally:
        if classifier is not None:
            await classifier.aclose()
    if args.json:
        args.json.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    shown = {k: v for k, v in result.items() if k != "rows"}
    json.dump(shown, sys.stdout, ensure_ascii=False, indent=1)
    print()


if __name__ == "__main__":
    asyncio.run(main())
