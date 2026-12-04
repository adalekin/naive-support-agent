"""The Bot API can omit the parent of an old reply in a basic group."""

from unittest.mock import AsyncMock

from internal.bot.worker import CaseWorker
from internal.entity import Case, CaseTurn, TurnKind
from internal.privacy.pseudonymizer import LabelMap, Pseudonymizer
from internal.sources.attachments import AttachmentReader
from internal.telegram import TelegramGateway


async def test_missing_bot_api_parent_reaches_model_with_original_photo():
    # The reader uses the marker, never the bot's account-local trigger number.
    marker = "ctx_" + "a" * 32
    original = {
        "status": "ok",
        "text": "client@example.com cannot pay",
        "media": [{"kind": "photo", "mime_type": "image/jpeg", "data": "cGhvdG8=", "name": None}],
    }
    source = AsyncMock()
    source.read.return_value = original
    worker = object.__new__(CaseWorker)
    worker._reader = AttachmentReader(TelegramGateway("1234:test-token", None))
    worker._reply_reader = source
    turn = CaseTurn(
        kind=TurnKind.REQUEST,
        payload={
            "staff_account": "staff",
            "staff_telegram_id": 501,
            "chat_id": -1001,
            "message_id": 265,
            "text": "@assistant investigate",
            "forwarded": False,
            "attachments": [],
            "quoted": None,
            "reply_context_marker": marker,
        },
    )
    request = await worker._request_input(turn, Case(private=False), Pseudonymizer(frozenset(), LabelMap()))
    assert "<<email_1>> cannot pay" in str(request.content)
    assert "client@example.com" not in str(request.content)
    assert any(block["type"] == "image" and block["source"]["data"] == "cGhvdG8=" for block in request.content)
    source.read.assert_awaited_once_with(-1001, marker, 501)
    # Remote identifiers/bytes must not be mistaken for reusable Bot API file_id values.
    assert request.attachments == {}
