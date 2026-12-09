"""What the visitor's page did with the actions a typed turn asked for, before the reply is written.

A tool only requests a page action; the browser carries it out or refuses (the shop's own dialog
is open, the page moved). The widget runs these at once and acks them at once, and the tool's
reply to the model carries the outcome, so the model never writes "I've opened it" about
something that did not open. A page that does not answer in time is reported as unconfirmed.
"""

import asyncio
from collections.abc import Collection, Iterable
from dataclasses import dataclass, field

from vagent.domain.turns import UIAck
from vagent.domain.ui_commands import COMPARISON_COMMAND_TYPES, QUICK_VIEW_COMMAND_TYPES

# Actions a reply claims ("I've opened it"). The two focus commands follow the reply's words
# instead, a listing answers through its own ack, and a page load can end the connection.
CONFIRMED = (QUICK_VIEW_COMMAND_TYPES | COMPARISON_COMMAND_TYPES | {"open_cart"}) - {
    "focus_spec",
    "focus_criterion",
}
ANSWER_WAIT_S = 2.5

_HAPPENED = frozenset({"done", "partial"})
_REPLACED = frozenset({"stale", "cancelled"})  # by the visitor or a newer action: no failure


@dataclass
class PageAnswers:
    """One turn's awaited acks, by command number."""

    session_id: str
    _acks: dict[int, UIAck] = field(default_factory=dict)
    _news: asyncio.Event = field(default_factory=asyncio.Event)
    _silent: bool = False  # this client did not answer once: the turn does not wait again

    def receive(self, session_id: str, acks: Iterable[UIAck]) -> None:
        if session_id == self.session_id:
            self._acks.update({a.seq: a for a in acks})
            self._news.set()

    async def outcome(self, asked: Collection[int], wait_s: float = ANSWER_WAIT_S) -> str:
        """What to tell the model about the commands numbered `asked`."""
        try:
            async with asyncio.timeout(0 if self._silent else wait_s):
                while not self._acks.keys() >= set(asked):
                    self._news.clear()
                    await self._news.wait()
        except TimeoutError:
            self._silent = True
        got = [self._acks[seq] for seq in asked if seq in self._acks]
        refused = [a for a in got if a.status in ("failed", "rejected")]
        if refused:
            why = "; ".join(f"{a.type}: {a.detail or a.status}" for a in refused)
            return (
                f"NOT done ({why}): do not say it opened. If they asked to see it, say so "
                "briefly with another way to get there (if the shop's own window is in the "
                "way, they can close it). If they did not, do not mention it: give the answer."
            )
        if skipped := [a for a in got if a.status == "skipped"]:
            why = "; ".join(a.detail or a.type for a in skipped)
            return f"not opened, and not a failure ({why}): say only that reason."
        if any(a.status in _REPLACED for a in got):
            return "set aside for something newer: not a failure, not open. Do not mention it."
        if len(got) < len(set(asked)):
            return (
                "requested, not confirmed: say neither that it opened nor that it failed; "
                "carry on with the answer"
            )
        if any(a.status == "partial" for a in got):
            return "partly shown: claim only what the page context shows"
        return "done: it is on their screen now"
