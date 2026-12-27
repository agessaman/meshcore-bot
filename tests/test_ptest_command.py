"""Tests for modules.commands.ptest_command (the propagation test)."""

import asyncio
import configparser
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import pytest

from modules.clients.corescope_client import ScopeLookup, ScopePacket
from modules.commands.ptest_command import PropagationTestCommand
from tests.conftest import mock_message

HASH = "7BA8BF1119CA1FE1"
BASE = "https://analyzer.example.net"
LINK = f"{BASE}/#/map?packet={HASH.lower()}&paths=all"


def _make_bot(url=BASE, short_url_website=None):
    bot = MagicMock()
    bot.logger = Mock()
    config = configparser.ConfigParser()
    config.add_section("Bot")
    config.set("Bot", "bot_name", "TestBot")
    config.add_section("Channels")
    config.set("Channels", "monitor_channels", "general")
    config.set("Channels", "respond_to_dms", "true")
    config.add_section("Keywords")
    config.add_section("Ptest_Command")
    config.set("Ptest_Command", "enabled", "true")
    if url is not None:
        config.set("Ptest_Command", "url", url)
    if short_url_website is not None:
        config.add_section("External_Data")
        config.set("External_Data", "short_url_website", short_url_website)
    bot.config = config
    bot.translator = MagicMock()
    bot.translator.translate = Mock(side_effect=lambda key, **kw: key)
    bot.command_manager = MagicMock()
    bot.command_manager.monitor_channels = ["general"]
    bot.command_manager.get_rate_limit_wait_seconds = Mock(return_value=0.0)
    bot.channel_rate_limiter = None
    return bot


def _cmd(**kwargs):
    cmd = PropagationTestCommand(_make_bot(**kwargs))
    cmd.send_response = AsyncMock(return_value=True)
    return cmd


def _message(packet_hash=HASH, sender="Alice"):
    routing_info = {"path_length": 1, "path_nodes": ["a1"]}
    if packet_hash is not None:
        routing_info["packet_hash"] = packet_hash
    return mock_message(content="ptest", sender_id=sender, routing_info=routing_info, is_dm=True)


def _found(**kwargs):
    defaults = dict(observations=46, observers=25, paths=("a1,b2", "a1,b2,c3", "d4"))
    defaults.update(kwargs)
    return ScopeLookup("found", packet=ScopePacket(**defaults))


async def _run(cmd, message, result):
    """Run execute with the settle skipped and the lookup answering *result*."""
    cmd.client.lookup = Mock(return_value=result)
    with patch("modules.commands.ptest_command.asyncio.sleep", new=AsyncMock()) as sleep:
        await cmd.execute(message)
    return sleep


def _sent(cmd):
    assert cmd.send_response.await_count == 1, cmd.send_response.await_args_list
    return cmd.send_response.await_args.args[1]


class TestConfiguration:
    def test_disabled_by_default(self):
        bot = _make_bot()
        bot.config.remove_option("Ptest_Command", "enabled")
        assert PropagationTestCommand(bot).ptest_enabled is False

    def test_url_is_normalized(self):
        cmd = _cmd(url="analyzer.example.net/")
        assert cmd.client.base_url == BASE

    async def test_without_a_url_it_says_so_and_looks_nothing_up(self):
        cmd = _cmd(url="")
        assert cmd.client is None
        cmd.bot.logger.warning.assert_called_once()
        await cmd.execute(_message())
        assert "propagation test isn't set up" in _sent(cmd)


class TestPacketIdentity:
    async def test_uses_the_hash_correlated_with_the_message(self):
        cmd = _cmd()
        # A different, newer packet in the RF cache must not be what's looked up.
        cmd.bot.message_handler.recent_rf_data = [{"packet_hash": "FFFFFFFFFFFFFFFF", "timestamp": 1e12}]
        await _run(cmd, _message(), _found())
        cmd.client.lookup.assert_called_once_with(HASH)

    @pytest.mark.parametrize("packet_hash", [None, "", "0000000000000000"])
    async def test_without_a_correlated_hash_it_does_not_guess(self, packet_hash):
        cmd = _cmd()
        await _run(cmd, _message(packet_hash=packet_hash), _found())
        cmd.client.lookup.assert_not_called()
        assert "Couldn't match your message" in _sent(cmd)


class TestReply:
    async def test_one_reply_after_the_settle_with_counts_and_link(self):
        cmd = _cmd()
        sleep = await _run(cmd, _message(), _found())
        assert sleep.await_args_list[0].args == (PropagationTestCommand.SETTLE_SECONDS,)
        assert _sent(cmd) == f"25 observers heard it over 3 routes, up to 3 hops: {LINK}"

    async def test_singulars(self):
        cmd = _cmd()
        await _run(cmd, _message(), _found(observations=1, observers=1, paths=("a1",)))
        assert _sent(cmd) == f"1 observer heard it over 1 route, up to 1 hop: {LINK}"

    async def test_direct_receptions_are_mentioned(self):
        cmd = _cmd()
        await _run(cmd, _message(), _found(direct_observations=2))
        assert ", 2 direct: " in _sent(cmd)

    async def test_only_direct_is_its_own_answer(self):
        cmd = _cmd()
        await _run(cmd, _message(), _found(observers=3, paths=(), direct_observations=3))
        assert _sent(cmd) == f"3 observers heard it direct, with no repeater between: {LINK}"

    async def test_no_usable_path_is_its_own_answer(self):
        cmd = _cmd()
        await _run(cmd, _message(), _found(observers=2, paths=(), rejected_paths=2))
        assert _sent(cmd).startswith("2 observers reported it, but with no usable path")

    async def test_not_found(self):
        cmd = _cmd()
        await _run(cmd, _message(), ScopeLookup("not_found"))
        assert _sent(cmd) == f"No observer has reported packet {HASH.lower()} to CoreScope."

    async def test_unavailable_says_why(self):
        cmd = _cmd()
        await _run(cmd, _message(), ScopeLookup("unavailable", detail="timed out"))
        assert _sent(cmd) == "CoreScope didn't answer (timed out). Try again later."

    async def test_bad_response(self):
        cmd = _cmd()
        await _run(cmd, _message(), ScopeLookup("bad_response", detail="unusable response"))
        assert "couldn't be read" in _sent(cmd)


class TestShortening:
    async def test_not_shortened_without_a_configured_shortener(self):
        cmd = _cmd()
        with patch("modules.commands.ptest_command.shorten_url", new=AsyncMock()) as shorten:
            await _run(cmd, _message(), _found())
        shorten.assert_not_called()
        assert _sent(cmd).endswith(LINK)

    async def test_blank_shortener_setting_is_not_a_choice(self):
        cmd = _cmd(short_url_website="  ")
        with patch("modules.commands.ptest_command.shorten_url", new=AsyncMock()) as shorten:
            await _run(cmd, _message(), _found())
        shorten.assert_not_called()

    async def test_shortened_through_a_configured_shortener(self):
        cmd = _cmd(short_url_website="https://s.example")
        with patch(
            "modules.commands.ptest_command.shorten_url",
            new=AsyncMock(return_value="https://s.example/x"),
        ) as shorten:
            await _run(cmd, _message(), _found())
        assert shorten.await_args.args[0] == LINK
        assert _sent(cmd).endswith(": https://s.example/x")

    async def test_falls_back_to_the_full_link_when_shortening_fails(self):
        cmd = _cmd(short_url_website="https://s.example")
        with patch("modules.commands.ptest_command.shorten_url", new=AsyncMock(return_value="")):
            await _run(cmd, _message(), _found())
        assert _sent(cmd).endswith(LINK)


class TestRateLimits:
    async def test_waits_for_the_limiters_before_the_one_send(self):
        cmd = _cmd()
        cmd.bot.command_manager.get_rate_limit_wait_seconds = Mock(return_value=5.0)
        sleep = await _run(cmd, _message(), _found())
        waits = [c.args[0] for c in sleep.await_args_list]
        assert waits[0] == PropagationTestCommand.SETTLE_SECONDS
        assert waits[1] == pytest.approx(5.1)
        assert cmd.send_response.await_count == 1

    async def test_channel_limiter_counts_for_a_channel_reply(self):
        cmd = _cmd()
        limiter = Mock()
        limiter.can_send = Mock(return_value=False)
        limiter.time_until_next = Mock(return_value=8.0)
        cmd.bot.channel_rate_limiter = limiter
        message = _message()
        message.is_dm = False
        message.channel = "general"
        sleep = await _run(cmd, message, _found())
        assert [c.args[0] for c in sleep.await_args_list][1] == pytest.approx(8.1)

    async def test_the_wait_is_capped(self):
        cmd = _cmd()
        cmd.bot.command_manager.get_rate_limit_wait_seconds = Mock(return_value=10_000.0)
        sleep = await _run(cmd, _message(), _found())
        assert sleep.await_args_list[1].args[0] == pytest.approx(PropagationTestCommand.MAX_SEND_WAIT_SECONDS + 0.1)

    async def test_retries_once_when_the_send_is_refused(self):
        cmd = _cmd()
        cmd.send_response = AsyncMock(side_effect=[False, True])
        await _run(cmd, _message(), _found())
        assert cmd.send_response.await_count == 2


class TestRequestOwnership:
    async def test_a_second_request_while_one_is_in_flight_is_ignored(self):
        cmd = _cmd()
        cmd.client.lookup = Mock(return_value=_found())
        gate = asyncio.Event()
        real_sleep = asyncio.sleep  # the patch below replaces asyncio.sleep everywhere

        async def settle(seconds):
            if seconds == PropagationTestCommand.SETTLE_SECONDS:
                await gate.wait()
            else:
                await real_sleep(seconds)

        with patch("modules.commands.ptest_command.asyncio.sleep", new=settle):
            first = asyncio.create_task(cmd.execute(_message()))
            await real_sleep(0)
            await cmd.execute(_message())
            assert cmd.send_response.await_count == 0
            gate.set()
            await first
        assert cmd.client.lookup.call_count == 1
        assert cmd.send_response.await_count == 1
        assert cmd._lookups == {}

    async def test_other_users_are_not_blocked(self):
        cmd = _cmd()
        assert cmd._claim("Alice", HASH) is not None
        assert cmd._claim("Bob", HASH) is not None

    def test_a_stale_request_is_replaced_and_its_cleanup_leaves_the_new_one(self):
        cmd = _cmd()
        old = cmd._claim("Alice", HASH)
        old.started -= PropagationTestCommand.STALE_AFTER_SECONDS + 1
        new = cmd._claim("Alice", HASH)
        assert new is not None and new is not old
        cmd._release(old)
        assert cmd._lookups["Alice"] is new
        cmd._release(new)
        assert cmd._lookups == {}

    async def test_released_when_the_lookup_raises(self):
        cmd = _cmd()
        cmd.client.lookup = Mock(side_effect=RuntimeError("boom"))
        with patch("modules.commands.ptest_command.asyncio.sleep", new=AsyncMock()):
            with pytest.raises(RuntimeError):
                await cmd.execute(_message())
        assert cmd._lookups == {}


def test_settings_page_shows_ptest_off_when_unset():
    """The Plugins page default matches the command's own opt-in default."""
    from modules.settings_schema import build_plugin_settings_view

    view = build_plugin_settings_view(configparser.ConfigParser())
    entry = next(e for e in view if e["name"] == "ptest")
    assert entry["enabled"] is False
