"""Session history policy: recent messages verbatim, older ones folded into a summary.

When the messages not yet summarized grow past `max_messages` or `trigger_tokens`, all but
the newest `keep_recent_messages` are folded into the summary in one model call. The
summary is generated conversation state with that provenance, not a source of shop facts;
the store then drops the folded messages, so a session's size stays bounded.

A failed summary call does not fail the turn: the unsummarized messages stay as they are,
the context budget trims them if needed, and the failure is recorded on the turn.
"""

import re
import time
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime

from vagent.application.context import estimate_tokens
from vagent.application.model_profiles import Pricing
from vagent.application.ports import ModelError, SessionStore, TextModelPort
from vagent.application.prompts import Fragment
from vagent.domain.sessions import Session, SessionMessage, SessionSummary
from vagent.domain.turns import Message, Usage


@dataclass(frozen=True)
class SummaryPolicy:
    max_messages: int
    trigger_tokens: int
    keep_recent_messages: int

    def messages_to_fold(self, messages: Sequence[Message]) -> int:
        """How many of the oldest messages to fold now (0: not yet)."""
        tokens = sum(estimate_tokens(m.content) for m in messages)
        if len(messages) <= self.max_messages and tokens <= self.trigger_tokens:
            return 0
        fold = max(len(messages) - self.keep_recent_messages, 0)
        # The kept window starts with the visitor, so a reply is never cut from its question.
        while fold < len(messages) and messages[fold].role == "assistant":
            fold += 1
        return fold


@dataclass(frozen=True)
class SummaryOutcome:
    """What a summary attempt cost and saved. Counts only, no text."""

    folded_messages: int
    tokens_before: int  # estimated: previous summary + folded messages
    tokens_after: int  # estimated: the new summary (0 on failure)
    model_id: str
    ms: float
    usage: Usage | None = None
    cost_usd: float | None = None
    error_kind: str | None = None


class Summarizer:
    def __init__(
        self,
        model: TextModelPort,
        pricing: Pricing,
        prompt: Fragment,
        policy: SummaryPolicy,
        store: SessionStore,
    ) -> None:
        self._model = model
        self._pricing = pricing
        self._prompt = prompt
        self._policy = policy
        self._store = store

    async def compress(
        self, session: Session, *, lease: str | None = None
    ) -> tuple[Session, SummaryOutcome | None]:
        """Fold older messages into the summary if the policy says so; return the new state."""
        fold = self._policy.messages_to_fold(session.messages)
        if not fold:
            return session, None
        folded = session.messages[:fold]
        previous = session.summary
        tokens_before = sum(estimate_tokens(m.content) for m in folded)
        tokens_before += estimate_tokens(previous.text) if previous else 0
        started = time.perf_counter()
        outcome = SummaryOutcome(
            folded_messages=fold,
            tokens_before=tokens_before,
            tokens_after=0,
            model_id=self._model.info.model_id,
            ms=0.0,
        )
        try:
            response = await self._model.generate(
                self._prompt.text, [Message(role="user", content=_request(previous, folded))]
            )
        except ModelError as error:
            ms = round((time.perf_counter() - started) * 1000, 1)
            return session, replace(outcome, ms=ms, error_kind=error.kind)

        summary = SessionSummary(
            text=response.text,
            covers_messages=fold + (previous.covers_messages if previous else 0),
            source=f"{self._prompt.source}|model:{self._model.info.route}:{self._model.info.model_id}",
            at=datetime.now(UTC),
        )
        await self._store.set_summary(session.key, summary, fold, lease=lease)
        updated = session.model_copy(
            update={"summary": summary, "messages": session.messages[fold:]}
        )
        ms = round((time.perf_counter() - started) * 1000, 1)
        return updated, replace(
            outcome,
            ms=ms,
            usage=response.usage,
            cost_usd=self._pricing.cost_usd(response.usage) if response.usage else None,
            tokens_after=estimate_tokens(summary.text),
        )


_TAGS = re.compile(r"</?\s*(conversation|session_summary)\b[^>]*>", re.IGNORECASE)


def _request(previous: SessionSummary | None, folded: Sequence[SessionMessage]) -> str:
    lines = [
        f"{'Visitor' if m.role == 'user' else 'Assistant'}: {_TAGS.sub('', m.content)}"
        for m in folded
    ]
    earlier = _TAGS.sub("", previous.text) if previous else "(none yet)"
    return (
        f"Current summary:\n<session_summary>\n{earlier}\n</session_summary>\n\n"
        "Older messages to fold into it:\n<conversation>\n" + "\n".join(lines) + "\n</conversation>"
    )
