"""Run only in the reply-reader sidecar; never prompts for login or creates a session."""

import hmac
import logging
import re
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal
from urllib.parse import unquote, urlsplit

import uvicorn
from mcp.server.mcpserver import MCPServer
from pydantic import Field, SecretStr, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from starlette.responses import PlainTextResponse
from telethon import TelegramClient
from telethon.sessions import StringSession

BASE_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(BASE_DIR))

from internal.sources.telegram_reply_reader import TelegramReplyReader


class ReaderSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=None, extra="ignore", hide_input_in_errors=True)
    REPLY_READER_EGRESS: Literal["direct", "proxy"]
    REPLY_READER_PROXY_URL: SecretStr | None = None
    REPLY_READER_API_ID: int = Field(gt=0)
    REPLY_READER_API_HASH: SecretStr = Field(min_length=1)
    REPLY_READER_SESSION: SecretStr = Field(min_length=1)
    REPLY_READER_CHAT_ID: int = Field(lt=0)
    REPLY_READER_BOT_ID: int = Field(gt=0)
    REPLY_READER_BOT_USERNAME: str = Field(min_length=1)
    REPLY_READER_TOKEN: SecretStr = Field(min_length=32)

    @field_validator("REPLY_READER_PROXY_URL", mode="before")
    @classmethod
    def empty_is_not_set(cls, value: object) -> object:
        return None if value == "" else value

    @model_validator(mode="after")
    def check_egress(self) -> "ReaderSettings":
        if self.REPLY_READER_EGRESS == "proxy" and self.REPLY_READER_PROXY_URL is None:
            raise ValueError("REPLY_READER_PROXY_URL: required while REPLY_READER_EGRESS is 'proxy'")
        if self.REPLY_READER_EGRESS == "direct" and self.REPLY_READER_PROXY_URL is not None:
            raise ValueError("REPLY_READER_PROXY_URL: set while REPLY_READER_EGRESS is 'direct'")
        _ = self.proxy
        return self

    @property
    def proxy(self) -> dict[str, object] | None:
        if self.REPLY_READER_PROXY_URL is None:
            return None
        try:
            raw = self.REPLY_READER_PROXY_URL.get_secret_value()
            url = urlsplit(raw)
            if (
                url.scheme != "socks5"
                or not url.hostname
                or url.port is None
                or url.port == 0
                or url.path not in ("", "/")
                or url.query
                or url.fragment
                or any(character.isspace() for character in raw)
                or re.search(r"%(?![0-9a-fA-F]{2})", raw)
            ):
                raise ValueError
            return {
                "proxy_type": "socks5",
                "addr": url.hostname,
                "port": url.port,
                "username": unquote(url.username, errors="strict") if url.username is not None else None,
                "password": unquote(url.password, errors="strict") if url.password is not None else None,
                "rdns": True,
            }
        except ValueError:
            raise ValueError("REPLY_READER_PROXY_URL: invalid SOCKS5 URL") from None


def main() -> None:
    # MTProto diagnostics can contain peer or session details. No Telegram content is logged.
    telegram_log = logging.getLogger("telethon")
    telegram_log.addHandler(logging.NullHandler())
    telegram_log.propagate = False
    try:
        settings = ReaderSettings()
    except ValidationError as exc:
        # Only static field names/messages; never Pydantic's input values or exception repr.
        problems = "; ".join(
            f"{'.'.join(str(part) for part in error['loc']) or 'settings'}: {error['msg']}" for error in exc.errors()
        )
        raise SystemExit(f"Invalid reply reader settings: {problems}") from None
    try:
        client = TelegramClient(
            StringSession(settings.REPLY_READER_SESSION.get_secret_value()),
            settings.REPLY_READER_API_ID,
            settings.REPLY_READER_API_HASH.get_secret_value(),
            proxy=settings.proxy,
            receive_updates=False,
            request_retries=0,
            connection_retries=0,
            auto_reconnect=False,
            flood_sleep_threshold=0,
        )
    except ValueError:
        raise SystemExit("Invalid reply reader session: REPLY_READER_SESSION") from None
    reader = TelegramReplyReader(
        client,
        settings.REPLY_READER_CHAT_ID,
        settings.REPLY_READER_BOT_ID,
        settings.REPLY_READER_BOT_USERNAME.removeprefix("@"),
    )

    @asynccontextmanager
    async def lifespan(server):
        try:
            yield {}
        finally:
            await client.disconnect()

    server = MCPServer("reply-context", log_level="WARNING", lifespan=lifespan)

    @server.tool()
    async def read_reply(marker: str, staff_id: int) -> dict:
        """Read only the original of the authorized trigger identified by a trusted bot acknowledgment."""
        return await reader.read(marker, staff_id)

    app = server.streamable_http_app()
    expected = f"Bearer {settings.REPLY_READER_TOKEN.get_secret_value()}".encode()

    async def guarded(scope, receive, send):
        if scope["type"] == "http":
            token = dict(scope["headers"]).get(b"authorization", b"")
            if not hmac.compare_digest(token, expected):
                await PlainTextResponse("Unauthorized", status_code=401)(scope, receive, send)
                return
        await app(scope, receive, send)

    # Shared pod network only; no Service or external port is needed.
    uvicorn.run(guarded, host="127.0.0.1", port=8099, log_level="warning", access_log=False)


if __name__ == "__main__":
    main()
