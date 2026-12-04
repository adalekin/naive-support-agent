"""Private, deterministic context lookup. This tool is never offered to the model.

Only an installation-selected chat and a server-generated acknowledgment marker can be
used. Transport data is decoded before text masking so binary data cannot be corrupted.
"""

import asyncio
import base64
import binascii
import json
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from internal.sources.base import Source, SourceUnavailable

MARKER = re.compile(r"ctx_[0-9a-f]{32}")
MAX_MEDIA_BYTES = 20 * 1024 * 1024
READ_TIMEOUT_SECONDS = 40


class ReplyMedia(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    kind: str
    mime_type: str | None = None
    name: str | None = None
    data: str = Field(max_length=4 * ((MAX_MEDIA_BYTES + 2) // 3))

    def content(self) -> bytes:
        content = base64.b64decode(self.data, validate=True)
        if len(content) > MAX_MEDIA_BYTES:
            raise ValueError("reply media exceeds the size limit")
        return content


class ReplyContext(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    status: Literal["ok", "no_reply", "unavailable"]
    text: str = Field(default="", max_length=16384)
    media: list[ReplyMedia] = Field(default_factory=list, max_length=1)
    unread_media: bool = False


class ReplyContextReader:
    def __init__(self, source: Source, chat_id: int) -> None:
        self._source = source
        self._chat_id = chat_id

    async def read(self, chat_id: int, marker: str, staff_id: int) -> dict:
        if chat_id != self._chat_id or MARKER.fullmatch(marker) is None or staff_id <= 0:
            return {"status": "unavailable"}
        try:
            async with asyncio.timeout(READ_TIMEOUT_SECONDS):
                output = await self._source.call("read_reply", {"marker": marker, "staff_id": staff_id})
            if output.is_error:
                return {"status": "unavailable"}
            context = ReplyContext.model_validate_json(output.text)
            # Validate bytes here too; a malformed/oversized response is never partially used.
            for media in context.media:
                media.content()
            return context.model_dump()
        except (SourceUnavailable, TimeoutError, ValidationError, ValueError, binascii.Error, json.JSONDecodeError):
            # Never log remote text, media, peer details, or credentials from an exception.
            return {"status": "unavailable"}
