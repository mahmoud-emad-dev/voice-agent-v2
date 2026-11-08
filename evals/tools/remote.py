"""Run the tool cases against a deployed service, through its public API only.

  uv run python -m evals.tools.remote --url https://<agent> --out run.jsonl [--interval 7]

A deployment is judged as a visitor reaches it: one POST /api/v1/turns per case, with the
page state the case names. Cases that need a server session seeded with earlier turns
(`history`) are skipped: the public API does not let a client write history, by design.
The response names each tool call and its status but not its arguments, so a case is
scored on the layers visible from outside (needed, selection, schema, result, reply);
argument checks stay with the in-process runs. `--interval` keeps the run under the
service's per-client turn limit (10 a minute by default).
"""

import argparse
import json
import time
from collections import Counter
from pathlib import Path
from typing import Any, Protocol

import yaml

from evals.tools.checks import score

TOOLS = Path(__file__).parent
CASE_FILES = ("tool_v0.yaml", "cart_v0.yaml")
HIDDEN = ("args", "forbid_args", "ids")  # need tool arguments, which the API does not return


class Poster(Protocol):
    def post(self, url: str, *, json: Any, headers: dict[str, str] | None = None) -> Any: ...


def runnable(case: dict[str, Any]) -> bool:
    return not case["vars"].get("history")


def run_case(client: Poster, case: dict[str, Any], pages: dict[str, Any]) -> dict[str, Any]:
    v = case["vars"]
    # Each case is a new visitor of its site, as a fresh browser would be.
    site = v.get("site_id", "demo-electronics")
    boot = client.post("/api/v1/widget/bootstrap", json={"site_id": site})
    if boot.status_code != 200:
        return {
            "case_id": v["case_id"],
            "status": boot.status_code,
            "pass": False,
            "reason": f"bootstrap http {boot.status_code}",
        }
    headers = {"Authorization": f"Bearer {boot.json()['token']}"}
    body: dict[str, Any] = {"message": v["message"]}
    if v.get("page"):
        body["page"] = pages[v["page"]]
    started = time.perf_counter()
    response = client.post("/api/v1/turns", json=body, headers=headers)
    row: dict[str, Any] = {
        "case_id": v["case_id"],
        "status": response.status_code,
        "client_ms": round((time.perf_counter() - started) * 1000),
    }
    if response.status_code != 200:
        return row | {"pass": False, "reason": f"http {response.status_code}"}
    result = response.json()
    calls = [{"name": t["name"], "status": t["status"], "args": {}} for t in result["tools"]]
    expect = {k: val for k, val in v["expect"].items() if k not in HIDDEN}
    graded = score(result["reply"], calls, expect)
    return row | {
        "pass": graded["pass"],
        "reason": "; ".join(graded["reasons"]),
        "layers": graded["layers"],
        "tools": [c["name"] for c in calls],
        "turn_id": result["turn_id"],
        "model_ms": result["timing"]["total_ms"],
        "ttft_ms": result["timing"]["ttft_ms"],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--interval", type=float, default=7.0)
    args = parser.parse_args()
    import httpx2

    pages = yaml.safe_load((TOOLS / "pages.yaml").read_text(encoding="utf-8"))
    cases = [c for f in CASE_FILES for c in yaml.safe_load((TOOLS / f).read_text("utf-8"))]
    todo = [c for c in cases if runnable(c)]
    print(f"{len(todo)} of {len(cases)} cases runnable over the public API")
    counts: Counter[str] = Counter()
    with httpx2.Client(base_url=args.url, timeout=60) as client, args.out.open("w") as out:
        for case in todo:
            row = run_case(client, case, pages)
            out.write(json.dumps(row) + "\n")
            out.flush()
            counts["pass" if row["pass"] else "fail"] += 1
            print(row["case_id"], "PASS" if row["pass"] else f"FAIL {row['reason']}", flush=True)
            time.sleep(args.interval)
    print(dict(counts))


if __name__ == "__main__":
    main()
