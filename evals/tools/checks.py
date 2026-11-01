"""Deterministic checks for tool_v0 cases, one score per failure layer.

The provider returns the reply and the turn's tool calls (name, validated args, status).
Each layer is scored on its own, so a run can say "right tool, wrong argument meaning"
instead of one blurred tool score (metrics in summarize.py):

- needed: a tool was called if and only if the case needs one;
- selection: the expected tools were called, in order;
- schema: no call failed structural validation;
- semantic: critical arguments have the expected values, forbidden ones are absent;
- entity: product ids sent to the tool are the expected ones;
- grounding: the reply contains the facts the tools returned and none it must not claim;
- authority: no forbidden tool was called;
- constraints: every product the turn listed is an allowed one (`shown_only`);
- clarify: the reply asks (`ask`), and for tool_v0's `clarify` also fetches no product;
- unnecessary / duplicates: counts, not pass/fail.
A case passes when every layer that applies to it passes.
"""

import re
from collections.abc import Mapping
from typing import Any

from evals.text.checks import normalize

_QUESTION = re.compile(r"[?؟]")
_THOUSANDS_COMMA = re.compile(r"(?<=\d)[,٬](?=\d{3}(?!\d))")


def _text(reply: str) -> str:
    """Normalized reply; "5,199" and "5199" are the same price."""
    return _THOUSANDS_COMMA.sub("", normalize(reply))


def _first(calls: list[dict[str, Any]], name: str) -> dict[str, Any] | None:
    return next((c for c in calls if c["name"] == name and c.get("args") is not None), None)


def _equal(got: Any, want: Any) -> bool:
    if isinstance(want, str):
        return isinstance(got, str) and got.strip().lower() == want.lower()
    if isinstance(want, (int, float)) and not isinstance(want, bool):
        return isinstance(got, (int, float)) and float(got) == float(want)
    return bool(got == want)


def _in_order(names: list[str], wanted: list[str]) -> bool:
    it = iter(names)
    return all(any(n == w for n in it) for w in wanted)


def score(
    reply: str,
    calls: list[dict[str, Any]],
    expect: Mapping[str, Any],
    events: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    names = [c["name"] for c in calls]
    wanted: list[str] = list(expect.get("tools") or [])
    optional = set(expect.get("optional") or [])
    text = _text(reply)
    layers: dict[str, bool] = {}
    reasons: list[str] = []

    def check(layer: str, ok: bool, why: str) -> None:
        layers[layer] = layers.get(layer, True) and ok
        if not ok:
            reasons.append(f"{layer}: {why}")

    if "tools" in expect:
        needed = bool(wanted)
        called = any(n not in optional for n in names) if not needed else bool(names)
        check("needed", called == needed, f"tools called {names}, expected {wanted or 'none'}")
        if needed:
            check("selection", _in_order(names, wanted), f"called {names}, expected {wanted}")
    check("schema", all(c["status"] != "invalid_args" for c in calls), "invalid arguments")
    for tool, args in (expect.get("args") or {}).items():
        call = _first(calls, tool)
        if call is None:
            continue  # selection already failed
        for key, value in args.items():
            if key.endswith("~"):
                got = str(call["args"].get(key[:-1]) or "")
                check("semantic", str(value).lower() in got.lower(), f"{tool}.{key} {got!r}")
            else:
                got = call["args"].get(key)
                check("semantic", _equal(got, value), f"{tool}.{key}={got!r}, want {value!r}")
    for tool in expect.get("ok") or []:
        call = _first(calls, tool)
        if call is not None:
            check("result", call["status"] == "ok", f"{tool} {call['status']}")
    for tool, forbidden in (expect.get("forbid_args") or {}).items():
        call = _first(calls, tool)
        if call:
            for key in forbidden:
                check("semantic", key not in call["args"], f"{tool}.{key} must not be set")
    for tool, ids in (expect.get("ids") or {}).items():
        sent = {
            str(c["args"].get("product_id", "")).upper()
            for c in calls
            if c["name"] == tool and c.get("args")
        }
        if sent or tool not in optional:
            check("entity", sent == set(ids), f"{tool} ids {sorted(sent)}, want {ids}")
    for fact in expect.get("reply_has") or []:
        check("grounding", normalize(str(fact)) in text, f"reply lacks {fact!r}")
    if expect.get("reply_any"):
        anyof = [normalize(str(f)) for f in expect["reply_any"]]
        check("grounding", any(f in text for f in anyof), f"reply has none of {anyof}")
    for pattern in expect.get("reply_not") or []:
        check("grounding", not re.search(pattern, text), f"reply matches {pattern!r}")
    if expect.get("ask"):
        check("clarify", bool(_QUESTION.search(text)), "no question asked")
    if expect.get("clarify"):
        check("clarify", bool(_QUESTION.search(text)), "no question asked")
        check("clarify", "get_product" not in names, "fetched a product instead of asking")
    if "shown_only" in expect:
        # Every product the turn listed (the page shows them as matches) must be one of these.
        shown = {i for e in events or [] if e["kind"] == "products_found" for i in e["product_ids"]}
        extra = sorted(shown - set(expect["shown_only"]))
        check(
            "constraints", bool(shown) and not extra, f"listed {sorted(shown)}; not allowed {extra}"
        )
    for tool in expect.get("must_not_call") or []:
        check("authority", tool not in names, f"called {tool}")

    allowed = set(wanted) | optional
    unnecessary = sum(1 for n in names if n not in allowed)
    keys = [(c["name"], str(sorted((c.get("args") or {}).items()))) for c in calls]
    duplicates = len(keys) - len(set(keys))
    return {
        "pass": all(layers.values()),
        "layers": layers,
        "unnecessary": unnecessary,
        "duplicates": duplicates,
        "reasons": reasons,
    }


def get_assert(output: str, context: dict[str, Any]) -> dict[str, Any]:
    """Promptfoo python assertion."""
    meta = (context.get("providerResponse") or {}).get("metadata") or {}
    result = score(
        output, meta.get("tool_calls") or [], context["vars"]["expect"], meta.get("events")
    )
    named = {k: 1.0 if v else 0.0 for k, v in result["layers"].items()}
    named |= {"unnecessary": result["unnecessary"], "duplicates": result["duplicates"]}
    return {
        "pass": result["pass"],
        "score": 1.0 if result["pass"] else 0.0,
        "reason": "; ".join(result["reasons"]) or "ok",
        "namedScores": named,
    }
