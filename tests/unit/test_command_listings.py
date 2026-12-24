"""Regression coverage for the commands advertised by help and cmd (#441)."""

import configparser
import sqlite3
from contextlib import closing, nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from modules.commands.advert_command import AdvertCommand
from modules.commands.announcements_command import AnnouncementsCommand
from modules.commands.channelpause_command import ChannelPauseCommand
from modules.commands.cmd_command import CmdCommand
from modules.commands.gwx_command import GwxCommand
from modules.commands.hacker_command import HackerCommand
from modules.commands.help_command import HelpCommand
from modules.commands.ping_command import PingCommand
from modules.commands.reload_command import ReloadCommand
from modules.commands.schedule_command import ScheduleCommand
from modules.commands.sports_command import SportsCommand
from modules.commands.version_command import VersionCommand
from modules.commands.wx_command import WxCommand
from modules.core import MeshCoreBot
from modules.i18n import Translator
from tests.conftest import mock_message
from tests.test_command_manager import make_manager

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def bot(command_mock_bot, tmp_path):
    bot = command_mock_bot
    bot.bot_root = tmp_path
    bot._local_root = None
    bot.meshcore = None
    with closing(sqlite3.connect(":memory:")) as db:
        bot.db_manager.connection.return_value = nullcontext(db)
        yield bot


def _load(bot, *plugins):
    manager = make_manager(bot)
    bot.command_manager = manager
    manager.commands = {cls.name: cls(bot) for cls in (HelpCommand, CmdCommand, *plugins)}
    manager.plugin_loader.keyword_mappings = {
        keyword: name for name, cmd in manager.commands.items() for keyword in cmd.keywords
    }
    return manager


def _lists(manager, message=None):
    return (
        manager.commands["help"].get_available_commands_list(message),
        manager.commands["cmd"]._get_commands_list(message),
    )


def test_minimal_example_lists_only_its_seven_commands_and_follows_reload(tmp_path):
    config = tmp_path / "config.ini"
    config.write_bytes((ROOT / "config.ini.minimal-example").read_bytes())
    bot = MeshCoreBot(config_file=str(config))
    try:
        manager = bot.command_manager
        assert not manager.plugin_loader.get_failed_plugins()
        assert manager.check_keywords(mock_message("cmd", is_dm=True)) == []
        assert manager.check_keywords(mock_message("help", is_dm=True)) == [
            ("help", "Bot Help: help, multitest, path, ping, prefix, test, version | More: 'help <command>'")
        ]
        overlay = tmp_path / "local" / "config.ini"
        overlay.parent.mkdir(exist_ok=True)
        overlay.write_text("[Cmd_Command]\nenabled = true\n[Ping_Command]\nenabled = false\n", encoding="utf-8")
        success, detail = bot.reload_config()
        assert success, detail
        assert _lists(bot.command_manager, mock_message("help", is_dm=True)) == (
            "cmd, help, multitest, path, prefix, test, version",
            "test, help, cmd, prefix, path, multitest, version",
        )
    finally:
        bot.db_manager.close()


@pytest.mark.parametrize("plugin", [ReloadCommand, ChannelPauseCommand])
def test_admin_command_switch_matches_listing_and_execution(bot, plugin):
    message = mock_message(plugin.name, is_dm=True)
    for enabled in (True, False):
        if not enabled:
            bot.config[plugin.name.title() + "_Command"] = {"enabled": "false"}
        command = plugin(bot)
        command._check_admin_access = Mock(return_value=True)
        assert command.is_enabled() is enabled
        assert command.can_execute(message) is enabled
        assert command._check_admin_access.called is enabled


@pytest.mark.parametrize("template", ["config.ini.example", "config.ini.quickstart", "modules/templates/default_config.ini"])
def test_new_configs_use_generated_lists(bot, template):
    bot.config = configparser.ConfigParser()
    assert bot.config.read(ROOT / template, encoding="utf-8")
    bot.config["Ping_Command"] = {"enabled": "false"}
    manager = _load(bot, PingCommand)
    assert not {"help", "cmd"} & manager.keywords.keys()
    assert "ping" not in manager.get_general_help(mock_message("help", is_dm=True))


@pytest.mark.asyncio
async def test_explicit_keyword_replies_still_override_both_lists(bot):
    bot.config["Keywords"] = {"help": '"Ask {sender}"', "cmd": '"Manual list for {sender}"'}
    manager = _load(bot, PingCommand)
    manager.send_response = AsyncMock(return_value=True)
    for request in ("help", "help all", "help list", "help commands"):
        assert manager.check_keywords(mock_message(request, is_dm=True)) == [("help", "Ask TestUser")]
    await manager.commands["cmd"].execute(mock_message("cmd", is_dm=True))
    assert manager.send_response.await_args.args[1] == "Manual list for TestUser"


def test_runtime_switches_opt_in_defaults_and_keywordless_plugins(bot):
    bot.config["Gwx_Command"] = {"enabled": "off"}
    bot.config["Sports_Command"] = {"sports_enabled": "no"}
    manager = _load(bot, WxCommand, GwxCommand, HackerCommand, AnnouncementsCommand, SportsCommand, PingCommand)
    # A disabled plugin's [Keywords] entry must not reappear as a plain trigger.
    manager.commands["ping"].ping_enabled = False
    manager.commands["automatic"] = SimpleNamespace(name="automatic", keywords=[])
    manager.keywords = {"ping": "Pong!", "custom": "Hi"}
    assert _lists(manager) == ("cmd, help, wx", "help, cmd, wx, custom")
    manager.commands["gwx"].wx_enabled = True
    manager.commands["wx"].wx_enabled = False
    assert _lists(manager) == ("cmd, gwx, help", "help, cmd, custom, gwx")


def test_channel_rules_and_dm_only_commands_without_executing_checks(bot):
    bot.config["Channels"]["channel_keywords"] = "help,cmd,ping,advert,schedule,sports"
    bot.config["Sports_Command"] = {"channels": "other"}
    manager = _load(bot, AdvertCommand, ScheduleCommand, PingCommand, SportsCommand, VersionCommand)
    manager.keywords = {}
    for command in manager.commands.values():
        command.can_execute = Mock(side_effect=AssertionError("listing must not run execution checks"))
        command.check_cooldown = Mock(side_effect=AssertionError("listing must not inspect cooldowns"))
    assert _lists(manager, mock_message("help")) == ("cmd, help, ping", "ping, help, cmd")
    assert _lists(manager, mock_message("cmd", is_dm=True)) == (
        "advert, cmd, help, ping, schedule, sports, version",
        "ping, help, cmd, advert, sports, schedule, version",
    )
    bot.config["Schedule_Command"] = {"dm_only": "false"}
    manager.commands["schedule"] = ScheduleCommand(bot)
    assert _lists(manager, mock_message("help")) == ("cmd, help, ping, schedule", "ping, help, cmd, schedule")


def test_standalone_keywords_respect_their_own_channel_scope(bot):
    bot.config["Keywords"] = {"publicinfo": "Info", "privateinfo": "Private"}
    bot.config["Channels"]["channel_keywords"] = "cmd,publicinfo"
    bot.config["Cmd_Command"] = {"channels": "general,extra"}
    manager = _load(bot)
    compact = manager.commands["cmd"]._get_commands_list
    assert compact(mock_message("cmd", channel="general")) == "cmd, publicinfo"
    # cmd's own override cannot make a keyword work outside monitor_channels.
    assert compact(mock_message("cmd", channel="extra")) == "cmd"
    assert compact(mock_message("cmd", is_dm=True)) == "help, cmd, privateinfo, publicinfo"
    assert manager.check_keywords(mock_message("publicinfo", channel="extra")) == []
    assert manager.check_keywords(mock_message("publicinfo", channel="general")) == [("publicinfo", "Info")]
    assert manager.check_keywords(mock_message("privateinfo", is_dm=True)) == [("privateinfo", "Private")]

    bot.config["Channels"]["respond_to_dms"] = "false"
    assert "privateinfo" not in compact(mock_message("cmd", is_dm=True))
    assert manager.check_keywords(mock_message("privateinfo", is_dm=True)) == []


def test_disabled_alias_owner_does_not_mask_an_enabled_alias(bot):
    bot.config["Ping_Command"] = {"enabled": "false"}
    bot.config["Version_Command"] = {"aliases": "ping"}
    manager = _load(bot, PingCommand, VersionCommand)
    manager.plugin_loader.keyword_mappings["ping"] = "ping"
    message = mock_message("help ping")
    assert VersionCommand.description in manager.get_help_for_command("ping", message)
    assert VersionCommand.description in manager.commands["help"].get_specific_help("ping", message)


def test_stats_can_reorder_but_never_restore_hidden_commands(bot):
    bot.config["Ping_Command"] = {"enabled": "false", "aliases": "poke"}
    manager = _load(bot, PingCommand, AdvertCommand, VersionCommand)
    with bot.db_manager.connection() as db:
        db.execute("CREATE TABLE command_stats (command_name TEXT)")
        db.executemany("INSERT INTO command_stats VALUES (?)", [
            ("poke",), ("ping",), ("advert",), ("advert",), ("ver",), ("gone",),
        ])
    help_cmd = manager.commands["help"]
    channel = mock_message("help")
    assert help_cmd.get_available_commands_list(channel) == "version, cmd, help"
    bot.db_manager.connection.side_effect = sqlite3.OperationalError("offline")
    assert help_cmd.get_available_commands_list(channel) == "cmd, help, version"


@pytest.mark.parametrize("name", ["ping", "poke", "advert"])
def test_specific_help_and_suggestions_exclude_unavailable_commands(bot, name):
    bot.config["Ping_Command"] = {"enabled": "false", "aliases": "poke"}
    manager = _load(bot, PingCommand, AdvertCommand)
    message = mock_message("help " + name)
    for lookup in (manager.get_help_for_command, manager.commands["help"].get_specific_help):
        result = lookup(name, message)
        assert "commands.help.unknown" in result
        assert "available=cmd, help" in result


def test_fallback_without_help_plugin_never_lists_disabled_commands(bot):
    bot.config["Ping_Command"] = {"enabled": "false"}
    manager = _load(bot, PingCommand, AdvertCommand)
    del manager.commands["help"]
    message = mock_message("help")
    assert manager.get_general_help(message) == "Bot Help: cmd | More: 'help <command>'"
    assert manager.get_help_for_command("missing", message) == "commands.help.unknown available=cmd command=missing"
    assert "ping" not in manager.get_available_commands_list()


@pytest.mark.parametrize("language", ["en", "ru"])
@pytest.mark.parametrize("is_dm", [False, True])
def test_unknown_help_reserves_translated_bytes_and_counts_only_visible_names(bot, language, is_dm):
    bot.config["Ping_Command"] = {"enabled": "false"}
    bot.translator = Translator(language, str(ROOT / "translations"), str(bot.bot_root / "translations"))
    manager = _load(bot, PingCommand, AdvertCommand)
    for i in range(30):
        name = f"café{i:02d}"
        manager.commands[name] = SimpleNamespace(name=name, keywords=[name])
    message = mock_message("help ping", is_dm=is_dm)
    ((_, text),) = manager.check_keywords(message)
    assert len(text.encode()) <= manager.get_max_message_length(message)
    assert text == manager.commands["help"].get_specific_help("ping", message)
    header = bot.translator.translate("commands.help.unknown", command="ping", available="")
    assert text.startswith(header)
    shown, count = text[len(header):].split(" (")
    visible = (["advert"] if is_dm else []) + [f"café{i:02d}" for i in range(30)] + ["cmd", "help"]
    names = shown.split(", ")
    assert names == visible[:len(names)]
    assert count == f"{len(visible) - len(names)} more)"


def test_long_unknown_request_cannot_force_a_second_channel_message(bot):
    manager = _load(bot, PingCommand, AdvertCommand)
    message = mock_message("help " + "é" * 68)
    ((_, text),) = manager.check_keywords(message)
    assert len(text.encode()) <= manager.get_max_message_length(message)
    assert "ping" in text and "advert" not in text


def test_unknown_command_name_is_literal_even_when_it_looks_like_a_placeholder(bot):
    manager = _load(bot, PingCommand)
    ((_, text),) = manager.check_keywords(mock_message("help {connection_info}"))
    assert "{connection_info}" in text


def test_help_still_expands_a_plugins_own_placeholders(bot):
    manager = _load(bot, PingCommand)
    manager.commands["ping"].get_help_text = Mock(return_value="Hi {sender}")
    ((_, text),) = manager.check_keywords(mock_message("help ping"))
    assert "Hi TestUser" in text


def test_small_channel_budget_keeps_the_list_when_the_usage_hint_wont_fit(bot):
    bot.config["Bot"]["bot_name"] = "é" * 64
    manager = _load(bot, PingCommand, AdvertCommand)
    message = mock_message("help all")
    ((_, text),) = manager.check_keywords(message)
    assert text == "cmd, help, ping"
    assert len(text.encode()) <= manager.get_max_message_length(message)


def test_unknown_help_without_visible_plugins_does_not_invent_suggestions(bot):
    manager = _load(bot)
    manager.commands.clear()
    result = manager.get_help_for_command("unknown", mock_message("help unknown"))
    assert result == "commands.help.unknown available= command=unknown"


def test_filtered_count_and_utf8_size_when_replies_are_full(bot):
    manager = _load(bot, PingCommand, SportsCommand)
    manager.commands["sports"].sports_enabled = False
    manager.commands["météo"] = SimpleNamespace(name="météo", keywords=["météo"])
    manager.keywords = {}
    # The next name would fit by itself, but would leave no space for the count.
    help_text = manager.commands["help"].get_available_commands_list(max_length=15)
    assert help_text == "cmd (3 more)"
    compact = manager.commands["cmd"]._get_commands_list(max_length=35)
    assert compact == "Available commands: ping (3 more)"
    assert len(compact.encode()) <= 35
    # The unabridged list fits in characters, but is two bytes over the radio budget.
    whole = "cmd, help, météo, ping"
    bounded = manager.commands["help"].get_available_commands_list(max_length=len(whole))
    assert bounded == "cmd, help (2 more)"
    assert len(bounded.encode()) <= len(whole)
