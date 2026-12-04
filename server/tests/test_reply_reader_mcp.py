"""Sidecar protocol/auth smoke test with a synthetic, never-authorized session.

An invalid marker is rejected before any MTProto connection. No Telegram endpoint is used.
"""

import asyncio
import json
import os
import socket
import sys
from importlib import import_module
from pathlib import Path

import httpx
import pytest

from internal.config.instructions import McpSourceSpec
from internal.sources.mcp import McpSource

types = pytest.importorskip("telethon.sessions")
AuthKey = import_module("telethon.crypto").AuthKey


async def test_sidecar_bearer_and_private_tool_protocol(monkeypatch):
    with socket.socket() as probe:
        try:
            probe.bind(("127.0.0.1", 8099))
        except OSError:
            pytest.skip("Reply-reader port is already in use")
    session = types.StringSession()
    session.set_dc(2, "127.0.0.1", 443)
    session.auth_key = AuthKey(b"x" * 256)
    token = "test-transport-token-" + "x" * 32
    env = {
        "PATH": os.environ["PATH"],
        "REPLY_READER_EGRESS": "direct",
        "REPLY_READER_API_ID": "123",
        "REPLY_READER_API_HASH": "fake-hash",
        "REPLY_READER_SESSION": session.save(),
        "REPLY_READER_CHAT_ID": "-1001",
        "REPLY_READER_BOT_ID": "2",
        "REPLY_READER_BOT_USERNAME": "assistant_test_bot",
        "REPLY_READER_TOKEN": token,
    }
    root = Path(__file__).resolve().parents[1]
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "cmd/reply_reader/main.py",
        cwd=root,
        env=env,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    monkeypatch.setenv("READER_TEST_TOKEN", token)
    source = McpSource(
        McpSourceSpec(
            kind="mcp",
            name="reply_context",
            description="private",
            transport="http",
            url="http://127.0.0.1:8099/mcp",
            token_env="READER_TEST_TOKEN",
            tools=["read_reply"],
        )
    )
    try:
        async with httpx.AsyncClient() as client:
            for _ in range(100):
                if process.returncode is not None:
                    pytest.fail((await process.stderr.read()).decode())
                try:
                    response = await client.get("http://127.0.0.1:8099/mcp")
                    break
                except httpx.ConnectError:
                    await asyncio.sleep(0.05)
            else:
                pytest.fail("Reply reader did not start")
            assert response.status_code == 401
        await asyncio.wait_for(source.start(), 10)
        tools = await source.list_tools()
        assert [tool.name for tool in tools] == ["read_reply"]
        assert set(tools[0].input_schema["properties"]) == {"marker", "staff_id"}
        output = await source.call("read_reply", {"marker": "not-a-marker", "staff_id": 501})
        assert not output.is_error and json.loads(output.text) == {"status": "unavailable"}
    finally:
        await source.close()
        process.terminate()
        await asyncio.wait_for(process.wait(), 10)
