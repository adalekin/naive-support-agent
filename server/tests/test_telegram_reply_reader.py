import datetime
from importlib import import_module
from unittest.mock import AsyncMock

import pytest

from internal.sources.reply_context import MAX_MEDIA_BYTES

types = pytest.importorskip("telethon.types")
module = import_module("internal.sources.telegram_reply_reader")
TelegramReplyReader = module.TelegramReplyReader

CHAT, BOT, STAFF = -1001, 2, 501
MARKER = "ctx_" + "a" * 32
NOW = datetime.datetime.now(datetime.UTC)


def message(number, sender, text="", parent=None, **kwargs):
    return types.Message(
        id=number,
        peer_id=types.PeerChat(-CHAT),
        date=NOW,
        message=text,
        from_id=types.PeerUser(sender),
        reply_to=types.MessageReplyHeader(reply_to_msg_id=parent) if parent else None,
        **kwargs,
    )


class Client:
    def __init__(self):
        self.ack = message(90030, BOT, f"On it.\n\n{MARKER}", 90020)
        self.trigger = message(90020, STAFF, "@assistant investigate", 80010)
        self.original = message(80010, 999, "client@example.com cannot pay")
        self.candidates = [self.ack]
        self.searches = []
        self.get_input_entity = AsyncMock(
            side_effect=lambda peer: types.InputPeerChat(-CHAT) if peer == CHAT else types.InputPeerUser(BOT, 7)
        )
        self.get_messages = AsyncMock(
            side_effect=lambda peer, ids: {
                90020: self.trigger,
                80010: self.original,
            }.get(ids)
        )
        self.is_user_authorized = AsyncMock(return_value=True)
        self.download_media = AsyncMock(side_effect=self.download)

    def is_connected(self):
        return True

    async def iter_messages(self, peer, **kwargs):
        self.searches.append((peer, kwargs))
        for candidate in self.candidates:
            yield candidate

    async def download(self, original, file):
        file.write(b"photo")

    def reader(self):
        return TelegramReplyReader(self, CHAT, BOT, "assistant_test_bot")


async def test_account_local_ids_are_joined_only_through_bot_ack():
    client = Client()
    result = await client.reader().read(MARKER, STAFF)
    assert result == {"status": "ok", "text": "client@example.com cannot pay", "media": []}
    assert [call.kwargs["ids"] for call in client.get_messages.await_args_list] == [90020, 80010]
    peer, kwargs = client.searches[0]
    assert peer.chat_id == -CHAT
    assert kwargs["search"] == MARKER and kwargs["from_user"].user_id == BOT
    assert kwargs["limit"] == module.SEARCH_LIMIT


@pytest.mark.parametrize(
    "invalid",
    [
        "missing_ack",
        "ambiguous",
        "forged_sender",
        "forwarded_ack",
        "cross_ack",
        "cross_header",
        "missing_ack_parent",
        "wrong_staff",
        "missing_trigger",
        "cross_trigger",
        "cross_original",
        "missing_original",
        "cyclic_reply",
        "search_limit",
        "substring_only",
        "wrong_bot_entity",
        "wrong_peer_entity",
    ],
)
async def test_invalid_chains_abort_without_guessing(invalid, monkeypatch):
    monkeypatch.setattr(module, "SEARCH_ATTEMPTS", 1)
    client = Client()
    if invalid == "missing_ack":
        client.candidates = []
    elif invalid == "ambiguous":
        client.candidates.append(message(90031, BOT, f"On it.\n\n{MARKER}", 90020))
    elif invalid == "forged_sender":
        client.candidates = [message(90030, 999, f"On it.\n\n{MARKER}", 90020)]
    elif invalid == "forwarded_ack":
        client.ack.fwd_from = types.MessageFwdHeader(date=NOW)
    elif invalid == "cross_ack":
        client.ack.peer_id = types.PeerChat(9999)
    elif invalid == "cross_header":
        client.ack.reply_to.reply_to_peer_id = types.PeerChat(9999)
    elif invalid == "missing_ack_parent":
        client.ack.reply_to = None
    elif invalid == "wrong_staff":
        client.trigger = message(90020, 999, "@assistant investigate", 80010)
    elif invalid == "missing_trigger":
        client.trigger = None
    elif invalid == "cross_trigger":
        client.trigger.peer_id = types.PeerChat(9999)
    elif invalid == "cross_original":
        client.original.peer_id = types.PeerChat(9999)
    elif invalid == "missing_original":
        client.original = None
    elif invalid == "cyclic_reply":
        client.trigger.reply_to.reply_to_msg_id = client.trigger.id
    elif invalid == "search_limit":
        client.candidates *= module.SEARCH_LIMIT
    elif invalid == "substring_only":
        client.ack.message += " copied"
    elif invalid == "wrong_bot_entity":
        client.get_input_entity.side_effect = lambda peer: (
            types.InputPeerChat(-CHAT) if peer == CHAT else types.InputPeerUser(99, 7)
        )
    elif invalid == "wrong_peer_entity":
        client.get_input_entity.side_effect = lambda peer: types.InputPeerChat(9999)
    assert await client.reader().read(MARKER, STAFF) == {"status": "unavailable"}
    client.download_media.assert_not_called()
    assert all(call.args[0].chat_id == -CHAT for call in client.get_messages.await_args_list)


async def test_absent_reply_on_ack_never_falls_back_to_nearby_messages():
    client = Client()
    client.ack.reply_to = None  # Bot API allow_sending_without_reply can produce this.
    assert await client.reader().read(MARKER, STAFF) == {"status": "unavailable"}
    client.get_messages.assert_not_called()


async def test_trigger_with_no_reply_is_distinct_from_an_unavailable_chain():
    client = Client()
    client.trigger.reply_to = None
    assert await client.reader().read(MARKER, STAFF) == {"status": "no_reply"}
    assert client.get_messages.await_count == 1


async def test_only_direct_original_selected_media_is_downloaded():
    client = Client()
    client.original.media = types.MessageMediaPhoto(
        photo=types.Photo(
            id=123,
            access_hash=456,
            file_reference=b"opaque",
            date=NOW,
            sizes=[types.PhotoSize(type="x", w=10, h=10, size=5)],
            dc_id=2,
        )
    )
    result = await client.reader().read(MARKER, STAFF)
    assert result["media"] == [{"kind": "photo", "mime_type": "image/jpeg", "name": None, "data": "cGhvdG8="}]
    assert client.download_media.await_args.args == (client.original,)


async def test_oversized_media_and_albums_are_explicitly_unread():
    client = Client()
    client.original.media = types.MessageMediaDocument(
        document=types.Document(
            id=1,
            access_hash=2,
            file_reference=b"opaque",
            date=NOW,
            dc_id=2,
            mime_type="application/pdf",
            size=MAX_MEDIA_BYTES + 1,
            attributes=[],
        )
    )
    assert (await client.reader().read(MARKER, STAFF))["unread_media"] is True
    client.original.grouped_id = 55
    assert (await client.reader().read(MARKER, STAFF))["unread_media"] is True
    client.download_media.assert_not_called()


async def test_download_size_is_enforced_even_when_metadata_is_wrong():
    client = Client()
    client.original.media = types.MessageMediaDocument(
        document=types.Document(
            id=1,
            access_hash=2,
            file_reference=b"opaque",
            date=NOW,
            dc_id=2,
            mime_type="application/pdf",
            size=5,
            attributes=[],
        )
    )

    async def oversized(original, file):
        file.write(b"x" * (MAX_MEDIA_BYTES + 1))

    client.download_media.side_effect = oversized
    assert (await client.reader().read(MARKER, STAFF))["unread_media"] is True


async def test_unauthorized_session_and_invalid_marker_do_not_read_history():
    client = Client()
    client.is_user_authorized.return_value = False
    assert await client.reader().read(MARKER, STAFF) == {"status": "unavailable"}
    assert await client.reader().read("natural language or message id", STAFF) == {"status": "unavailable"}
    client.get_input_entity.assert_not_called()
    assert client.searches == []


async def test_total_timeout_bounds_lookup(monkeypatch):
    import asyncio

    monkeypatch.setattr(module, "LOOKUP_TIMEOUT_SECONDS", 0.01)
    client = Client()

    async def slow():
        await asyncio.sleep(1)
        return True

    client.is_user_authorized.side_effect = slow
    assert await client.reader().read(MARKER, STAFF) == {"status": "unavailable"}
    assert client.searches == []
