"""Replies stay in one message where a shorter wording allows it."""

import asyncio
import configparser
import json
import time
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import pytest

from modules import reply_fit
from modules.command_manager import CommandManager
from modules.commands.alert_command import AlertCommand
from modules.commands.hfcond_command import HfcondCommand
from modules.commands.moon_command import MoonCommand
from modules.commands.sun_command import SunCommand
from modules.i18n import Translator
from modules.models import channel_body_limit
from modules.reply_fit import (
    SPLIT_LOG_KEY,
    SPLIT_LOG_SIZE,
    ReplySplitLog,
    byte_len,
    fit_reply,
    load_splits,
    split_notice,
    take_lines,
    tighten,
)
from tests.conftest import mock_message

LONG_NAME = "N" * 20
HF_ROWS = "\n".join(
    f"{period}{band}=Good" for period in "dn" for band in ("80m-40m", "30m-20m", "17m-15m", "12m-10m")
)
SUN_ROWS = (
    "SunSet: Sat 26 04:21PM\nRise: Sun 27 07:57AM\nDaylight: 15h 25m\n"
    "Remaining: 12h 21m\nAzimuth: 234.12°\nAltitude: 12.34°"
)


class TestTighten:
    def test_text_that_fits_is_untouched(self):
        assert tighten("🚨  a\n\nb ", 100) == "🚨  a\n\nb "

    def test_spacing_goes_before_the_emoji(self):
        assert tighten("📡 a  b\n\nc", 10) == "📡 a b\nc"

    def test_leading_emoji_goes_when_spacing_is_not_enough(self):
        assert tighten("☀️ Sun", 3) == "Sun"

    def test_text_that_cannot_fit_keeps_its_decoration(self):
        text = "📡 a  b\n\nc"
        assert tighten(text, 3) == text

    @pytest.mark.parametrize("text", ["📡", "📡abc", "(5) abc"])
    def test_only_a_separate_leading_emoji_is_dropped(self, text):
        assert tighten(text, byte_len(text) - 1) == text


def test_fit_reply_prefers_the_fullest_and_never_drops_content_for_nothing():
    assert fit_reply(("abcdef", "abc"), 6) == "abcdef"
    assert fit_reply(("abcdef", "abc"), 5) == "abc"
    assert fit_reply(("abcdef", "abc"), 2) == "abcdef"


def test_take_lines_counts_bytes_and_keeps_lines_whole():
    assert take_lines(["🏈 a", "🏈 b"], 13) == "🏈 a\n🏈 b"
    assert take_lines(["🏈 a", "🏈 b"], 12) == "🏈 a"
    assert take_lines(["🏈🏈🏈"], 10) == "🏈..."
    assert take_lines([], 10) == ""


def _bot(name=LONG_NAME, scope=""):
    bot = MagicMock()
    bot.logger = Mock()
    config = configparser.ConfigParser()
    config.read_dict({
        "Bot": {"bot_name": name},
        "Channels": {"monitor_channels": "general", "respond_to_dms": "true",
                     "outgoing_flood_scope_override": scope},
        "Keywords": {},
    })
    bot.config = config
    bot.meshcore.self_info = {"name": name}
    bot.translator = Translator("en")
    return bot


def _reply(command, message=None):
    command.send_response = AsyncMock(return_value=True)
    asyncio.run(command.execute(message or mock_message(channel="general", is_dm=False)))
    return command.send_response.call_args.args[1]


class TestCommands:
    """The report that started this: a 20-byte name and an hfcond reply 3 bytes over."""

    @pytest.mark.parametrize("name,scope", [("Bot", ""), (LONG_NAME, ""), (LONG_NAME, "#west"), ("N" * 32, "#west")])
    def test_solar_replies_fit(self, name, scope):
        bot = _bot(name, scope)
        budget = channel_body_limit(name) - (10 if scope else 0)
        with patch("modules.commands.hfcond_command.hf_band_conditions", return_value=HF_ROWS):
            hf = _reply(HfcondCommand(bot))
        with patch("modules.commands.sun_command.get_sun", return_value=SUN_ROWS):
            sun = _reply(SunCommand(bot))
        assert HF_ROWS in hf
        assert "SunSet: Sat 26 04:21PM" in sun
        assert byte_len(hf) <= budget
        assert byte_len(sun) <= budget

    def test_short_name_keeps_the_full_reply(self):
        with patch("modules.commands.hfcond_command.hf_band_conditions", return_value=HF_ROWS):
            assert _reply(HfcondCommand(_bot("Bot"))) == f"📡 HF Band Conditions:\n{HF_ROWS}"

    def test_moon_drops_the_dates_when_short_of_room(self):
        moon = (
            "MoonRise:Sat 26 11:21AM\nSet:Sun 27 01:08AM\nPhase:Waxing Gibbous🌔 @:88.88%\n"
            "FullMoon:Sat Jan 03 05:02AM\nNewMoon:Sun Jan 18 11:52AM"
        )
        with patch("modules.commands.moon_command.get_moon", return_value=moon):
            assert "Full:" in _reply(MoonCommand(_bot("Bot")))
            short = _reply(MoonCommand(_bot("N" * 60)))
        assert "Full:" not in short
        assert "Rise:Sat 26 11:21AM" in short

    def test_alert_never_sends_a_bare_siren(self):
        incident = {"type": "Structure Fire", "street": "1200 " + "LONG STREET " * 5, "city": "SEATTLE"}
        command = AlertCommand(_bot())
        for budget in range(40, 140):
            text = command._format_response([incident] * 12, budget)
            assert "Structure Fire" in text
            assert byte_len(text) <= budget


def _manager(name=LONG_NAME, scope=""):
    bot = _bot(name, scope)
    bot.db_manager.get_metadata.return_value = None
    manager = CommandManager(bot)
    manager.send_channel_message = AsyncMock(return_value=True)
    manager.send_dm = AsyncMock(return_value=True)
    return manager


class TestSendResponse:
    def _send(self, manager, text, **kwargs):
        message = mock_message(channel="general", is_dm=False, **kwargs)
        asyncio.run(manager.send_response(message, text))
        return manager.send_channel_message.call_args.args[1]

    def test_near_miss_is_tightened_and_not_recorded(self):
        manager = _manager()
        body = "x" * channel_body_limit(LONG_NAME)
        assert self._send(manager, f"📡 {body}") == body
        assert manager._last_response == body
        manager.bot.db_manager.set_metadata.assert_not_called()

    def test_split_is_recorded_with_its_size(self):
        manager = _manager()
        size = channel_body_limit(LONG_NAME) + 4
        self._send(manager, "x" * size)
        key, raw = manager.bot.db_manager.set_metadata.call_args.args
        assert key == SPLIT_LOG_KEY
        entry = json.loads(raw)[0]
        assert (entry["bytes"], entry["name"], entry["regional"]) == (size, LONG_NAME, False)

    def test_reply_that_is_long_by_nature_is_not_recorded(self):
        manager = _manager()
        self._send(manager, "x" * 400)
        manager.bot.db_manager.set_metadata.assert_not_called()

    def test_failed_send_is_not_recorded(self):
        manager = _manager()
        manager.send_channel_message.return_value = False
        self._send(manager, "x" * (channel_body_limit(LONG_NAME) + 4))
        manager.bot.db_manager.set_metadata.assert_not_called()


class TestSplitLog:
    def test_log_is_bounded_and_resumes_from_the_database(self):
        stored = [{"ts": 1, "bytes": 140, "name": LONG_NAME, "regional": False}] * SPLIT_LOG_SIZE
        db = Mock(get_metadata=Mock(return_value=json.dumps(stored)))
        ReplySplitLog(db, Mock()).record(body_bytes=136, budget=133, name=LONG_NAME, regional=False)
        saved = json.loads(db.set_metadata.call_args.args[1])
        assert len(saved) == SPLIT_LOG_SIZE
        assert saved[-1]["bytes"] == 136

    @pytest.mark.parametrize("raw", [None, "", "{", "{}", '[1, {"ts": "x"}]'])
    def test_damaged_log_reads_as_empty(self, raw):
        assert load_splits(raw) == []

    def _entries(self, count, size=136, age=0, regional=False):
        now = int(time.time()) - age
        return [{"ts": now, "bytes": size, "name": LONG_NAME, "regional": regional}] * count

    def test_notice_needs_several_recent_splits(self):
        assert split_notice(self._entries(reply_fit.SPLIT_NOTICE_MIN - 1)) is None
        assert split_notice(self._entries(5, age=reply_fit.SPLIT_WINDOW_SECONDS + 60)) is None
        notice = split_notice(self._entries(3))
        assert (notice["count"], notice["max_overflow"], notice["suggested_bytes"]) == (3, 3, 17)

    def test_suggested_name_really_would_have_fit(self):
        notice = split_notice(self._entries(3, size=125, regional=True))
        assert channel_body_limit("N" * notice["suggested_bytes"]) - 10 >= 125

    def test_renaming_the_bot_clears_the_notice(self):
        assert split_notice(self._entries(5), current_name="N" * 17) is None
        assert split_notice(self._entries(5), current_name="N" * 18) is not None
