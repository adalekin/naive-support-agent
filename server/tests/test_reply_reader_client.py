import json
from unittest.mock import AsyncMock

import pytest

from internal.sources.base import SourceRegistry, SourceUnavailable, ToolOutput, ToolSpec
from internal.sources.reply_context import MAX_MEDIA_BYTES, ReplyContextReader

MARKER = "ctx_" + "a" * 32


async def test_private_reader_has_no_model_tools_or_arbitrary_peer_arguments():
    source = AsyncMock()
    source.name = "telegram_reply_context"
    source.alive = True
    source.list_tools.return_value = [ToolSpec("read_reply", "private", {"type": "object"})]
    source.call.return_value = ToolOutput('{"status":"ok","text":"original"}')
    registry = SourceRegistry([source], {source.name: []})
    await registry.start()
    assert registry.tools == {}
    reader = ReplyContextReader(source, -1001)
    assert (await reader.read(-1001, MARKER, 501))["text"] == "original"
    source.call.assert_awaited_once_with("read_reply", {"marker": MARKER, "staff_id": 501})
    source.call.reset_mock()
    assert await reader.read(-9999, MARKER, 501) == {"status": "unavailable"}
    assert await reader.read(-1001, "265", 501) == {"status": "unavailable"}
    source.call.assert_not_called()


@pytest.mark.parametrize(
    "output",
    [
        ToolOutput("remote exception client@example.com", is_error=True),
        ToolOutput("not json"),
        ToolOutput('{"status":"ok","media":[{"kind":"photo","data":"not base64"}]}'),
        ToolOutput('{"status":"ok","peer":-9999}'),
        ToolOutput(json.dumps({"status": "ok", "media": [{"kind": "photo", "data": "a" * (MAX_MEDIA_BYTES * 2)}]})),
    ],
)
async def test_invalid_output_is_explicitly_unavailable(output):
    source = AsyncMock()
    source.call.return_value = output
    assert await ReplyContextReader(source, -1001).read(-1001, MARKER, 501) == {"status": "unavailable"}


async def test_source_failure_is_explicit_and_does_not_leak_error_text():
    source = AsyncMock()
    source.call.side_effect = SourceUnavailable("client@example.com token=secret")
    assert await ReplyContextReader(source, -1001).read(-1001, MARKER, 501) == {"status": "unavailable"}
