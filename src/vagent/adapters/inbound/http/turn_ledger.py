"""Which client turns this process has seen: the widget's own id for a message, so a message
sent again (a retry, a fallback to the other transport, a second tab) is never run twice.

The widget names each message with a `client_turn_id` and keeps it across retries. Here a
turn is `running` while it runs and `done` (with its result) once it finished; a turn that
failed or was cancelled is forgotten, because the server stored nothing for it and sending
it again is then safe. A `done` turn sent again gets its stored result instead of a new
model call; a `running` one is refused (`turn_in_progress`) and the widget asks again
later. The widget also asks directly (GET /api/v1/turns/by-client/{id}) after a reply broke
off, before it offers to regenerate.

In process memory, like the rate limits and tickets (one worker; D-030): a restart forgets
it. A turn cut by a restart was not stored either, so after a restart "unknown" is true.
Entries are scoped to the visitor that sent them and expire after `ttl_s`.
"""

import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Literal

from vagent.domain.sessions import Scope
from vagent.domain.turns import TurnResult

CLIENT_TURN_ID = r"^[A-Za-z0-9_-]{8,64}$"
State = Literal["running", "done"]


@dataclass
class Entry:
    state: State
    at: float
    turn_id: str | None = None
    session_id: str | None = None
    result: TurnResult | None = None


class TurnLedger:
    def __init__(self, ttl_s: float = 900, max_entries: int = 5000) -> None:
        self._ttl = ttl_s
        self._max = max_entries
        self._entries: OrderedDict[tuple[str, str, str | None, str], Entry] = OrderedDict()

    @staticmethod
    def _key(scope: Scope, client_turn_id: str) -> tuple[str, str, str | None, str]:
        return (scope.tenant_id, scope.site_id, scope.visitor_id, client_turn_id)

    def _prune(self) -> None:
        now = time.monotonic()
        while self._entries:
            key, entry = next(iter(self._entries.items()))
            if now - entry.at < self._ttl and len(self._entries) <= self._max:
                break
            del self._entries[key]

    def get(self, scope: Scope, client_turn_id: str) -> Entry | None:
        self._prune()
        return self._entries.get(self._key(scope, client_turn_id))

    def begin(self, scope: Scope, client_turn_id: str) -> Entry | None:
        """Mark it running, or return the entry that already holds this id."""
        held = self.get(scope, client_turn_id)
        if held is not None:
            return held
        self._entries[self._key(scope, client_turn_id)] = Entry("running", time.monotonic())
        return None

    def started(self, scope: Scope, client_turn_id: str, turn_id: str, session_id: str) -> None:
        entry = self._entries.get(self._key(scope, client_turn_id))
        if entry is not None:
            entry.turn_id, entry.session_id = turn_id, session_id

    def finish(self, scope: Scope, client_turn_id: str, result: TurnResult) -> None:
        key = self._key(scope, client_turn_id)
        self._entries[key] = Entry(
            "done", time.monotonic(), result.turn_id, result.session_id, result
        )
        self._entries.move_to_end(key)

    def forget(self, scope: Scope, client_turn_id: str) -> None:
        self._entries.pop(self._key(scope, client_turn_id), None)

    def forget_visitor(self, scope: Scope) -> None:
        """A deleted visitor's replies must not stay readable until they expire."""
        visitor = self._key(scope, "")[:3]
        for key in [k for k in self._entries if k[:3] == visitor]:
            del self._entries[key]
