"""Reader egress tests capture construction only; no Telegram or proxy network calls."""

import importlib.util
import sys
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

pytest.importorskip("telethon")
SPEC = importlib.util.spec_from_file_location(
    "reply_reader_egress_test_main", Path(__file__).parents[1] / "cmd/reply_reader/main.py"
)
module = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = module
SPEC.loader.exec_module(module)


@pytest.fixture
def reader_environment(monkeypatch):
    values = {
        "REPLY_READER_API_ID": "123",
        "REPLY_READER_API_HASH": "fake-hash",
        "REPLY_READER_SESSION": "synthetic-session-not-authorized",
        "REPLY_READER_CHAT_ID": "-1001",
        "REPLY_READER_BOT_ID": "2",
        "REPLY_READER_BOT_USERNAME": "assistant_test_bot",
        "REPLY_READER_TOKEN": "x" * 32,
        "REPLY_READER_EGRESS": "proxy",
        "REPLY_READER_PROXY_URL": "socks5://us%40er:pa%3Ass@proxy.test:1080",
    }
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    return values


def test_configured_proxy_reaches_telegram_constructor(reader_environment, monkeypatch):
    client = Mock()
    monkeypatch.setattr(module, "TelegramClient", client)
    monkeypatch.setattr(module, "StringSession", Mock())
    monkeypatch.setattr(module.uvicorn, "run", Mock())
    module.main()
    assert client.call_count == 1
    assert client.call_args.kwargs.get("proxy") == {
        "proxy_type": "socks5",
        "addr": "proxy.test",
        "port": 1080,
        "username": "us@er",
        "password": "pa:ss",
        "rdns": True,
    }


@pytest.mark.asyncio
async def test_proxy_connection_failure_is_unavailable_without_retry_or_disclosure(reader_environment, caplog):
    client = Mock()
    client.is_connected.return_value = False
    client.connect = AsyncMock(side_effect=ConnectionError(reader_environment["REPLY_READER_PROXY_URL"]))
    reader = module.TelegramReplyReader(client, -1001, 2, "assistant_test_bot")
    assert await reader.read("ctx_" + "a" * 32, 3) == {"status": "unavailable"}
    client.connect.assert_awaited_once()
    assert reader_environment["REPLY_READER_PROXY_URL"] not in caplog.text


def test_direct_is_explicit_and_passes_no_proxy(reader_environment, monkeypatch):
    monkeypatch.setenv("REPLY_READER_EGRESS", "direct")
    monkeypatch.delenv("REPLY_READER_PROXY_URL")
    client = Mock()
    monkeypatch.setattr(module, "TelegramClient", client)
    monkeypatch.setattr(module, "StringSession", Mock())
    monkeypatch.setattr(module.uvicorn, "run", Mock())
    module.main()
    assert client.call_args.kwargs["proxy"] is None


@pytest.mark.parametrize(
    "url",
    [
        "",
        "not-a-url",
        "https://user:secret@proxy.test:1080",
        "socks5h://proxy.test:1080",
        "socks4://proxy.test:1080",
        "socks5://:1080",
        "socks5://proxy.test",
        "socks5://proxy.test:invalid",
        "socks5://proxy.test:0",
        "socks5://proxy.test:65536",
        "socks5://proxy.test:1080/path",
        "socks5://proxy.test:1080?secret=private",
        "socks5://proxy.test:1080#private",
        "socks5://proxy .test:1080",
        "socks5://[broken:1080",
        "socks5://us%FF:pw@proxy.test:1080",
        "socks5://us%ZZ:pw@proxy.test:1080",
    ],
)
def test_invalid_proxy_refuses_start_without_disclosing_values(reader_environment, monkeypatch, url):
    monkeypatch.setenv("REPLY_READER_PROXY_URL", url)
    client = Mock()
    monkeypatch.setattr(module, "TelegramClient", client)
    with pytest.raises(SystemExit) as exc:
        module.main()
    message = str(exc.value)
    assert "REPLY_READER_PROXY_URL" in message
    assert not url or url not in message
    assert "fake-hash" not in message and "synthetic-session" not in message
    assert "proxy.test" not in message and "us%" not in message
    client.assert_not_called()


@pytest.mark.parametrize("mode", [None, "", "unexpected-private-mode"])
def test_missing_or_unknown_egress_refuses_start(reader_environment, monkeypatch, mode):
    if mode is None:
        monkeypatch.delenv("REPLY_READER_EGRESS")
    else:
        monkeypatch.setenv("REPLY_READER_EGRESS", mode)
    client = Mock()
    monkeypatch.setattr(module, "TelegramClient", client)
    with pytest.raises(SystemExit) as exc:
        module.main()
    message = str(exc.value)
    assert "REPLY_READER_EGRESS" in message
    assert not mode or mode not in message
    assert "us%40er" not in message and "pa%3Ass" not in message
    client.assert_not_called()


def test_proxy_requires_url_and_direct_rejects_it(reader_environment, monkeypatch):
    proxy = reader_environment["REPLY_READER_PROXY_URL"]
    monkeypatch.delenv("REPLY_READER_PROXY_URL")
    with pytest.raises(SystemExit, match="REPLY_READER_PROXY_URL"):
        module.main()
    monkeypatch.setenv("REPLY_READER_EGRESS", "direct")
    monkeypatch.setenv("REPLY_READER_PROXY_URL", proxy)
    with pytest.raises(SystemExit) as exc:
        module.main()
    assert "REPLY_READER_PROXY_URL" in str(exc.value)
    assert proxy not in str(exc.value)


def test_direct_accepts_empty_url_and_settings_hide_secret(reader_environment, monkeypatch):
    monkeypatch.setenv("REPLY_READER_EGRESS", "direct")
    monkeypatch.setenv("REPLY_READER_PROXY_URL", "")
    assert module.ReaderSettings().proxy is None
    monkeypatch.setenv("REPLY_READER_EGRESS", "proxy")
    monkeypatch.setenv("REPLY_READER_PROXY_URL", reader_environment["REPLY_READER_PROXY_URL"])
    settings = module.ReaderSettings()
    assert reader_environment["REPLY_READER_PROXY_URL"] not in repr(settings)
    assert "pa%3Ass" not in repr(settings) and "pa:ss" not in repr(settings)
