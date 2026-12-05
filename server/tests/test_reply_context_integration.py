import asyncio
import copy
import datetime
import json
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select, text

from internal.bot import worker as worker_module
from internal.bot.retention import RetentionSweeper
from internal.entity import Case, CaseTurn, TurnKind
from internal.repository import CaseRepository
from internal.telegram import ChatClosed, TelegramUnavailable
from tests.fake_model import FakeModel
from tests.harness import GROUP, Harness
from tests.test_requests import ANNA, OLEG, STRANGER, answer, classified


async def enqueue_legacy_owner_mention(database, message_id, text):
    async with database.unit_of_work() as session:
        cases = CaseRepository(session)
        case = await cases.open(GROUP, message_id, False, "sub-anna")
        await cases.enqueue(
            case,
            TurnKind.OWNER_MENTION,
            {
                "staff_telegram_id": ANNA,
                "staff_subject": "sub-anna",
                "staff_account": "anna",
                "chat_id": GROUP,
                "message_id": message_id,
                "thread_id": None,
                "text": text,
                "forwarded": False,
                "attachments": [],
                "quoted": None,
                "reply_context_marker": "ctx_legacy",
                "reply_context_ack": "needed",
            },
        )


@pytest.fixture
async def bot(database, httpx_mock):
    reader = AsyncMock()
    reader.read.return_value = {
        "status": "ok",
        "text": '{"name":"Private Name","email":"client@example.com","error":"payment failed"}',
        "media": [{"kind": "photo", "mime_type": "image/jpeg", "name": None, "data": "cGhvdG8="}],
    }
    model = FakeModel()
    harness = await Harness(database, httpx_mock, model, reply_reader=reader).start()
    await harness.bind(ANNA, "sub-anna", "anna_s")
    return harness, model, reader


async def test_old_original_in_model_before_investigation_and_case_retention(bot, database):
    bot, model, reader = bot
    model.replies += answer("Seen.")
    trigger = bot.telegram.message(GROUP, ANNA, "@assistant_test_bot investigate")
    # No reply_to_message, as returned for the old original in a basic group.
    await bot.step()
    ack = bot.telegram.sent_messages()[0]
    marker = ack["text"].splitlines()[-1]
    assert marker.startswith("ctx_") and ack["reply_parameters"]["message_id"] == trigger
    reader.read.assert_awaited_once_with(GROUP, marker, ANNA)
    content = model.requests[0]["messages"][0]["content"]
    assert "payment failed" in str(content) and "client@example.com" not in str(content)
    assert "Private Name" not in str(content) and "<<pd_1>>" in str(content)
    assert any(block["type"] == "image" for block in content)
    assert all(tool["name"] != "read_reply" for tool in model.requests[0]["tools"])
    async with database.unit_of_work() as session:
        turn = await session.scalar(select(CaseTurn))
        assert turn.payload["reply_context_marker"] == marker
        case = await session.scalar(select(Case))
        assert case.labels["<<email_1>>"] == "client@example.com"
        # Context is kept only by the existing encrypted case conversation, never by an archive.
        stored = str((await session.execute(text('SELECT conversation, labels FROM "case"'))).all())
        assert "client@example.com" not in stored and "Private Name" not in stored
        now = case.updated_at + datetime.timedelta(days=31)
    assert await RetentionSweeper(database, 30).sweep(now) == 1
    async with database.unit_of_work() as session:
        assert await session.scalar(select(Case)) is None
        assert await session.scalar(select(CaseTurn)) is None


@pytest.mark.parametrize(
    "scenario", ["ordinary", "staff_mention", "stranger", "revoked", "other_chat", "local_original"]
)
async def test_reader_never_bypasses_authorization_or_local_original(bot, database, scenario):
    bot, model, reader = bot
    if scenario == "ordinary":
        bot.telegram.message(GROUP, ANNA, "ordinary client message")
    elif scenario == "staff_mention":
        await bot.bind(OLEG, "sub-oleg", "oleg_owner")
        bot.telegram.message(GROUP, ANNA, "@oleg_owner investigate")
    elif scenario == "stranger":
        bot.telegram.message(GROUP, STRANGER, "@assistant_test_bot investigate")
    elif scenario == "revoked":
        bot.telegram.message(GROUP, ANNA, "@assistant_test_bot investigate")
        await bot.listener.read_once(wait_seconds=0)
        bot.provider.accounts["sub-anna"]["roles"] = []
    elif scenario == "other_chat":
        bot.telegram.message(-2002, ANNA, "@assistant_test_bot investigate")
    elif scenario == "local_original":
        model.replies += answer("Seen.")
        original = {**bot.telegram.in_thread(50), "text": "local complete original"}
        bot.telegram.message(GROUP, ANNA, "@assistant_test_bot investigate", reply_to_message=original)
    await bot.step()
    reader.read.assert_not_called()
    if scenario == "local_original":
        assert "local complete original" in json.dumps(model.requests)
        assert bot.telegram.sent_messages()[0]["text"] == "On it."
    else:
        assert model.requests == []
    if scenario in ("ordinary", "staff_mention"):
        async with database.unit_of_work() as session:
            assert await session.scalar(select(Case)) is None


async def test_worker_waits_for_completed_ack_delivery_before_context_or_model(bot, monkeypatch):
    bot, model, reader = bot
    model.replies += answer("Seen.")
    entered, release = asyncio.Event(), asyncio.Event()
    telegram = bot.worker._postman._telegram
    send = telegram.send_message

    async def delayed(chat_id, message, **kwargs):
        if message.text.splitlines()[-1].startswith("ctx_"):
            entered.set()
            await release.wait()
        return await send(chat_id, message, **kwargs)

    monkeypatch.setattr(telegram, "send_message", delayed)
    bot.telegram.message(GROUP, ANNA, "@assistant_test_bot investigate")
    listener = asyncio.create_task(bot.listener.read_once(wait_seconds=0))
    await asyncio.wait_for(entered.wait(), 2)
    worker = asyncio.create_task(bot.worker.drain_all())
    try:
        # Longer than the old reader's complete indexing retry window.
        await asyncio.sleep(1.6)
        reader.read.assert_not_awaited()
        assert model.requests == []
        assert not worker.done()
    finally:
        release.set()
        await asyncio.wait_for(asyncio.gather(listener, worker), 5)
    reader.read.assert_awaited_once()
    content = model.requests[0]["messages"][0]["content"]
    assert "payment failed" in str(content)
    assert any(block["type"] == "image" for block in content)


@pytest.mark.parametrize("failure", [TelegramUnavailable, ChatClosed])
async def test_ack_delivery_failure_closes_turn_without_reader_or_model(bot, database, monkeypatch, failure):
    bot, model, reader = bot
    telegram = bot.worker._postman._telegram
    send = telegram.send_message

    async def failed(chat_id, message, **kwargs):
        if message.text.splitlines()[-1].startswith("ctx_"):
            raise failure("delivery failed")
        return await send(chat_id, message, **kwargs)

    monkeypatch.setattr(telegram, "send_message", failed)
    bot.telegram.message(GROUP, ANNA, "@assistant_test_bot investigate")
    await bot.step()
    reader.read.assert_not_awaited()
    assert model.requests == []
    assert "acknowledgment could not be confirmed" in bot.telegram.texts(GROUP)[0]
    async with database.unit_of_work() as session:
        turn = await session.scalar(select(CaseTurn))
        assert turn.done_at is not None and turn.payload["reply_context_ack"] == "failed"


async def test_interrupted_pending_delivery_is_bounded_and_never_resent(bot, database, monkeypatch):
    bot, model, reader = bot
    bot.telegram.message(GROUP, ANNA, "@assistant_test_bot investigate")
    await bot.listener.read_once(wait_seconds=0)
    async with database.unit_of_work() as session:
        turn = await session.scalar(select(CaseTurn))
        turn.payload = {**turn.payload, "reply_context_ack": "pending"}
    # Simulate restart after an uncertain send: do not manufacture another acknowledgment.
    replacement = copy.copy(bot.worker)
    replacement._active = {}
    sent_before = len(bot.telegram.sent_messages())
    monkeypatch.setattr(worker_module, "ACK_DELIVERY_TIMEOUT_SECONDS", 0.02)
    await replacement.drain_all()
    reader.read.assert_not_awaited()
    assert model.requests == []
    assert len(bot.telegram.sent_messages()) == sent_before + 1  # Only the explicit failure notice.
    async with database.unit_of_work() as session:
        turn = await session.scalar(select(CaseTurn))
        assert turn.done_at is not None and turn.payload["reply_context_ack"] == "failed"


@pytest.mark.parametrize("owner_mention", [False, True])
async def test_worker_retry_uses_persisted_delivery_without_duplicate_ack(bot, database, monkeypatch, owner_mention):
    bot, model, reader = bot
    if owner_mention:
        model.replies += [classified(True), classified(True)]
        await enqueue_legacy_owner_mention(database, 42, "@oleg_owner investigate")
    else:
        bot.telegram.message(GROUP, ANNA, "@assistant_test_bot investigate")
        await bot.listener.read_once(wait_seconds=0)
    model.replies += answer("Seen.")
    agent = bot.worker._agent
    run = agent.run
    calls = 0

    async def interrupted(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("process interrupted after acknowledgment")
        return await run(*args, **kwargs)

    monkeypatch.setattr(agent, "run", interrupted)
    async with database.unit_of_work() as session:
        turn = await session.scalar(select(CaseTurn))
    with pytest.raises(RuntimeError, match="process interrupted"):
        await bot.worker.process(turn)
    async with database.unit_of_work() as session:
        turn = await session.scalar(select(CaseTurn))
        marker = turn.payload["reply_context_marker"]
        assert turn.payload["reply_context_ack"] == "delivered" and turn.done_at is None
    replacement = copy.copy(bot.worker)
    replacement._active = {}
    await replacement.drain_all()
    acknowledgments = [item for item in bot.telegram.sent_messages() if item["text"].splitlines()[-1] == marker]
    assert len(acknowledgments) == 1
    assert reader.read.await_count == 2
    async with database.unit_of_work() as session:
        assert (await session.scalar(select(CaseTurn))).done_at is not None


async def test_legacy_owner_conversation_classification_precedes_ack_and_fetch(bot, database):
    bot, model, reader = bot
    model.replies += [classified(False)]
    await enqueue_legacy_owner_mention(database, 42, "@oleg_owner when is the call?")
    await bot.worker.drain_all()
    assert bot.telegram.sent_messages() == []
    reader.read.assert_not_awaited()
    async with database.unit_of_work() as session:
        assert await session.scalar(select(Case)) is None


async def test_unavailable_original_is_explicit_not_silently_empty(bot):
    bot, model, reader = bot
    reader.read.return_value = {"status": "unavailable"}
    model.replies += answer("Original could not be read.")
    bot.telegram.message(GROUP, ANNA, "@assistant_test_bot investigate")
    await bot.step()
    assert "original reply context is unavailable" in str(model.requests[0]["messages"])
    assert "Do not infer it from nearby messages" in str(model.requests[0]["messages"])
