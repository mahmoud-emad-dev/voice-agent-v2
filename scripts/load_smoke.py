"""Load smoke over HTTP: N concurrent visitor sessions, each sending turns over SSE.

  uv run python scripts/load_smoke.py --url https://<agent> --sessions 5 --turns 2

Each session is one visitor (its own token from the widget bootstrap): it streams a turn,
waits for the end, then sends the next in the same server session. Per turn it records the
HTTP status, the time to the first text event and to the end of the stream, as the visitor's
browser would see them. A 429 is the service's own limit answering (per client, per site,
per day), counted apart from errors.
asyncio and the HTTP client the service already uses are enough at this scale; no load
tool to install.
"""

import argparse
import asyncio
import json
import time
from typing import Any

import httpx2

QUESTIONS = ("laptops under 6000", "what is your return policy?", "phones with the best camera")


async def turn(
    client: httpx2.AsyncClient, headers: dict[str, str], message: str, session: str | None
) -> dict[str, Any]:
    body: dict[str, Any] = {"message": message}
    if session:
        body["session_id"] = session
    started = time.perf_counter()
    row: dict[str, Any] = {"status": None, "ttft_ms": None, "total_ms": None, "session_id": session}
    try:
        async with client.stream(
            "POST", "/api/v1/turns/stream", json=body, headers=headers
        ) as response:
            row["status"] = response.status_code
            if response.status_code != 200:
                await response.aread()
                return row
            async for line in response.aiter_lines():
                if not line.startswith("data:"):
                    continue
                event = json.loads(line[5:])
                if event.get("type") == "turn_started":
                    row["session_id"] = event["session_id"]
                elif event.get("type") == "assistant_text_delta" and row["ttft_ms"] is None:
                    row["ttft_ms"] = round((time.perf_counter() - started) * 1000)
                elif event.get("type") == "error":
                    row["error"] = event.get("code")
    except httpx2.HTTPError as error:
        row["error"] = type(error).__name__
    row["total_ms"] = round((time.perf_counter() - started) * 1000)
    return row


async def visitor(
    client: httpx2.AsyncClient, site: str, turns: int, index: int
) -> list[dict[str, Any]]:
    # One visitor token per simulated browser, as the widget gets on page load.
    boot = await client.post("/api/v1/widget/bootstrap", json={"site_id": site})
    boot.raise_for_status()
    headers = {"Authorization": f"Bearer {boot.json()['token']}"}
    rows, session = [], None
    for n in range(turns):
        row = await turn(client, headers, QUESTIONS[(index + n) % len(QUESTIONS)], session)
        session = row["session_id"]
        rows.append(row)
    return rows


async def smoke(
    url: str,
    sessions: int,
    turns: int,
    site: str,
    transport: httpx2.AsyncBaseTransport | None = None,
) -> list[dict[str, Any]]:
    async with httpx2.AsyncClient(base_url=url, timeout=60, transport=transport) as client:
        runs = await asyncio.gather(*(visitor(client, site, turns, i) for i in range(sessions)))
    return [row for run in runs for row in run]


def summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    def pct(values: list[int], p: float) -> int | None:
        values = sorted(values)
        return values[min(len(values) - 1, round(p * (len(values) - 1)))] if values else None

    ok = [r for r in rows if r["status"] == 200 and not r.get("error")]
    return {
        "turns": len(rows),
        "ok": len(ok),
        "limited_429": sum(1 for r in rows if r["status"] == 429),
        "errors": len(rows) - len(ok) - sum(1 for r in rows if r["status"] == 429),
        "ttft_p50_ms": pct([r["ttft_ms"] for r in ok if r["ttft_ms"]], 0.5),
        "ttft_p95_ms": pct([r["ttft_ms"] for r in ok if r["ttft_ms"]], 0.95),
        "total_p50_ms": pct([r["total_ms"] for r in ok], 0.5),
        "total_p95_ms": pct([r["total_ms"] for r in ok], 0.95),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", required=True)
    parser.add_argument("--sessions", type=int, default=1)
    parser.add_argument("--turns", type=int, default=1)
    parser.add_argument("--site", default="demo-electronics")
    args = parser.parse_args()
    rows = asyncio.run(smoke(args.url, args.sessions, args.turns, args.site))
    print(json.dumps({"sessions": args.sessions, **summary(rows), "rows": rows}))


if __name__ == "__main__":
    main()
