"""`vagent-usage`: what the turn ledger says was used and what it cost, at list price.

    vagent-usage [--by site|session|lane|tier|model] [--days N] [--ledger FILE]

Reads the ledger only (observability/measurement.py); it writes nothing and calls nobody. A
cost is the tokens each provider reported times the price configured for its model: an
estimate to compare with the invoice, not the invoice. Nothing is counted twice: a delegated
task's cost is in the turn records of the model runs that did it, a voice connection's in its
session record. Not in the ledger, so not here: the speech services of the cascade lane
(their turns are listed as such), embeddings, and machines.
"""

import argparse
import json
from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from vagent.config import Settings

GROUPS = ("site", "session", "lane", "tier", "model")


@dataclass
class Use:
    answered: int = 0  # turns that ended with an answer, typed, spoken or cascade
    failed: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    voice_s: float = 0.0
    usd: float = 0.0
    unpriced: int = 0  # model runs without a token report: their cost is missing above


def read(path: Path, since: datetime | None = None) -> Iterator[dict[str, Any]]:
    with path.open(encoding="utf-8") as ledger:
        for line in ledger:
            try:
                record = json.loads(line)
                if since is None or datetime.fromisoformat(record["at"]) >= since:
                    yield record
            except ValueError, KeyError, TypeError:
                continue  # a line cut by a crash says nothing about the others


def summarize(records: Iterable[dict[str, Any]], by: str = "site") -> dict[str, Use]:
    records = list(records)
    spoken = {r["turn_id"] for r in records if r.get("kind") == "cascade_turn"}
    table: defaultdict[str, Use] = defaultdict(Use)
    for r in records:
        kind = r.get("kind")
        if kind == "turn":
            if r.get("delegation_id"):
                lane = "delegated work"
            else:
                lane = "cascade (speech not priced)" if r["turn_id"] in spoken else "text"
            tier, model = r.get("model_tier", "cheap"), f"{r['route']}/{r['model_id']}"
        elif kind in ("voice_turn", "voice_session"):
            # The turns of a connection are counted one by one, its tokens once at its end.
            lane, tier, model = "native voice", "voice", r["model_id"]
        else:
            continue
        key = {
            "site": r["site_id"],
            "session": f"{r['site_id']}/{r['session_id']}",
            "lane": lane,
            "tier": tier,
            "model": model,
        }[by]
        use = table[key]
        if kind == "voice_turn":
            use.answered += r["stored"]
            continue
        if kind == "voice_session":
            use.voice_s += r["seconds"]
        elif r["outcome"] != "ok":
            use.failed += 1
        elif not r.get("delegation_id"):  # its voice turn is the answer
            use.answered += 1
        use.input_tokens += r.get("input_tokens") or 0
        use.output_tokens += r.get("output_tokens") or 0
        summary = (r.get("summary") or {}).get("cost_usd") or 0
        use.usd += (r.get("cost_usd") or 0) + summary
        use.unpriced += r.get("cost_usd") is None
    return dict(table)


def render(table: dict[str, Use], by: str) -> str:
    rows = [(by, "answered", "failed", "tokens in", "out", "voice min", "USD", "USD/answer", "?")]
    for key, use in sorted(table.items(), key=lambda item: -item[1].usd):
        rows.append(
            (
                key,
                str(use.answered),
                str(use.failed),
                str(use.input_tokens),
                str(use.output_tokens),
                f"{use.voice_s / 60:.1f}",
                f"{use.usd:.4f}",
                f"{use.usd / use.answered:.4f}" if use.answered else "-",
                str(use.unpriced),
            )
        )
    widths = [max(map(len, column)) for column in zip(*rows, strict=True)]
    return "\n".join(
        "  ".join(
            [
                row[0].ljust(widths[0]),
                *(c.rjust(w) for c, w in zip(row[1:], widths[1:], strict=True)),
            ]
        )
        for row in rows
    )


def main() -> None:
    parser = argparse.ArgumentParser(prog="vagent-usage", description="Usage and cost, by ...")
    parser.add_argument("--by", choices=GROUPS, default="site")
    parser.add_argument("--days", type=float, help="only the last N days")
    parser.add_argument("--ledger", type=Path, help="default: this deployment's turn ledger")
    args = parser.parse_args()
    path = args.ledger or Settings().observability.turn_ledger_path
    if not path.exists():
        parser.exit(1, f"no ledger at {path}\n")
    since = datetime.now(UTC) - timedelta(days=args.days) if args.days else None
    print(render(summarize(read(path, since), args.by), args.by))
    print("? = model runs without a token report. List prices, not an invoice.")


if __name__ == "__main__":
    main()
