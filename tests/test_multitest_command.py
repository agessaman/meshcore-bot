"""Tests for modules.commands.multitest_command — pure logic and reply rendering."""

import configparser
from unittest.mock import MagicMock, Mock

from modules.commands.multitest_command import (
    MultitestCommand,
    _condense_path_lines,
    _decode_legacy_escapes,
    _parse_condense_paths_mode,
    _path_to_tokens,
    _template_engine,
)
from tests.conftest import mock_message

_INTER = "\u251c"
_LAST = "\u2514"
_INDENT = "\u3000"  # 　 before nested ├/└
_CHILD_INTER = f"{_INDENT}{_INTER} "
_CHILD_LAST = f"{_INDENT}{_LAST} "
_CORNER = "\u2510"  # ┐ after common path
_NEST_COL = "  "  # nested continuation (ASCII spaces; not U+2502 — saves UTF-8 bytes on mesh)


def _make_bot():
    bot = MagicMock()
    bot.logger = Mock()
    config = configparser.ConfigParser()
    config.add_section("Bot")
    config.set("Bot", "bot_name", "TestBot")
    config.add_section("Channels")
    config.set("Channels", "monitor_channels", "general")
    config.set("Channels", "respond_to_dms", "true")
    config.add_section("Keywords")
    config.add_section("Multitest_Command")
    config.set("Multitest_Command", "enabled", "true")
    bot.config = config
    bot.translator = MagicMock()
    bot.translator.translate = Mock(side_effect=lambda key, **kw: key)
    bot.command_manager = MagicMock()
    bot.command_manager.monitor_channels = ["general"]
    bot.prefix_hex_chars = 2
    return bot


class TestExtractPathFromRfData:
    """Tests for extract_path_from_rf_data."""

    def setup_method(self):
        self.cmd = MultitestCommand(_make_bot())

    def test_no_routing_info_returns_none(self):
        result = self.cmd.extract_path_from_rf_data({})
        assert result is None

    def test_empty_routing_info_returns_none(self):
        result = self.cmd.extract_path_from_rf_data({"routing_info": {}})
        assert result is None

    def test_path_nodes_extracted(self):
        rf_data = {
            "routing_info": {
                "path_nodes": ["01", "7a", "55"]
            }
        }
        result = self.cmd.extract_path_from_rf_data(rf_data)
        assert result == "01,7a,55"

    def test_path_hex_fallback(self):
        rf_data = {
            "routing_info": {
                "path_nodes": [],
                "path_hex": "017a55",
                "bytes_per_hop": 1
            }
        }
        result = self.cmd.extract_path_from_rf_data(rf_data)
        assert result is not None
        assert "01" in result

    def test_invalid_nodes_skipped(self):
        rf_data = {
            "routing_info": {
                "path_nodes": ["01", "zz", "55"]
            }
        }
        result = self.cmd.extract_path_from_rf_data(rf_data)
        # zz is invalid hex, should be excluded
        if result:
            assert "zz" not in result


class TestExtractPathFromMessage:
    """Tests for extract_path_from_message."""

    def setup_method(self):
        self.cmd = MultitestCommand(_make_bot())

    def test_no_path_returns_none(self):
        msg = mock_message(content="multitest", path=None)
        msg.routing_info = None
        result = self.cmd.extract_path_from_message(msg)
        assert result is None

    def test_direct_returns_none(self):
        msg = mock_message(content="multitest", path="Direct")
        msg.routing_info = None
        result = self.cmd.extract_path_from_message(msg)
        assert result is None

    def test_zero_hops_returns_none(self):
        msg = mock_message(content="multitest", path="0 hops")
        msg.routing_info = None
        result = self.cmd.extract_path_from_message(msg)
        assert result is None

    def test_comma_path_extracted(self):
        msg = mock_message(content="multitest", path="01,7a,55")
        msg.routing_info = None
        result = self.cmd.extract_path_from_message(msg)
        assert result is not None
        assert "01" in result

    def test_routing_info_path_preferred(self):
        msg = mock_message(content="multitest", path="01,7a")
        msg.routing_info = {
            "path_length": 2,
            "path_nodes": ["7a", "55"],
            "bytes_per_hop": None
        }
        result = self.cmd.extract_path_from_message(msg)
        # routing_info is preferred
        assert result is not None


class TestMatchesKeyword:
    """Tests for matches_keyword."""

    def setup_method(self):
        self.cmd = MultitestCommand(_make_bot())

    def test_multitest_matches(self):
        assert self.cmd.matches_keyword(mock_message(content="multitest")) is True

    def test_mt_matches(self):
        assert self.cmd.matches_keyword(mock_message(content="mt")) is True

    def test_exclamation_prefix(self):
        assert self.cmd.matches_keyword(mock_message(content="!multitest")) is True

    def test_other_does_not_match(self):
        assert self.cmd.matches_keyword(mock_message(content="ping")) is False


class TestCondensePathLines:
    """Tests for _condense_path_lines."""

    def test_meshed_up_style_strict_prefix_and_branches(self):
        """Four unique paths → four endpoints (flat); no ``...`` for the shorter ``cd`` route."""
        paths = sorted(
            [
                "e6,0c,85,82,28,1a,cd,7e,01",
                "e6,0c,85,82,28,1a,cd,7e,7a",
                "e6,0c,85,82,28,1a,cd,7e,7a,09",
                "e6,0c,85,82,28,1a,cd",
            ]
        )
        out = _condense_path_lines(paths, "flat")
        expected = "\n".join(
            [
                f"e6,0c,85,82,28,1a {_CORNER}",
                f"{_INTER} cd,7e,01",
                f"{_INTER} cd,7e,7a",
                f"{_CHILD_LAST}09",
                f"{_LAST} cd",
            ]
        )
        assert out == expected

    def test_nested_two_paths_one_hop_shorter_no_spurious_corner(self):
        """``7a,e0`` vs ``7a`` must not render ``├ 7a,e0 ┐`` / ``├  ┐`` (inner2 merge bug)."""
        paths = sorted(["12,b0,2a,e8,7a,e0", "12,b0,2a,e8,7a"])
        out = _condense_path_lines(paths, "nested")
        assert "┐" not in out.split("\n", 2)[1]  # second line is a sibling branch, not ``… ┐``
        assert "├  ┐" not in out
        assert "7a,e0" in out and out.count("7a") >= 2

    def test_meshed_up_nested_layout(self):
        paths = sorted(
            [
                "e6,0c,85,82,28,1a,cd,7e,01",
                "e6,0c,85,82,28,1a,cd,7e,7a",
                "e6,0c,85,82,28,1a,cd,7e,7a,09",
                "e6,0c,85,82,28,1a,cd",
            ]
        )
        out = _condense_path_lines(paths, "nested")
        expected = "\n".join(
            [
                f"e6,0c,85,82,28,1a {_CORNER}",
                f"{_INTER} cd,7e {_CORNER}",
                f"{_NEST_COL}{_INTER} 01",
                f"{_NEST_COL}{_INTER} 7a",
                f"{_NEST_COL}{_CHILD_LAST}09",
                f"{_LAST} cd",
            ]
        )
        assert out == expected

    def test_nested_shorter_route_same_hop_no_duplicate_last_row(self):
        """One path ends at ``e0``; others go ``e0,01`` / ``e0,1e`` / ``e0,cc`` — no second ``└ e0``."""
        paths = sorted(
            [
                "d0,ab,86,e0",
                "d0,ab,86,e0,01",
                "d0,ab,86,e0,1e",
                "d0,ab,86,e0,cc",
            ]
        )
        out = _condense_path_lines(paths, "nested")
        assert out.count("e0") == 1
        assert out == "\n".join(
            [
                f"d0,ab,86 {_CORNER}",
                f"{_INTER} e0",
                f"{_NEST_COL}{_INTER} 01",
                f"{_NEST_COL}{_INTER} 1e",
                f"{_NEST_COL}{_LAST} cc",
            ]
        )

    def test_nested_inner2_merge_trunk_no_corner_when_route_ends_at_main(self):
        """``0101`` vs ``0101,0970`` vs ``0101,0970,1ed6``: inner2 merge must not use ``├ … ┐`` on the trunk."""
        paths = sorted(
            [
                "d3a0,27cf,d261,cdf1,7e76,0101",
                "d3a0,27cf,d261,cdf1,7e76,0101,0970",
                "d3a0,27cf,d261,cdf1,7e76,0101,0970,1ed6",
            ]
        )
        out = _condense_path_lines(paths, "nested")
        assert out == "\n".join(
            [
                f"d3a0,27cf,d261,cdf1,7e76 {_CORNER}",
                f"{_INTER} 0101,0970",
                f"{_NEST_COL}{_LAST} 1ed6",
                f"{_LAST} 0101",
            ]
        )

    def test_nested_disjoint_first_hops_group_e0ee_under_trunk(self):
        """No shared LCP across all suffixes → split by first hop; ``e0ee`` subtree nests ``1ed6``/``cc5d``."""
        paths = sorted(
            [
                "b007,2a6c,e863,7e76,0101",
                "b007,2a6c,e863,7e76,21cc,0970",
                "b007,2a6c,e863,7e76,e0ee",
                "b007,2a6c,e863,7e76,e0ee,1ed6",
                "b007,2a6c,e863,7e76,e0ee,cc5d",
            ]
        )
        out = _condense_path_lines(paths, "nested")
        assert out == "\n".join(
            [
                f"b007,2a6c,e863,7e76 {_CORNER}",
                f"{_INTER} 0101",
                f"{_INTER} 21cc,0970",
                f"{_INTER} e0ee",
                f"{_NEST_COL}{_INTER} 1ed6",
                f"{_NEST_COL}{_LAST} cc5d",
            ]
        )

    def test_shared_prefix_no_strict_prefix_truncation(self):
        paths = sorted(
            [
                "aa,bb,cc",
                "aa,bb,cc,dd",
                "aa,bb,cc,ee",
            ]
        )
        out = _condense_path_lines(paths, "flat")
        expected = "\n".join(
            [
                f"aa,bb {_CORNER}",
                f"{_INTER} cc,dd",
                f"{_INTER} cc,ee",
                f"{_LAST} cc",
            ]
        )
        assert out == expected

    def test_one_path_ends_at_lcp_other_extends(self):
        """Shorter LCP so both 0101 and 0101,0970 appear as branches, not one hidden on the trunk."""
        paths = sorted(["cdf1,7e76,0101", "cdf1,7e76,0101,0970"])
        out = _condense_path_lines(paths, "flat")
        expected = "\n".join(
            [
                f"cdf1,7e76 {_CORNER}",
                f"{_INTER} 0101",
                f"{_LAST} 0101,0970",
            ]
        )
        assert out == expected

    def test_overlapping_suffix_branches_under_common_prefix(self):
        paths = sorted(
            [
                "cdf119,860cca,010101",
                "cdf119,860cca,e0eed9",
                "cdf119,860cca,e0eed9,1ed612",
            ]
        )
        out = _condense_path_lines(paths, "flat")
        expected = "\n".join(
            [
                f"cdf119,860cca {_CORNER}",
                f"{_INTER} 010101",
                f"{_INTER} e0eed9",
                f"{_CHILD_LAST}1ed612",
            ]
        )
        assert out == expected

    def test_divergent_routes_with_shared_mid_prefix(self):
        """TRM-style: in-group LCP 13,01 so 1e nests; 83,09 stays its own branch."""
        paths = sorted(["41,96,13,01", "41,96,13,01,1e", "41,96,83,09"])
        out = _condense_path_lines(paths, "flat")
        expected = "\n".join(
            [
                f"41,96 {_CORNER}",
                f"{_INTER} 13,01",
                f"{_INTER} 13,01,1e",
                f"{_LAST} 83,09",
            ]
        )
        assert out == expected

    def test_shared_second_hop_not_shown_as_endpoint(self):
        """W7ZOO-style: 96,e0 shared by all variants; endpoints are 01,09,1e and fc,7a — not 96."""
        paths = sorted(
            [
                "cc,fe,17,b3,7e,96,e0",
                "cc,fe,17,b3,7e,96,e0,01",
                "cc,fe,17,b3,7e,96,e0,09",
                "cc,fe,17,b3,7e,96,e0,1e",
                "cc,fe,17,b3,7e,fc,7a",
            ]
        )
        out = _condense_path_lines(paths, "flat")
        expected = "\n".join(
            [
                f"cc,fe,17,b3,7e {_CORNER}",
                f"{_INTER} 96,e0,01",
                f"{_INTER} 96,e0,09",
                f"{_INTER} 96,e0,1e",
                f"{_INTER} 96,e0",
                f"{_LAST} fc,7a",
            ]
        )
        assert out == expected

    def test_mixed_first_hops_nest_per_group(self):
        """Ill Eagle-style: 01 vs 01,1e share a group; 09 and e0 are separate top-level branches."""
        paths = sorted(
            [
                "e2,ab,1f,ef,55,21,01",
                "e2,ab,1f,ef,55,21,01,1e",
                "e2,ab,1f,ef,55,21,09",
                "e2,ab,1f,ef,55,21,e0",
            ]
        )
        out = _condense_path_lines(paths, "flat")
        expected = "\n".join(
            [
                f"e2,ab,1f,ef,55,21 {_CORNER}",
                f"{_INTER} 01",
                f"{_CHILD_LAST}1e",
                f"{_INTER} 09",
                f"{_LAST} e0",
            ]
        )
        assert out == expected

    def test_shorter_path_one_extra_hop_still_trees(self):
        """860cca vs 860cca,010101: shrink trunk so both show as branches."""
        paths = sorted(
            [
                "d38a05,c4a86a,067b75,cafee0,1ffbd6,e8154b,860cca,010101",
                "d38a05,c4a86a,067b75,cafee0,1ffbd6,e8154b,860cca",
            ]
        )
        out = _condense_path_lines(paths, "flat")
        expected = "\n".join(
            [
                f"d38a05,c4a86a,067b75,cafee0,1ffbd6,e8154b {_CORNER}",
                f"{_INTER} 860cca",
                f"{_LAST} 860cca,010101",
            ]
        )
        assert out == expected

    def test_shared_hop_then_horiz_continuations(self):
        """Flat layout: full suffix per branch row including shared hop (e0eed9)."""
        paths = sorted(
            [
                "d38a05,479198,a837bc,7e7662,e0eed9",
                "d38a05,479198,a837bc,7e7662,e0eed9,010101",
                "d38a05,479198,a837bc,7e7662,e0eed9,0970d6",
                "d38a05,479198,a837bc,7e7662,e0eed9,1ed612",
                "d38a05,479198,a837bc,7e7662,e0eed9,f",
            ]
        )
        out = _condense_path_lines(paths, "flat")
        expected = "\n".join(
            [
                f"d38a05,479198,a837bc,7e7662 {_CORNER}",
                f"{_INTER} e0eed9,010101",
                f"{_INTER} e0eed9,0970d6",
                f"{_INTER} e0eed9,1ed612",
                f"{_INTER} e0eed9,f",
                f"{_LAST} e0eed9",
            ]
        )
        assert out == expected

    def test_disjoint_first_hop_groups_with_brackets(self):
        paths = sorted(["a,b", "c,d"])
        out = _condense_path_lines(paths, "flat")
        expected = "\n".join(["[a,b]", "[c,d]"])
        assert out == expected

    def test_single_path_unchanged(self):
        assert _condense_path_lines(["a,b,c"], "flat") == "a,b,c"

    def test_path_to_tokens_strips_trailing_empty_segment(self):
        assert _path_to_tokens("e6,0c,cd,") == ["e6", "0c", "cd"]


class TestCanExecute:
    """Tests for can_execute."""

    def test_enabled(self):
        bot = _make_bot()
        cmd = MultitestCommand(bot)
        msg = mock_message(content="multitest", channel="general")
        assert cmd.can_execute(msg) is True

    def test_disabled(self):
        bot = _make_bot()
        bot.config.set("Multitest_Command", "enabled", "false")
        cmd = MultitestCommand(bot)
        msg = mock_message(content="multitest", channel="general")
        assert cmd.can_execute(msg) is False

    def test_condense_paths_defaults_flat(self):
        cmd = MultitestCommand(_make_bot())
        assert cmd.condense_paths_mode == "flat"
        assert cmd.condense_paths is True

    def test_condense_paths_off_from_config(self):
        bot = _make_bot()
        bot.config.set("Multitest_Command", "condense_paths", "false")
        cmd = MultitestCommand(bot)
        assert cmd.condense_paths_mode == "off"
        assert cmd.condense_paths is False

    def test_condense_paths_true_from_config(self):
        bot = _make_bot()
        bot.config.set("Multitest_Command", "condense_paths", "true")
        cmd = MultitestCommand(bot)
        assert cmd.condense_paths_mode == "flat"
        assert cmd.condense_paths is True

    def test_condense_paths_nested_from_config(self):
        bot = _make_bot()
        bot.config.set("Multitest_Command", "condense_paths", "nested")
        cmd = MultitestCommand(bot)
        assert cmd.condense_paths_mode == "nested"
        assert cmd.condense_paths is True


class TestParseCondensePathsMode:
    def test_aliases(self):
        assert _parse_condense_paths_mode("false") == "off"
        assert _parse_condense_paths_mode("TRUE") == "flat"
        assert _parse_condense_paths_mode("nested") == "nested"
        assert _parse_condense_paths_mode("flat") == "flat"


class TestTemplateEngine:
    """Piped only on piped syntax, and never beside syntax only str.format reads."""

    def test_plain_placeholders_stay_on_str_format(self):
        assert _template_engine("@[{sender}] found {path_count} unique path(s):\\n{paths}") == "format"
        assert _template_engine("{packet_hash}") == "format"

    def test_filter_or_quoted_literal_selects_piped(self):
        assert _template_engine("{paths|pathbytes_min:2}") == "piped"
        assert _template_engine('{packet_hash|if_notempty:"#{packet_hash}"}') == "piped"
        assert _template_engine('{"Paths: {path_count}"}') == "piped"
        assert _template_engine("{ packet_hash | shorten }") == "piped"

    def test_legacy_syntax_keeps_str_format_even_with_a_filter(self):
        assert _template_engine("{{x}} {paths|shorten}") == "format"
        assert _template_engine("{path_count:03d} {paths|shorten}") == "format"
        assert _template_engine("{paths!r} {paths|shorten}") == "format"
        assert _template_engine("{sender[0]} {paths|shorten}") == "format"
        assert _template_engine("\\u00e9 {paths|shorten}") == "format"

    def test_legacy_escape_decoding(self):
        assert _decode_legacy_escapes("a\\nb\\u00e9") == "a\nbé"
        # A non-latin-1 character no longer stops the decoding.
        assert _decode_legacy_escapes("🛰\\n{paths}") == "🛰\n{paths}"
        # A dangling backslash is left as written, as before.
        assert _decode_legacy_escapes("end\\") == "end\\"


class TestRenderReply:
    """The reply template: str.format as before, piped when it asks for filters."""

    def _cmd(self, response_format=None):
        bot = _make_bot()
        if response_format is not None:
            bot.config.set("Multitest_Command", "response_format", response_format)
        return MultitestCommand(bot)

    def _message(self):
        return mock_message(
            content="mt",
            sender_id="Alice",
            hops=2,
            snr=9.5,
            rssi=-98,
            routing_info={
                "path_length": 2,
                "path_nodes": ["a1b2", "c3d4"],
                "bytes_per_hop": 2,
                "packet_hash": "3F2A9C1B7E4D0A65",
            },
        )

    async def _render(self, cmd, message=None, paths_text="a1b2,c3d4\na1b2,e5f6", path_count=2):
        """Render the configured template the way execute() does."""
        if cmd.response_format:
            template, engine = cmd.response_format, cmd.response_engine
        else:
            template, engine = cmd.DEFAULT_FORMAT, "piped"
        return await cmd._render_reply(
            message or self._message(),
            template,
            paths_text=paths_text,
            path_count=path_count,
            listening_duration=6,
            engine=engine,
        )

    async def test_blank_config_renders_the_default_format(self):
        cmd = self._cmd()
        assert cmd.response_format is None
        assert await self._render(cmd) == "Paths(2):\na1b2,c3d4\na1b2,e5f6"

    # --- str.format, as response_format always rendered -----------------------

    async def test_existing_template_renders_as_before(self):
        cmd = self._cmd("@[{sender}] found {path_count} unique path(s):\\n{paths}")
        assert cmd.response_engine == "format"
        assert await self._render(cmd) == "@[Alice] found 2 unique path(s):\na1b2,c3d4\na1b2,e5f6"

    async def test_format_spec_still_applies(self):
        cmd = self._cmd("{path_count:03d} in {listening_duration}s")
        assert await self._render(cmd) == "002 in 6s"

    async def test_doubled_braces_are_still_literal(self):
        cmd = self._cmd("{{{path_count}}}")
        assert await self._render(cmd) == "{2}"

    async def test_unknown_placeholder_still_sends_the_default(self):
        cmd = self._cmd("{path_count} via {nope}")
        assert await self._render(cmd) == "Paths(2):\na1b2,c3d4\na1b2,e5f6"

    async def test_unicode_escape_still_decoded(self):
        cmd = self._cmd("caf\\u00e9 {path_count}")
        assert await self._render(cmd) == "café 2"

    async def test_escapes_decoded_beside_a_non_latin1_character(self):
        """The old strict latin-1 route raised here and left \\n literal."""
        cmd = self._cmd("🛰\\n{paths}")
        assert cmd.response_format == "🛰\n{paths}"

    async def test_message_placeholders_without_filters(self):
        cmd = self._cmd("{hops_label} | {path} | {snr} | {packet_hash}")
        assert cmd.response_engine == "format"
        assert await self._render(cmd) == "2 hops | a1b2,c3d4 (2 hops) | 9.5 | 3F2A9C1B7E4D0A65"

    # --- piped, opted into by its syntax --------------------------------------

    async def test_filters_gate_a_clause(self):
        cmd = self._cmd('{path_count}{packet_hash|if_notempty:"#{packet_hash}"|prefix_if_nonempty: }')
        assert cmd.response_engine == "piped"
        assert await self._render(cmd) == "2 #3F2A9C1B7E4D0A65"

    async def test_pathbytes_min_clears_on_a_one_byte_path(self):
        cmd = self._cmd("{path_count}{paths|pathbytes_min:2|prefix_if_nonempty: }")
        message = mock_message(
            content="mt", sender_id="Alice", hops=2,
            routing_info={"path_length": 2, "path_nodes": ["a1", "c3"], "bytes_per_hop": 1},
        )
        assert await self._render(cmd, message, paths_text="a1,c3", path_count=1) == "1"

    async def test_unknown_placeholder_in_a_piped_template_renders_as_nothing(self):
        cmd = self._cmd("{path_count|prefix_if_nonempty:n=} via {nope}")
        assert await self._render(cmd) == "n=2 via "

    async def test_piped_escape_sequences_decoded_from_config(self):
        cmd = self._cmd('"@[{sender}]\\n{paths|prefix_if_nonempty:>}"')
        assert cmd.response_engine == "piped"
        assert cmd.response_format == "@[{sender}]\n{paths|prefix_if_nonempty:>}"

    async def test_mixed_syntax_stays_on_str_format_and_warns(self):
        cmd = self._cmd("{path_count:03d} {paths|shorten}")
        assert cmd.response_engine == "format"
        cmd.logger.warning.assert_called_once()
        # str.format cannot read the filter, so the default goes out, as it did.
        assert await self._render(cmd) == "Paths(2):\na1b2,c3d4\na1b2,e5f6"
