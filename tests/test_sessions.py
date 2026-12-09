"""The in-memory session store and the summary policy."""

from datetime import UTC, datetime

import pytest

from vagent.adapters.outbound.session.memory import InMemorySessionStore
from vagent.application.ports import UnknownSession
from vagent.application.sessions import SummaryPolicy
from vagent.config.settings import Settings
from vagent.domain.sessions import Scope, SessionMessage, SessionSummary
from vagent.domain.turns import Message

NOW = datetime.now(UTC)
PERFUME = Scope(tenant_id="demo", site_id="demo-perfume")


def message(role: str, content: str) -> SessionMessage:
    return SessionMessage.model_validate({"role": role, "content": content, "at": NOW})


@pytest.mark.anyio
async def test_sessions_hold_their_own_messages_and_summary() -> None:
    store = InMemorySessionStore(idle_ttl_s=60, max_sessions=10)
    a, b = await store.create(PERFUME), await store.create(PERFUME)

    await store.append(a.key, [message("user", "A1"), message("assistant", "A2")])
    await store.append(b.key, [message("user", "B1")])
    summary = SessionSummary(text="Wants oud.", covers_messages=1, source="test", at=NOW)
    await store.set_summary(a.key, summary, folded=1)

    loaded_a, loaded_b = (
        await store.get(PERFUME, a.session_id),
        await store.get(PERFUME, b.session_id),
    )
    assert loaded_a is not None and loaded_b is not None
    assert [m.content for m in loaded_a.messages] == ["A2"] and loaded_a.summary == summary
    assert [m.content for m in loaded_b.messages] == ["B1"] and loaded_b.summary is None
    assert a.session_id != b.session_id and len(a.session_id) >= 22  # 128 random bits


@pytest.mark.anyio
async def test_memory_is_bounded_by_idle_expiry_and_a_session_cap() -> None:
    now = [0.0]
    store = InMemorySessionStore(idle_ttl_s=60, max_sessions=2, clock=lambda: now[0])
    first = await store.create(PERFUME)
    now[0] = 10
    second = await store.create(PERFUME)
    third = await store.create(PERFUME)  # over the cap: the least recently used goes

    assert await store.get(PERFUME, first.session_id) is None
    assert await store.get(PERFUME, second.session_id) is not None
    now[0] = 71  # second and third idle for more than 60 s
    assert await store.get(PERFUME, third.session_id) is None
    with pytest.raises(UnknownSession):
        await store.append(third.key, [message("user", "late")])


@pytest.mark.parametrize(
    ("roles", "trigger_tokens", "fold"),
    [
        ("ua" * 5, 1000, 0),  # 10 messages, under both limits: nothing to fold yet
        ("ua" * 6, 1000, 6),  # 12 > 10 messages: keep the newest 6
        ("ua" * 3, 5, 0),  # over the token trigger, but nothing older than the kept 6
        ("ua" * 4, 5, 2),  # over the token trigger: fold all but the newest 6
        ("ua" * 6 + "u", 1000, 8),  # the kept window would open with a reply: fold it too
    ],
)
def test_the_summary_policy_folds_older_messages_past_a_threshold(
    roles: str, trigger_tokens: int, fold: int
) -> None:
    policy = SummaryPolicy(max_messages=10, trigger_tokens=trigger_tokens, keep_recent_messages=6)
    messages = [
        Message(role="user" if r == "u" else "assistant", content=f"message {i}")
        for i, r in enumerate(roles)
    ]

    assert policy.messages_to_fold(messages) == fold


def test_by_default_an_ordinary_conversation_is_kept_word_for_word() -> None:
    settings = Settings(_env_file=None)
    context, sessions = settings.context, settings.sessions
    policy = SummaryPolicy(
        context.recent_max_messages, sessions.summary_trigger_tokens, sessions.keep_recent_messages
    )
    turn = [
        Message(role="user", content="ابغى لابتوب للدراسة خفيف وما يزيد عن ٣٥٠٠ ريال"),
        Message(role="assistant", content="عندك خيارين مناسبين للدراسة ضمن ميزانيتك. " * 3),
    ]

    assert policy.messages_to_fold(turn * 12) == 0
    assert policy.messages_to_fold(turn * 13) == 14
    # Messages too long to send are summarized before the budget would cut them unseen.
    assert sessions.summary_trigger_tokens < context.recent_budget_tokens
