"""Visitor memory: what is stored, and what of it reaches the model.

Two decisions live here, both deterministic:
- writing (VisitorMemory.remember, called by the remember_preference tool): a preference is
  explicit only when the quote the model gives is found in the visitor's message of this
  turn and the value is found in the quote (a budget by its digits); otherwise it is
  inferred, stored only if the policy allows inferred memory;
- reading (select): the stored preferences that may reach the model on a turn. Explicit ones,
  and inferred ones at or above the confidence floor; newest first, a few at most.
The database holds what was remembered; the model gets only this selection, as a fenced
data section with its provenance (application/context.py).
"""

import re
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

from vagent.application.ports import PreferenceStore
from vagent.domain.memory import Preference, PreferenceKey
from vagent.domain.sessions import Scope


@dataclass(frozen=True)
class MemoryPolicy:
    store_inferred: bool = False
    min_confidence_to_use: float = 0.8
    retention_days: int = 30
    inferred_days: int = 7
    max_in_context: int = 8


def select(preferences: Sequence[Preference], policy: MemoryPolicy) -> list[Preference]:
    """The preferences that may reach the model, newest first."""
    usable = [
        p
        for p in preferences
        if p.kind == "explicit" or p.confidence >= policy.min_confidence_to_use
    ]
    usable.sort(key=lambda p: p.updated_at, reverse=True)
    return usable[: policy.max_in_context]


def render(preferences: Sequence[Preference]) -> str:
    """One line per preference, with how much it can be trusted."""
    lines = []
    for p in preferences:
        said = p.updated_at.date().isoformat()
        origin = (
            f"the visitor said so ({said})"
            if p.kind == "explicit"
            else f"inferred, not stated (confidence {p.confidence:.2f}, {said})"
        )
        lines.append(f"- {p.key}: {p.value} [{origin}]")
    return "\n".join(lines)


Outcome = Literal["remembered", "kept_explicit", "not_stored"]


@dataclass(frozen=True)
class Remembered:
    status: Outcome
    kind: Literal["explicit", "inferred"]


_SPACE = re.compile(r"\s+")


_DIGITS = re.compile(r"\d+")


def _normal(text: str) -> str:
    # Case, width and spacing do not change what was said; diacritics (tashkeel) neither;
    # Arabic-Indic digits are the same numbers as ASCII ones.
    text = unicodedata.normalize("NFKC", text).casefold()
    text = "".join(
        str(unicodedata.decimal(c)) if c.isdecimal() else c
        for c in text
        if unicodedata.category(c) != "Mn"
    )
    return _SPACE.sub(" ", text).strip()


def stated_in(quote: str, message: str) -> bool:
    """Whether the visitor's message really contains the quote (at least 3 characters)."""
    quote = _normal(quote)
    return len(quote) >= 3 and quote in _normal(message)


def value_in(key: PreferenceKey, value: str, quote: str) -> bool:
    """Whether the quote states this value: the value's words appear in it, or for a budget
    its numbers ("under 3000" from "no more than 3000 please")."""
    value, quote = _normal(value), _normal(quote)
    if key == "budget":
        numbers = _DIGITS.findall(value)
        return bool(numbers) and all(n in _DIGITS.findall(quote) for n in numbers)
    return bool(value) and value in quote


@dataclass(frozen=True)
class VisitorMemory:
    """One visitor's memory for one turn: the store, the scope, the turn's own message."""

    store: PreferenceStore
    scope: Scope
    policy: MemoryPolicy
    session_id: str
    message: str
    clock: Callable[[], datetime] = lambda: datetime.now(UTC)

    async def remember(
        self, key: PreferenceKey, value: str, quote: str, confidence: float
    ) -> Remembered:
        # Stated by the visitor: the quote is theirs and it says this value. A real quote with
        # another value ("I like" stored as brand=Samsung) is the model's inference.
        explicit = stated_in(quote, self.message) and value_in(key, value, quote)
        if not explicit and not self.policy.store_inferred:
            return Remembered("not_stored", "inferred")
        now = self.clock()
        days = self.policy.retention_days if explicit else self.policy.inferred_days
        preference = Preference(
            key=key,
            value=value.strip(),
            kind="explicit" if explicit else "inferred",
            confidence=1.0 if explicit else confidence,
            session_id=self.session_id,
            updated_at=now,
            expires_at=now + timedelta(days=days),
        )
        stored = await self.store.put(self.scope, preference)
        return Remembered("remembered" if stored else "kept_explicit", preference.kind)

    async def forget(self, key: PreferenceKey) -> bool:
        return await self.store.forget(self.scope, key)
