#!/usr/bin/env python3
"""Propagation test (``ptest``/``pt``): which routes carried a message to any observer.

``multitest`` answers "which routes reached this bot". This answers a different
question, "which routes reached any observer": it waits for the observer network
to report the triggering message's packet to a CoreScope instance, then replies
with how many observers heard it, over how many distinct routes, and a link to
the packet on CoreScope's map. Most of those routes never touch the bot's radio,
which is why this is its own command rather than a mode of multitest.

The routes come from a CoreScope instance. Configuration is
``[Ptest_Command] enabled`` and ``url``. The packet hash
sent to CoreScope is the one already correlated with the triggering message
(``message.routing_info``); the bot never guesses at a packet.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from functools import partial
from typing import Optional

from ..clients.corescope_client import (
    TIMEOUT_SECONDS,
    CoreScopeClient,
    ScopeLookup,
    is_packet_hash,
    normalize_base_url,
)
from ..models import MeshMessage
from ..url_shortener import shorten_url
from ..utils import get_packet_hash_placeholder
from .base_command import BaseCommand


@dataclass(eq=False)
class _Lookup:
    """One user's request in flight. Compared by identity, so cleanup only ever
    releases the request that created it."""

    user_id: str
    packet_hash: str
    started: float


class PropagationTestCommand(BaseCommand):
    """Propagation test: what a CoreScope observer network heard of the triggering message."""

    # Plugin metadata
    name = "ptest"
    honors_skip_channel_check = False
    enabled_attr = "ptest_enabled"
    keywords = ['ptest', 'pt']
    description = "Propagation test: how many observers heard your message, over how many routes, with a map link"
    category = "meshcore_info"
    settings_enabled_default = False  # Match the opt-in default in __init__.

    # Documentation
    short_description = "Propagation test: which routes carried your message to any observer, with a map link"
    usage = "ptest"
    examples = ["ptest", "pt"]

    # Seconds to wait before asking, so observers have reported the packet.
    # Asking at once returns only whoever reported first.
    SETTLE_SECONDS = 30.0

    # Longest the reply waits for the rate limiters once the lookup is done.
    MAX_SEND_WAIT_SECONDS = 60.0

    # A request older than this no longer blocks a new one from the same user:
    # the settle, two lookup attempts, the send wait and some slack.
    STALE_AFTER_SECONDS = SETTLE_SECONDS + 2 * TIMEOUT_SECONDS + MAX_SEND_WAIT_SECONDS + 30.0

    # Web-viewer settings schema (see modules/settings_schema.py)
    settings_schema = [
        {"key": "url", "label": "CoreScope URL", "type": "str",
         "default": "",
         "help": "Base URL of the CoreScope instance, e.g. https://analyzer.example.net. "
                 "The command sends it the hash of the packet that carried the request. "
                 "Blank: the command replies that it is not set up."},
    ]

    def __init__(self, bot):
        super().__init__(bot)
        self.ptest_enabled = self.get_config_value(
            'Ptest_Command', 'enabled', fallback=False, value_type='bool'
        )
        self._lookups: dict[str, _Lookup] = {}
        self._load_config()

    def _load_config(self) -> None:
        raw_url = self.get_config_value('Ptest_Command', 'url', fallback='') or ''
        base_url = normalize_base_url(self._strip_quotes_from_config(raw_url))
        self.client: Optional[CoreScopeClient] = (
            CoreScopeClient(base_url, logger=self.logger) if base_url else None
        )
        if self.ptest_enabled and self.client is None:
            self.logger.warning(
                "ptest: [Ptest_Command] enabled but url is missing or unusable; "
                "the command will reply that it is not set up"
            )

    def get_help_text(self, message: MeshMessage | None = None) -> str:
        return self.translate(
            'commands.ptest.help',
            fallback=(
                f"Waits {int(self.SETTLE_SECONDS)}s for observers to report your message to "
                "CoreScope, then says how many heard it over how many routes, with a map link"
            ),
        )

    # --- request lifecycle ---------------------------------------------------

    def _claim(self, user_id: str, packet_hash: str) -> Optional[_Lookup]:
        """Start a request for *user_id*, or ``None`` if one is still in flight.

        Synchronous, so no other handler can run between the check and the
        claim. A request past :attr:`STALE_AFTER_SECONDS` is replaced; its own
        cleanup then finds it no longer owns the slot and leaves the new one.
        """
        now = time.monotonic()
        existing = self._lookups.get(user_id)
        if existing is not None and now - existing.started < self.STALE_AFTER_SECONDS:
            return None
        lookup = _Lookup(user_id=user_id, packet_hash=packet_hash, started=now)
        self._lookups[user_id] = lookup
        return lookup

    def _release(self, lookup: _Lookup) -> None:
        """Drop *lookup*, but only if it still owns its user's slot."""
        if self._lookups.get(lookup.user_id) is lookup:
            del self._lookups[lookup.user_id]

    async def execute(self, message: MeshMessage) -> bool:
        if self.client is None:
            await self.send_response(message, "The propagation test isn't set up on this bot.")
            return True

        # Only the hash correlated with this message: an uncorrelated RF lookup
        # can fall back to whatever packet was heard last, and this would then
        # link someone else's packet.
        packet_hash = get_packet_hash_placeholder(message)
        if not is_packet_hash(packet_hash):
            await self.send_response(
                message,
                "Couldn't match your message to a packet the bot heard, so there's "
                "nothing to look up. Please try again.",
            )
            return True

        user_id = message.sender_id or "unknown"
        lookup = self._claim(user_id, packet_hash)
        if lookup is None:
            # Already waiting on this user's earlier request; its reply is coming.
            self.logger.debug(f"ptest: request from {user_id} ignored, one already in flight")
            return True
        self.record_execution(user_id)
        self.logger.info(
            f"ptest: {user_id} asked about packet {packet_hash}; "
            f"asking in {self.SETTLE_SECONDS:g}s"
        )

        try:
            await asyncio.sleep(self.SETTLE_SECONDS)
            # Blocking HTTP: in the executor, so radio RX keeps running.
            result = await asyncio.get_running_loop().run_in_executor(
                None, partial(self.client.lookup, packet_hash)
            )
            response = await self._format_reply(result, packet_hash)
            await self._send_when_admitted(message, response)
        finally:
            self._release(lookup)
        return True

    # --- the reply -----------------------------------------------------------

    def _should_shorten(self) -> bool:
        """Shorten only through a shortener the operator configured.

        With ``[External_Data] short_url_website`` blank the shortener defaults
        to the public v.gd, and sending a link there is not something to do
        without being asked.
        """
        config = self.bot.config
        if not config.has_section('External_Data'):
            return False
        return bool(config.get('External_Data', 'short_url_website', fallback='').strip())

    async def _link(self, packet_hash: str) -> str:
        url = self.client.map_url(packet_hash) if self.client is not None else ""
        if url and self._should_shorten():
            short = await shorten_url(url, config=self.bot.config, logger=self.logger)
            if short:
                return short
        return url

    async def _format_reply(self, result: ScopeLookup, packet_hash: str) -> str:
        """Word each outcome differently, so a user can tell them apart."""
        if result.status == "not_found":
            return f"No observer has reported packet {packet_hash.lower()} to CoreScope."
        if result.status == "unavailable":
            return f"CoreScope didn't answer ({result.detail}). Try again later."
        if result.status == "bad_response" or result.packet is None:
            return f"CoreScope's answer couldn't be read ({result.detail or 'unusable response'})."

        packet = result.packet
        link = await self._link(packet_hash)
        observers = _plural(packet.observers, "observer")
        if packet.unique_paths:
            text = (
                f"{observers} heard it over {_plural(packet.unique_paths, 'route')}, "
                f"up to {_plural(packet.max_hops, 'hop')}"
            )
            if packet.direct_observations:
                text += f", {packet.direct_observations} direct"
        elif packet.direct_observations:
            text = f"{observers} heard it direct, with no repeater between"
        else:
            text = f"{observers} reported it, but with no usable path"
        return f"{text}: {link}" if link else text

    async def _send_when_admitted(self, message: MeshMessage, response: str) -> None:
        """Send the one reply, waiting out the rate limiters first.

        The request was accepted half a minute ago; in between, other replies
        may have charged the global, per-user or channel limiter. Waiting for
        them (up to :attr:`MAX_SEND_WAIT_SECONDS`) keeps a finished lookup from
        being dropped at the last step. One retry covers a limiter charged
        during the wait itself.
        """
        for _ in range(2):
            wait = min(self._rate_limit_wait(message), self.MAX_SEND_WAIT_SECONDS)
            if wait > 0:
                await asyncio.sleep(wait + 0.1)
            if await self.send_response(message, response):
                return
        self.logger.warning(f"ptest: reply to {message.sender_id} was not sent (rate limited)")

    def _rate_limit_wait(self, message: MeshMessage) -> float:
        manager = self.bot.command_manager
        wait = 0.0
        try:
            wait = float(manager.get_rate_limit_wait_seconds(manager.get_rate_limit_key(message)))
        except Exception:  # noqa: BLE001 - a missing limiter just means no wait
            wait = 0.0
        if not message.is_dm and message.channel:
            limiter = getattr(self.bot, 'channel_rate_limiter', None)
            if limiter is not None:
                try:
                    if not limiter.can_send(message.channel):
                        wait = max(wait, float(limiter.time_until_next(message.channel)))
                except Exception:  # noqa: BLE001
                    pass
        return max(wait, 0.0)


def _plural(n: int, noun: str) -> str:
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"
