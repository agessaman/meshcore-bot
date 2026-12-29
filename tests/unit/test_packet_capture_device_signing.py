"""On-device token signing when several brokers renew at the same time."""

from __future__ import annotations

import asyncio
import hashlib
from types import SimpleNamespace

import pytest
from meshcore import EventType

from modules.service_plugins.packet_capture_utils import create_auth_token_async

PUBLIC_KEY = "AB" * 32


class FakeCommands:
    """Signs like the companion firmware: one buffer, reset by each start."""

    def __init__(self) -> None:
        self.buffer = b""

    async def sign(self, data: bytes) -> SimpleNamespace:
        self.buffer = b""
        await asyncio.sleep(0)
        for i in range(0, len(data), 120):
            self.buffer += data[i : i + 120]
            await asyncio.sleep(0)
        signature = hashlib.sha512(self.buffer).digest()
        return SimpleNamespace(type=EventType.SIGNATURE, payload={"signature": signature})


class FakeMeshCore:
    is_connected = True

    def __init__(self) -> None:
        self.commands = FakeCommands()
        self.self_info = {"public_key": PUBLIC_KEY}


@pytest.mark.asyncio
async def test_concurrent_renewals_each_get_a_valid_signature() -> None:
    meshcore = FakeMeshCore()

    tokens = await asyncio.gather(
        *(
            create_auth_token_async(
                meshcore_instance=meshcore, public_key_hex=PUBLIC_KEY, audience=host
            )
            for host in ("mqtt-us.example", "mqtt-eu.example", "mqtt.example")
        )
    )

    for token in tokens:
        signing_input, signature = token.rsplit(".", 1)
        assert signature == hashlib.sha512(signing_input.encode()).hexdigest()
