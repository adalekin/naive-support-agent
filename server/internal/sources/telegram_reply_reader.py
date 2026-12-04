"""Restricted user-account reader for an installation's single work chat.

This module runs only in the isolated MCP sidecar. It has no arbitrary history, peer,
message-id or download tool. The application supplies an acknowledgment marker, not a
Bot API message id (basic groups have different id spaces for different accounts).
"""

import asyncio
import base64
import io

from telethon import TelegramClient, errors, types, utils

from internal.sources.reply_context import MARKER, MAX_MEDIA_BYTES

SEARCH_LIMIT = 3
SEARCH_ATTEMPTS = 3
LOOKUP_TIMEOUT_SECONDS = 30


class InvalidChain(ValueError):
    pass


class LimitedBuffer(io.BytesIO):
    def write(self, data: bytes) -> int:
        if self.tell() + len(data) > MAX_MEDIA_BYTES:
            raise ValueError("reply media exceeds the size limit")
        return super().write(data)


class TelegramReplyReader:
    def __init__(self, client: TelegramClient, chat_id: int, bot_id: int, bot_username: str) -> None:
        if chat_id >= 0 or bot_id <= 0:
            raise ValueError("a fixed group chat and bot id are required")
        self._client = client
        self._chat_id = chat_id
        self._bot_id = bot_id
        self._bot_username = bot_username
        self._lock = asyncio.Lock()

    def _check(self, message) -> None:
        if not isinstance(message, types.Message) or utils.get_peer_id(message.peer_id) != self._chat_id:
            raise InvalidChain("message is missing or belongs to another peer")

    async def _parent(self, peer, message):
        header = message.reply_to
        if header is None or not header.reply_to_msg_id or header.reply_to_msg_id >= message.id:
            raise InvalidChain("reply is missing or invalid")
        if header.reply_to_peer_id is not None and utils.get_peer_id(header.reply_to_peer_id) != self._chat_id:
            raise InvalidChain("reply points to another peer")
        parent = await self._client.get_messages(peer, ids=header.reply_to_msg_id)
        self._check(parent)
        if parent.id != header.reply_to_msg_id:
            raise InvalidChain("reply id differs")
        return parent

    async def read(self, marker: str, staff_id: int) -> dict:
        if MARKER.fullmatch(marker) is None or staff_id <= 0:
            return {"status": "unavailable"}
        try:
            # Bounds include queueing, connection, indexing retries, and selected media.
            async with asyncio.timeout(LOOKUP_TIMEOUT_SECONDS), self._lock:
                if not self._client.is_connected():
                    await self._client.connect()
                if not await self._client.is_user_authorized():
                    return {"status": "unavailable"}
                # Numeric peer only. Never resolve by title, enumerate dialogs, or search other chats.
                peer = await self._client.get_input_entity(self._chat_id)
                if utils.get_peer_id(peer) != self._chat_id:
                    raise InvalidChain("configured peer differs")
                bot = await self._client.get_input_entity(self._bot_username)
                if utils.get_peer_id(bot) != self._bot_id:
                    raise InvalidChain("configured bot identity differs")
                matches = []
                for attempt in range(SEARCH_ATTEMPTS):
                    candidates = [
                        item
                        async for item in self._client.iter_messages(
                            peer, search=marker, from_user=bot, limit=SEARCH_LIMIT
                        )
                    ]
                    if len(candidates) >= SEARCH_LIMIT:
                        raise InvalidChain("search limit reached")
                    for candidate in candidates:
                        self._check(candidate)
                        if candidate.sender_id != self._bot_id or candidate.fwd_from is not None:
                            raise InvalidChain("acknowledgment is not authored by the configured bot")
                        if candidate.raw_text.splitlines()[-1:] == [marker]:
                            matches.append(candidate)
                    if matches or attempt == SEARCH_ATTEMPTS - 1:
                        break
                    await asyncio.sleep(0.5)
                if len(matches) != 1:
                    raise InvalidChain("acknowledgment is missing or ambiguous")
                trigger = await self._parent(peer, matches[0])
                if trigger.sender_id != staff_id:
                    raise InvalidChain("trigger sender differs")
                if trigger.reply_to is None:
                    return {"status": "no_reply"}
                original = await self._parent(peer, trigger)
                # An album cannot be reconstructed safely by guessing adjacent account-local ids.
                if original.grouped_id is not None:
                    return {"status": "ok", "text": original.raw_text, "unread_media": True}
                return await self._context(original)
        except (InvalidChain, errors.RPCError, OSError, TimeoutError, ValueError):
            # No source text/credentials/ordinary history or exception details in logs or storage.
            return {"status": "unavailable"}

    async def _context(self, original) -> dict:
        result = {"status": "ok", "text": original.raw_text, "media": []}
        if original.media is None or isinstance(original.media, types.MessageMediaWebPage):
            return result
        if not isinstance(original.media, (types.MessageMediaPhoto, types.MessageMediaDocument)):
            result["unread_media"] = True
            return result
        file = original.file
        if file is None or file.size is None or file.size > MAX_MEDIA_BYTES:
            result["unread_media"] = True
            return result
        try:
            buffer = LimitedBuffer()
            await self._client.download_media(original, file=buffer)
            content = buffer.getvalue()
            if not content:
                raise ValueError("empty media")
        except (errors.RPCError, OSError, ValueError):
            result["unread_media"] = True
            return result
        result["media"].append(
            {
                "kind": "photo" if original.photo else "document",
                "mime_type": file.mime_type,
                "name": file.name,
                "data": base64.b64encode(content).decode(),
            }
        )
        return result
