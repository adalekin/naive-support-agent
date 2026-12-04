import pytest

from internal.config import ConfigurationError, load_settings


def enabled(monkeypatch):
    monkeypatch.setenv("TELEGRAM_REPLY_READER_URL", "http://127.0.0.1:8099/mcp")
    monkeypatch.setenv("TELEGRAM_REPLY_READER_CHAT_ID", "-1001")
    monkeypatch.setenv("TELEGRAM_REPLY_READER_TOKEN", "x" * 32)


def test_reader_is_opt_in_and_does_not_reveal_token(environment, monkeypatch):
    assert load_settings().TELEGRAM_REPLY_READER_URL is None
    enabled(monkeypatch)
    settings = load_settings()
    assert settings.TELEGRAM_REPLY_READER_CHAT_ID == -1001
    assert "x" * 32 not in repr(settings)


@pytest.mark.parametrize(
    "name,value",
    [
        ("TELEGRAM_REPLY_READER_URL", "http://external.test/mcp"),
        ("TELEGRAM_REPLY_READER_URL", "http://user:secret@127.0.0.1:8099/mcp"),
        ("TELEGRAM_REPLY_READER_CHAT_ID", "-9999"),
        ("TELEGRAM_REPLY_READER_TOKEN", "short-secret"),
    ],
)
def test_unsafe_reader_settings_refuse_start(environment, monkeypatch, name, value):
    enabled(monkeypatch)
    monkeypatch.setenv(name, value)
    with pytest.raises(ConfigurationError, match="TELEGRAM_REPLY_READER") as error:
        load_settings()
    assert "secret" not in str(error.value)


@pytest.mark.parametrize("name", ["URL", "CHAT_ID", "TOKEN"])
def test_incomplete_reader_settings_refuse_start(environment, monkeypatch, name):
    enabled(monkeypatch)
    monkeypatch.delenv(f"TELEGRAM_REPLY_READER_{name}")
    with pytest.raises(ConfigurationError, match="TELEGRAM_REPLY_READER"):
        load_settings()
