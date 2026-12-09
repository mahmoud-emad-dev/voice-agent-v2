"""The model hears what the page did with an action before it writes about it."""

import asyncio

import pytest

from vagent.application.page_answers import CONFIRMED, PageAnswers
from vagent.domain.turns import UIAck

pytestmark = pytest.mark.anyio


def ack(seq: int, status: str, detail: str | None = None) -> UIAck:
    return UIAck.model_validate(
        {"seq": seq, "type": "open_quick_view", "status": status, "detail": detail}
    )


async def test_a_refusal_that_arrives_while_the_model_waits_is_told_with_its_reason() -> None:
    page = PageAnswers("s1")
    waiting = asyncio.create_task(page.outcome([1]))
    await asyncio.sleep(0)
    page.receive("s1", [ack(0, "done")])  # another command: not the answer
    await asyncio.sleep(0)
    assert not waiting.done()
    page.receive("s1", [ack(1, "failed", "another store dialog is open")])
    told = await asyncio.wait_for(waiting, 1)
    assert told.startswith("NOT done") and "another store dialog is open" in told


async def test_every_status_but_done_and_partial_means_it_did_not_happen() -> None:
    for status in ("failed", "rejected"):
        page = PageAnswers("s1")
        page.receive("s1", [ack(0, status)])
        assert (await page.outcome([0])).startswith("NOT done"), status
    for status in ("stale", "cancelled"):  # replaced by something newer: nobody's failure
        page = PageAnswers("s1")
        page.receive("s1", [ack(0, status)])
        assert (await page.outcome([0])).startswith("set aside"), status
    for status, told in (("done", "done"), ("partial", "partly shown")):
        page = PageAnswers("s1")
        page.receive("s1", [ack(0, status)])
        assert (await page.outcome([0])).startswith(told)


async def test_nothing_to_show_is_told_as_its_reason_not_as_a_failure() -> None:
    page = PageAnswers("s1")
    page.receive("s1", [ack(0, "skipped", "the cart is empty")])
    told = await page.outcome([0])
    assert told.startswith("not opened") and "the cart is empty" in told and "NOT done" not in told


async def test_silence_and_another_session_leave_it_unconfirmed_and_are_waited_for_once() -> None:
    page = PageAnswers("s1")
    page.receive("someone-else", [ack(0, "done")])
    assert (await page.outcome([0], wait_s=0.01)).startswith("requested, not confirmed")
    # The same silent client is not waited for again in this turn.
    again = await asyncio.wait_for(page.outcome([1], wait_s=30), 1)
    assert again.startswith("requested, not confirmed")


async def test_what_follows_the_replys_words_is_not_waited_for() -> None:
    assert "open_quick_view" in CONFIRMED and "show_comparison" in CONFIRMED
    assert not CONFIRMED & {"focus_spec", "focus_criterion", "show_products", "navigate"}
