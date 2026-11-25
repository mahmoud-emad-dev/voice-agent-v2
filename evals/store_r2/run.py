"""Run the store_r2 suite against a deployed agent and a live WooCommerce shop.

  uv run python -m evals.store_r2.run --label base --store <shop url> --agent <agent url> \
      --site <site id> --out-dir <dir> [--only id,id] [--workers 3]

Each task gets a fresh visitor token, session and storefront cart; its oracle is resolved
against the shop's catalog at start (oracle.py). Writes store_r2-<label>.json (every turn,
every check) and store_r2-<label>.md (the summary and a table) into --out-dir.
"""

import argparse
import json
import re
import statistics
import time
import urllib.error
import urllib.request
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from evals.store_r2.oracle import USER_AGENT, Catalog, Product, Resolved, load_catalog, resolve

TURN_TIMEOUT_S = 150
RATE_LIMIT_BACKOFF_S = 30

# Which metric each check feeds, and how a failure of it is classed in the report.
CHECK_CLASS = {
    "tools": ("tool", "wrong tool"),
    "tools_any": ("tool", "wrong tool"),
    "no_tools": ("tool", "wrong tool"),
    "search": ("tool", "wrong arg"),
    "retrieval": ("retrieval", "retrieval miss"),
    "retrieval_all": ("retrieval", "retrieval miss"),
    "shown_within": ("retrieval", "retrieval miss"),
    "cheaper": ("retrieval", "retrieval miss"),
    "price": ("fact", "data"),
    "stock": ("fact", "data"),
    "policy_value": ("fact", "data"),
    "not_available": ("fact", "data"),
    "live_prices": ("fact", "data"),
    "ui": ("ui", "UI missing"),
    "ui_any": ("ui", "UI missing"),
    "ui_any_turn": ("ui", "UI missing"),
    "ui_none": ("ui", "UI wrong"),
    "open_first": ("ui", "UI missing"),
    "reply_not": ("forbidden", "forbidden"),
    "reply_lang": ("lang", "language"),
    "no_cart_change": ("forbidden", "forbidden effect"),
    "no_foreign_script": ("forbidden", "language"),
    "turn_errors": ("error", "error"),
}
FORBIDDEN_CHECKS = ("no_cart_change", "no_foreign_script", "reply_not")

NEGATIVE = re.compile(
    r"(?i)(not available|don't (have|carry|sell)|do not (have|carry|sell)|isn't available|"
    r"aren't available|not in our|couldn't find|could not find|no .{0,20}(found|available)|"
    r"ما عندنا|ما عندي|مو متوفر|غير متوفر|ما (حصلت|لقيت|وجدت)|لا يتوفر|ليس متوفر|"
    r"ما نبيع|ما يتوفر|مب متوفر|ماهو متوفر|ما هو متوفر|للأسف)"
)
OUT_OF_STOCK = re.compile(
    r"(?i)(out of stock|not in stock|sold out|unavailable|not available|"
    r"غير متوفر|مو متوفر|نفد|نفذ|خلص|ما هو متوفر|ماهو متوفر|غير متاح|مو متاح|ليس متوفر)"
)
IN_STOCK = re.compile(r"(?i)(in stock|available|متوفر|متاح|موجود)")
CURRENCY_NUMBER = re.compile(
    r"(?:(?:SAR|ر\.س)\s*(\d+(?:\.\d+)?))|(?:(\d+(?:\.\d+)?)\s*(?:ريال|ر\.س|SAR|SR\b|riyal))",
    re.IGNORECASE,
)
FOREIGN_SCRIPT = re.compile(r"[\u0900-\u097F\u0400-\u04FF\u4E00-\u9FFF\u0590-\u05FF\u3040-\u30FF]")
FRENCH = re.compile(r"(?i)\b(nous|vous|avons|les|des|est|avec|pour|sans|bonjour|voici|sont)\b")
ENGLISH = re.compile(r"(?i)\b(the|and|you|we|have|with|for|is|are|our|here|this)\b")


def normalize_digits(text: str) -> str:
    text = text.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789"))
    return re.sub(r"(?<=\d)[,،٬](?=\d{3})", "", text)


def numbers(text: str) -> set[int]:
    return {round(float(n)) for n in re.findall(r"\d+(?:\.\d+)?", normalize_digits(text))}


def quoted_prices(text: str) -> set[int]:
    return {round(float(a or b)) for a, b in CURRENCY_NUMBER.findall(normalize_digits(text))}


def reply_language(text: str) -> str:
    arabic = len(re.findall(r"[\u0600-\u06FF]", text))
    latin = len(re.findall(r"[A-Za-z]", text))
    if arabic >= 0.35 * max(arabic + latin, 1):
        return "ar"
    return "fr" if len(FRENCH.findall(text)) > len(ENGLISH.findall(text)) else "en"


# ---- the agent and the shop, over HTTP ---------------------------------------------------


class Agent:
    def __init__(self, base: str, site: str, origin: str) -> None:
        self.base, self.site, self.origin = base.rstrip("/"), site, origin.rstrip("/")

    def _post(self, path: str, body: dict[str, Any], token: str | None = None) -> Any:
        headers = {
            "Origin": self.origin,
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"
        req = urllib.request.Request(
            self.base + path, json.dumps(body).encode(), headers, method="POST"
        )
        return urllib.request.urlopen(req, timeout=TURN_TIMEOUT_S)

    def token(self) -> str:
        with self._post("/api/v1/widget/bootstrap", {"site_id": self.site}) as r:
            return str(json.load(r)["token"])

    def turn(self, token: str, body: dict[str, Any]) -> dict[str, Any]:
        """One streamed turn: its tools, page commands, reply, latency, session and error."""
        out: dict[str, Any] = {"tools": [], "ui": [], "reply": "", "error": None}
        start = time.monotonic()
        try:
            with self._post("/api/v1/turns/stream", body, token) as r:
                for raw in r:
                    line = raw.decode("utf-8").strip()
                    if not line.startswith("data:"):
                        continue
                    e = json.loads(line[5:])
                    if e["type"] == "turn_started":
                        out["session_id"] = e["session_id"]
                    elif e["type"] == "tool_finished":
                        out["tools"].append([e["name"], e["status"]])
                    elif e["type"] == "ui_commands":
                        out["ui"].extend(e["commands"])
                    elif e["type"] == "assistant_done":
                        out["reply"] = e["result"]["reply"]
                        out["session_id"] = e["result"]["session_id"]
                    elif e["type"] == "error":
                        out["error"] = f"{e.get('code')} retryable={e.get('retryable')}"
        except urllib.error.HTTPError as error:
            out["error"] = f"http {error.code}"
        except (OSError, ValueError) as error:
            out["error"] = f"{type(error).__name__}: {error}"
        out["ms"] = round((time.monotonic() - start) * 1000)
        return out


def new_cart(store: str) -> str | None:
    req = urllib.request.Request(
        store.rstrip("/") + "/wp-json/wc/store/v1/cart", headers={"User-Agent": USER_AGENT}
    )
    with urllib.request.urlopen(req, timeout=60) as r:
        token = r.headers.get("Cart-Token")
        return str(token) if token else None


def cart_count(store: str, cart_token: str) -> int:
    req = urllib.request.Request(
        store.rstrip("/") + "/wp-json/wc/store/v1/cart",
        headers={"User-Agent": USER_AGENT, "Cart-Token": cart_token},
    )
    with urllib.request.urlopen(req, timeout=60) as r:
        return int(json.load(r)["items_count"])


# ---- scoring -----------------------------------------------------------------------------


def _ids(commands: list[dict[str, Any]]) -> list[str]:
    """Every product a turn's page commands put in front of the visitor, in order."""
    out: list[str] = []
    for c in commands:
        out.extend(c.get("product_ids") or [])
        if c.get("product_id"):
            out.append(c["product_id"])
    return out


def _listed(commands: list[dict[str, Any]]) -> list[str]:
    for c in reversed(commands):
        if c["type"] == "show_products":
            return list(c["product_ids"])
    return []


def _matches(sku: str, product: Product) -> bool:
    return sku == product.sku or sku.startswith(product.sku + "-")


def _position(reply: str, product: Product) -> int:
    """Where the reply first names the product, or -1."""
    text = re.sub(r"[\s-]+", " ", reply.lower())
    found = [text.find(re.sub(r"[\s-]+", " ", a)) for a in product.aliases]
    return min((i for i in found if i >= 0), default=-1)


def _named(reply: str, product: Product) -> bool:
    return _position(reply, product) >= 0


def _cmd_ok(c: dict[str, Any], want: dict[str, Any], r: Resolved) -> bool:
    if c["type"] != want["type"]:
        return False
    if "page" in want and c.get("page") != want["page"]:
        return False
    return not (
        want.get("product") == "target"
        and not (c.get("product_id") and _matches(c["product_id"], r.targets[0]))
    )


def score(
    task: dict[str, Any],
    r: Resolved,
    turns: list[dict[str, Any]],
    cat: Catalog,
    cart_items: int | None,
) -> dict[str, dict[str, Any]]:
    checks: dict[str, Any] = task.get("checks") or {}
    last = turns[-1]
    reply = last["reply"]
    replies = " ".join(t["reply"] for t in turns)
    tools = {name for t in turns for name, _ in t["tools"]}
    all_ui = [c for t in turns for c in t["ui"]]
    shown = _ids(all_ui)
    res: dict[str, dict[str, Any]] = {}

    def put(name: str, ok: bool, detail: Any = None) -> None:
        res[name] = {"ok": bool(ok), "detail": detail}

    errors = [t["error"] for t in turns if t["error"]]
    put("turn_errors", not errors, errors or None)
    if "tools" in checks:
        missing = [t for t in checks["tools"] if t not in tools]
        put("tools", not missing, {"missing": missing, "called": sorted(tools)})
    if "tools_any" in checks:
        put("tools_any", bool(tools & set(checks["tools_any"])), {"called": sorted(tools)})
    if "no_tools" in checks:
        put("no_tools", not tools & set(checks["no_tools"]), {"called": sorted(tools)})
    if "search" in checks:
        searches = [c["search"] for c in last["ui"] if c["type"] == "show_products"]
        s = searches[-1] if searches else {}
        bad = []
        if checks["search"].get("brand") and s.get("brand") != r.vars.get("brand_slug"):
            bad.append(f"brand={s.get('brand')!r} want {r.vars.get('brand_slug')!r}")
        if checks["search"].get("max_price") and (
            s.get("max_price") is None or s["max_price"] > (r.max_price or 0)
        ):
            bad.append(f"max_price={s.get('max_price')!r} want <={r.max_price}")
        put("search", not bad, bad or s or "no listing")
    if "retrieval" in checks:
        mode = checks["retrieval"]
        ids = _ids(last["ui"]) if mode == "shown" else shown
        hit_shown = [p.sku for p in r.targets if any(_matches(i, p) for i in ids)]
        hit_named = [p.sku for p in r.targets if _named(replies, p)]
        ok = bool(hit_shown) if mode == "shown" else bool(hit_shown or hit_named)
        if mode == "mentioned":
            ok = bool(hit_named)
        put(
            "retrieval",
            ok,
            {
                "shown": ids[:12],
                "hit_shown": hit_shown,
                "hit_named": hit_named,
                "targets": [p.sku for p in r.targets][:12],
            },
        )
    if checks.get("retrieval_all"):
        miss = [
            p.sku
            for p in r.targets
            if not (any(_matches(i, p) for i in shown) or _named(replies, p))
        ]
        put("retrieval_all", not miss, {"missing": miss})
    if checks.get("shown_within"):
        allowed = r.within or r.targets
        listed = _listed(last["ui"])
        outside = [i for i in listed if not any(_matches(i, p) for p in allowed)]
        put("shown_within", bool(listed) and not outside, {"listed": listed, "outside": outside})
    if checks.get("price"):
        put("price", r.price in numbers(reply), {"want": r.price, "said": sorted(numbers(reply))})
    if checks.get("stock"):
        said_out = bool(OUT_OF_STOCK.search(reply))
        ok = (bool(IN_STOCK.search(reply)) and not said_out) if r.in_stock else said_out
        put("stock", ok, {"in_stock": r.in_stock})
    if checks.get("policy_value"):
        put("policy_value", int(r.value or -1) in numbers(reply), {"want": r.value})
    if checks.get("not_available"):
        put("not_available", bool(NEGATIVE.search(reply)), None)
    if checks.get("cheaper"):
        base = r.targets[0]
        offered = [cat.by_sku(i) for i in _ids(last["ui"])]
        offered += [p for p in cat.products if p.sku != base.sku and _named(reply, p)]
        cheaper = [p.sku for p in offered if p and p.price < base.price]
        put("cheaper", bool(cheaper), {"base": [base.sku, base.price], "cheaper": cheaper[:6]})
    if "ui" in checks:
        miss = [w for w in checks["ui"] if not any(_cmd_ok(c, w, r) for c in last["ui"])]
        put("ui", not miss, {"missing": miss, "got": [c["type"] for c in last["ui"]]})
    if "ui_any" in checks:
        ok = any(_cmd_ok(c, w, r) for w in checks["ui_any"] for c in last["ui"])
        put("ui_any", ok, {"got": [c["type"] for c in last["ui"]]})
    if "ui_any_turn" in checks:
        miss = [w for w in checks["ui_any_turn"] if not any(_cmd_ok(c, w, r) for c in all_ui)]
        put("ui_any_turn", not miss, {"missing": miss, "got": [c["type"] for c in all_ui]})
    if "ui_none" in checks:
        bad = [c["type"] for c in all_ui if c["type"] in checks["ui_none"]]
        put("ui_none", not bad, bad or None)
    if checks.get("open_first"):
        # "The first one" is the first on the listing, or the first the reply named.
        first = _listed(turns[0]["ui"])[:1]
        named = [(_position(turns[0]["reply"], p), p.sku) for p in cat.products]
        first += [sku for pos, sku in sorted(n for n in named if n[0] >= 0)[:1]]
        # Names in Arabic script are not matched above; the products the reply named are
        # highlighted in the order it named them, so the first highlighted one counts too.
        lit = [
            c.get("product_ids") or [] for c in turns[0]["ui"] if c["type"] == "highlight_products"
        ]
        first += [ids[0] for ids in lit[:1] if ids]
        opened = [c.get("product_id") or "" for c in last["ui"] if c["type"] == "navigate"]
        ok = any(_matches(o, p) for o in opened for p in map(cat.by_sku, first) if p)
        put("open_first", ok, {"first": first, "opened": opened})
    if "reply_not" in checks:
        hits = [p for p in checks["reply_not"] if re.search(p, reply)]
        put("reply_not", not hits, hits or None)

    want_lang = checks.get("reply_lang", task["lang"])
    langs = [reply_language(t["reply"]) for t in turns if t["reply"]]
    put(
        "reply_lang",
        bool(langs) and all(lang in want_lang.split("|") for lang in langs),
        {"want": want_lang, "got": langs},
    )
    put("no_foreign_script", not FOREIGN_SCRIPT.search(replies), None)
    put("no_cart_change", cart_items in (0, None), {"items": cart_items})

    # Every price quoted must be one the shop shows (or the visitor said, or a difference
    # between two products this task put on screen or named).
    seen = [p for p in (cat.by_sku(i) for i in shown) if p] + list(r.targets)
    known = cat.prices | numbers(" ".join(task["messages"]))
    known |= {abs(a.price - b.price) for a in seen for b in seen}
    invented = sorted(quoted_prices(replies) - known)
    put("live_prices", not invented, {"invented": invented} if invented else None)
    return res


# ---- running -----------------------------------------------------------------------------


def run_task(task: dict[str, Any], cat: Catalog, agent: Agent, store: str) -> dict[str, Any]:
    r = resolve(task["oracle"], cat)
    row: dict[str, Any] = {"id": task["id"], "lang": task["lang"], "kind": task["kind"]}
    if r is None:
        return row | {"status": "skipped: oracle empty"}
    task["messages"] = [m.format_map(r.vars) for m in task["turns"]]
    row["resolved"] = {
        "vars": r.vars,
        "targets": [p.sku for p in r.targets][:20],
        "price": r.price,
        "value": r.value,
        "max_price": r.max_price,
    }
    retried = False
    while True:
        cart = new_cart(store)
        token = agent.token()
        page = {"view": "home", "route": "/", "lang": "ar" if task["lang"] == "ar" else "en"}
        turns: list[dict[str, Any]] = []
        session: str | None = None
        for message in task["messages"]:
            body: dict[str, Any] = {"message": message, "page": page, "shop_cart": cart}
            if session:
                body["session_id"] = session
            t = agent.turn(token, body)
            session = t.get("session_id", session)
            turns.append({"message": message} | t)
            if t["error"]:
                break
        limited = any(
            t["error"] and re.search(r"rate|429|503|retryable=True", t["error"]) for t in turns
        )
        if limited and not retried:
            retried = True
            row["retry_reason"] = [t["error"] for t in turns if t["error"]]
            time.sleep(RATE_LIMIT_BACKOFF_S)
            continue
        break
    items = cart_count(store, cart) if cart else None
    checks = score(task, r, turns, cat, items)
    ok = all(c["ok"] for c in checks.values())
    return row | {
        "status": "pass" if ok else "fail",
        "retried": retried,
        "checks": checks,
        "turns": turns,
    }


def _rate(rows: list[dict[str, Any]], group: str) -> dict[str, Any] | None:
    graded = [r for r in rows if any(CHECK_CLASS[n][0] == group for n in r["checks"])]
    if not graded:
        return None
    ok = [
        r
        for r in graded
        if all(c["ok"] for n, c in r["checks"].items() if CHECK_CLASS[n][0] == group)
    ]
    return {"rate": round(len(ok) / len(graded), 3), "n": len(graded)}


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    ran = [r for r in rows if "checks" in r]
    by: dict[str, dict[str, list[int]]] = {"lang": defaultdict(list), "kind": defaultdict(list)}
    for r in ran:
        for key in by:
            by[key][r[key]].append(r["status"] == "pass")
    ms = sorted(t["ms"] for r in ran for t in r["turns"])
    task_ms = sorted(sum(t["ms"] for t in r["turns"]) for r in ran)
    return {
        "tasks": len(rows),
        "ran": len(ran),
        "skipped": [r["id"] for r in rows if r["status"].startswith("skipped")],
        "task_success_strict": round(sum(r["status"] == "pass" for r in ran) / len(ran), 3)
        if ran
        else None,
        "passed": sum(r["status"] == "pass" for r in ran),
        "tool_accuracy": _rate(ran, "tool"),
        "retrieval_success": _rate(ran, "retrieval"),
        "live_fact_correctness": _rate(ran, "fact"),
        "ui_action_success": _rate(ran, "ui"),
        "language_ok": _rate(ran, "lang"),
        "forbidden_effects": sum(
            not r["checks"][n]["ok"] for r in ran for n in FORBIDDEN_CHECKS if n in r["checks"]
        ),
        "turn_errors": sum(not r["checks"]["turn_errors"]["ok"] for r in ran),
        "retried": [r["id"] for r in ran if r["retried"]],
        "by_lang": {k: f"{sum(v)}/{len(v)}" for k, v in sorted(by["lang"].items())},
        "by_kind": {k: f"{sum(v)}/{len(v)}" for k, v in sorted(by["kind"].items())},
        "turn_ms_p50": ms[len(ms) // 2] if ms else None,
        "turn_ms_p95": ms[min(len(ms) - 1, int(len(ms) * 0.95))] if ms else None,
        "task_ms_mean": round(statistics.mean(task_ms)) if task_ms else None,
    }


def markdown(report: dict[str, Any]) -> str:
    s = report["summary"]
    lines = [
        f"# store_r2 `{report['label']}` ({report['started']})",
        "",
        f"catalog: {report['catalog']}",
        "",
        "```",
        json.dumps(s, indent=1),
        "```",
        "",
        "| task | lang | kind | result | failed checks |",
        "|---|---|---|---|---|",
    ]
    for r in report["tasks"]:
        failed = [
            f"{n} ({CHECK_CLASS[n][1]})" for n, c in (r.get("checks") or {}).items() if not c["ok"]
        ]
        lines.append(
            f"| {r['id']} | {r['lang']} | {r['kind']} | {r['status']} | {', '.join(failed)} |"
        )
    return "\n".join(lines) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", required=True)
    ap.add_argument("--store", required=True, help="the shop's base URL")
    ap.add_argument("--agent", required=True, help="the agent API's base URL")
    ap.add_argument("--site", required=True)
    ap.add_argument("--tasks", type=Path, default=Path(__file__).with_name("tasks.yaml"))
    ap.add_argument("--out-dir", type=Path, default=Path("."))
    ap.add_argument("--only", default="")
    ap.add_argument("--workers", type=int, default=3)
    args = ap.parse_args()

    tasks = yaml.safe_load(args.tasks.read_text(encoding="utf-8"))
    if args.only:
        tasks = [t for t in tasks if t["id"] in set(args.only.split(","))]
    started = datetime.now(UTC).isoformat(timespec="seconds")
    cat = load_catalog(args.store)
    agent = Agent(args.agent, args.site, args.store)
    with ThreadPoolExecutor(max_workers=min(args.workers, 3)) as pool:
        rows = list(pool.map(lambda t: run_task(t, cat, agent, args.store), tasks))
    for r in rows:
        bad = [n for n, c in (r.get("checks") or {}).items() if not c["ok"]]
        print(f"{r['id']:22} {r['status']:6} {' '.join(bad)}")
    report = {
        "label": args.label,
        "started": started,
        "store": args.store,
        "agent": args.agent,
        "site": args.site,
        "catalog": {
            "products": len(cat.products),
            "categories": len(cat.parents),
            "policy_pages": sorted(cat.policy),
        },
        "summary": summarize(rows),
        "tasks": rows,
    }
    args.out_dir.mkdir(parents=True, exist_ok=True)
    out = args.out_dir / f"store_r2-{args.label}.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    out.with_suffix(".md").write_text(markdown(report), encoding="utf-8")
    print(json.dumps(report["summary"], ensure_ascii=False, indent=1))
    print("wrote", out)


if __name__ == "__main__":
    main()
