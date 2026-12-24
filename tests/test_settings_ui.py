"""Tests for the plugin settings UI stack.

Covers modules/ini_writer.py (comment-preserving INI writes),
modules/settings_schema.py (validation + view assembly),
modules/settings_store.py (INI backend), and the /api/plugins endpoints.
"""

from __future__ import annotations

import configparser
import json
import re
from pathlib import Path
from unittest.mock import patch

import pytest

from modules.ini_writer import backup_config, update_ini_values
from modules.managed_keys import MANAGED_KEYS_ENV
from modules.settings_schema import (
    _assemble_entry,
    _read_typed,
    build_plugin_settings_view,
    read_enabled,
    read_section_items,
    section_own_items,
    to_config_string,
    validate_field,
)
from modules.settings_store import ConfigIniStore, get_settings_store

# ---------------------------------------------------------------------------
# ini_writer
# ---------------------------------------------------------------------------

SAMPLE_INI = """\
# Top comment stays
[Bot]
; bot name comment
bot_name = MeshCoreBot
rate_limit_seconds = 10

[Weather]
default_state = WA
"""


class TestUpdateIniValues:
    def _write(self, tmp_path: Path, text: str = SAMPLE_INI) -> Path:
        p = tmp_path / "config.ini"
        p.write_text(text, encoding="utf-8")
        return p

    def test_change_existing_value_preserves_comments(self, tmp_path):
        p = self._write(tmp_path)
        result = update_ini_values(str(p), {"Bot": {"rate_limit_seconds": "5"}})
        text = p.read_text(encoding="utf-8")
        assert "rate_limit_seconds = 5" in text
        assert "# Top comment stays" in text
        assert "; bot name comment" in text
        assert ("Bot", "rate_limit_seconds") in result["changed"]

    def test_filling_empty_spaced_value_keeps_a_space(self, tmp_path):
        p = self._write(tmp_path, "[Connection]\nhostname =\n")
        update_ini_values(str(p), {"Connection": {"hostname": "radio.local"}})
        assert p.read_text(encoding="utf-8") == "[Connection]\nhostname = radio.local\n"

    def test_unchanged_value_not_reported_changed(self, tmp_path):
        p = self._write(tmp_path)
        result = update_ini_values(str(p), {"Bot": {"bot_name": "MeshCoreBot"}})
        assert result["changed"] == []

    def test_new_key_appended_to_existing_section(self, tmp_path):
        p = self._write(tmp_path)
        result = update_ini_values(str(p), {"Bot": {"new_key": "42"}})
        cfg = configparser.ConfigParser()
        cfg.read(p, encoding="utf-8")
        assert cfg.get("Bot", "new_key") == "42"
        # Must land in [Bot], not [Weather].
        assert not cfg.has_option("Weather", "new_key")
        assert ("Bot", "new_key") in result["added"]

    def test_new_section_appended_at_eof(self, tmp_path):
        p = self._write(tmp_path)
        result = update_ini_values(str(p), {"Brand_New": {"alpha": "1"}})
        cfg = configparser.ConfigParser()
        cfg.read(p, encoding="utf-8")
        assert cfg.get("Brand_New", "alpha") == "1"
        assert "Brand_New" in result["created_sections"]

    def test_delete_key(self, tmp_path):
        p = self._write(tmp_path)
        result = update_ini_values(str(p), {}, deletes={"Weather": ["default_state"]})
        cfg = configparser.ConfigParser()
        cfg.read(p, encoding="utf-8")
        assert not cfg.has_option("Weather", "default_state")
        assert ("weather", "default_state") in result["removed"]

    def test_case_insensitive_section_and_key_match(self, tmp_path):
        p = self._write(tmp_path)
        update_ini_values(str(p), {"bot": {"BOT_NAME": "Zed"}})
        cfg = configparser.ConfigParser()
        cfg.read(p, encoding="utf-8")
        assert cfg.get("Bot", "bot_name") == "Zed"
        # No duplicate key line was appended.
        assert p.read_text(encoding="utf-8").lower().count("bot_name") == 1

    def test_backup_created(self, tmp_path):
        p = self._write(tmp_path)
        result = update_ini_values(str(p), {"Bot": {"bot_name": "X"}})
        assert Path(result["backup_path"]).exists()
        assert "config.ini.bak." in result["backup_path"]

    def test_value_with_percent_survives(self, tmp_path):
        """'%' must round-trip: cron/strftime values would break interpolation."""
        p = self._write(tmp_path)
        update_ini_values(str(p), {"Bot": {"fmt": "%H:%M"}})
        raw = configparser.RawConfigParser()
        raw.read(p, encoding="utf-8")
        assert raw.get("Bot", "fmt") == "%H:%M"

    def test_noop_returns_empty_summary(self, tmp_path):
        p = self._write(tmp_path)
        before = p.read_text(encoding="utf-8")
        result = update_ini_values(str(p), {})
        assert result["backup_path"] == ""
        assert p.read_text(encoding="utf-8") == before

    def test_backup_prune_keeps_bounded_count(self, tmp_path):
        p = self._write(tmp_path)
        for i in range(25):
            # Distinct timestamps not guaranteed; emulate by naming manually.
            (tmp_path / f"config.ini.bak.20260101-{i:06d}").write_text("x")
        backup_config(str(p))
        backups = list(tmp_path.glob("config.ini.bak.*"))
        assert len(backups) <= 20


# ---------------------------------------------------------------------------
# settings_schema.validate_field
# ---------------------------------------------------------------------------

class TestValidateField:
    def test_bool_accepts_configparser_forms(self):
        f = {"key": "x", "type": "bool"}
        for raw, expected in [("true", True), ("no", False), ("1", True), ("off", False)]:
            ok, val, err = validate_field(f, raw)
            assert ok and val is expected and err is None

    def test_bool_rejects_garbage(self):
        ok, _, err = validate_field({"key": "x", "type": "bool", "label": "Flag"}, "maybe")
        assert not ok and "Flag" in err

    def test_int_bounds(self):
        f = {"key": "x", "type": "int", "min": 1, "max": 10}
        assert validate_field(f, "5")[0]
        assert not validate_field(f, "0")[0]
        assert not validate_field(f, "11")[0]
        assert not validate_field(f, "abc")[0]

    def test_empty_optional_returns_default(self):
        f = {"key": "x", "type": "int", "default": 7}
        ok, val, _ = validate_field(f, "")
        assert ok and val == 7

    def test_empty_required_fails(self):
        ok, _, err = validate_field({"key": "x", "type": "str", "required": True, "label": "Name"}, "")
        assert not ok and "required" in err

    def test_enum_membership(self):
        f = {"key": "x", "type": "enum", "options": [{"value": "a"}, {"value": "b"}]}
        assert validate_field(f, "a") == (True, "a", None)
        assert not validate_field(f, "c")[0]

    def test_list_split_and_pattern(self):
        f = {"key": "x", "type": "list", "pattern": r"[a-z]+"}
        ok, val, _ = validate_field(f, "abc, def")
        assert ok and val == ["abc", "def"]
        assert not validate_field(f, "abc, 123")[0]

    def test_str_pattern(self):
        f = {"key": "x", "type": "str", "pattern": r"[0-9a-f]{4}"}
        assert validate_field(f, "beef")[0]
        assert not validate_field(f, "zzzz")[0]

    def test_to_config_string_bool_and_list(self):
        assert to_config_string({"type": "bool"}, True) == "true"
        assert to_config_string({"type": "list"}, ["a", "b"]) == "a, b"

    def test_password_validates_like_str(self):
        f = {"key": "x", "type": "password", "pattern": r"[0-9a-f]{4}"}
        assert validate_field(f, "beef")[0]
        assert not validate_field(f, "zzzz")[0]

    def test_password_required_empty_fails(self):
        ok, _, err = validate_field(
            {"key": "x", "type": "password", "required": True, "label": "API Password"}, ""
        )
        assert not ok and "required" in err

    def test_password_to_config_string(self):
        assert to_config_string({"type": "password"}, "s3cret") == "s3cret"


# ---------------------------------------------------------------------------
# settings_schema.read_enabled — legacy aliases
# ---------------------------------------------------------------------------

class TestReadEnabled:
    def test_canonical_key_wins(self):
        cfg = configparser.ConfigParser()
        cfg.add_section("Joke_Command")
        cfg.set("Joke_Command", "enabled", "false")
        assert read_enabled(cfg, "Joke_Command", True) is False

    def test_legacy_jokes_alias(self):
        cfg = configparser.ConfigParser()
        cfg.add_section("Jokes")
        cfg.set("Jokes", "joke_enabled", "false")
        assert read_enabled(cfg, "Joke_Command", True) is False

    def test_default_when_absent(self):
        cfg = configparser.ConfigParser()
        assert read_enabled(cfg, "Anything_Command", True) is True
        assert read_enabled(cfg, "SomeService", False) is False


# ---------------------------------------------------------------------------
# settings_schema.build_plugin_settings_view
# ---------------------------------------------------------------------------

class TestBuildView:
    @pytest.fixture(scope="class")
    def view(self):
        cfg = configparser.ConfigParser()
        return build_plugin_settings_view(cfg)

    def _entry(self, view, kind, name):
        return next((e for e in view if e["kind"] == kind and e["name"] == name), None)

    def test_discovers_commands_and_services(self, view):
        kinds = {e["kind"] for e in view}
        assert kinds == {"command", "service"}
        assert len(view) > 20

    def test_optin_commands_show_disabled_by_default(self, view):
        """The Plugins page must match each command's runtime default."""
        for name in ("announcements", "greeter", "hacker"):
            entry = self._entry(view, "command", name)
            assert entry is not None
            assert entry["enabled"] is False, f"{name} should default to disabled"

    @pytest.mark.parametrize("key", ["enabled", "hacker_enabled"])
    def test_hacker_respects_explicit_opt_in(self, key):
        cfg = configparser.ConfigParser()
        cfg["Hacker_Command"] = {key: "true"}
        entry = self._entry(build_plugin_settings_view(cfg), "command", "hacker")
        assert entry["enabled"] is True

    def test_regular_command_defaults_enabled(self, view):
        entry = self._entry(view, "command", "ping")
        assert entry is not None and entry["enabled"] is True

    def test_services_default_disabled(self, view):
        assert all(e["enabled"] is False for e in view if e["kind"] == "service")

    def test_every_command_gets_channels_field(self, view):
        for e in view:
            if e["kind"] == "command":
                assert any(f["key"].lower() == "channels" for f in e["fields"]), (
                    f"{e['name']} is missing the injected channels field"
                )

    def test_builtin_commands_and_services_are_base_source(self, view):
        ping = self._entry(view, "command", "ping")
        earthquake = self._entry(view, "service", "earthquake")
        assert ping is not None and ping["source"] == "base"
        assert earthquake is not None and earthquake["source"] == "base"

    def test_matrix_bridge_exposes_a_masked_password_token(self, view):
        entry = self._entry(view, "service", "matrixbridge")
        assert entry is not None
        assert entry["section"] == "MatrixBridge"
        token = next(f for f in entry["fields"] if f["key"] == "access_token")
        assert token["type"] == "password"
        assert token["value"] == ""
        assert token["has_value"] is False
        dynamic = next(
            d for d in entry["dynamic_sections"] if d["section"] == "MatrixBridge"
        )
        assert dynamic["key_prefix"] == "bridge."


class TestBuildViewLocalCommandSource:
    """Local commands (discovered via _discover_local_classes) must be tagged
    source='local' so the web viewer's save endpoint writes to the local
    config overlay instead of the base config.ini."""

    def test_local_command_gets_local_source(self, tmp_path):
        local_dir = tmp_path / "local_commands"
        local_dir.mkdir()
        (local_dir / "dummy_command.py").write_text(
            "from modules.commands.base_command import BaseCommand\n\n"
            "class DummyCommand(BaseCommand):\n"
            "    name = 'dummy'\n"
            "    keywords = ['dummy']\n\n"
            "    async def execute(self, message):\n"
            "        return None\n",
            encoding="utf-8",
        )
        cfg = configparser.ConfigParser()
        view = build_plugin_settings_view(cfg, local_commands_dir=str(local_dir))
        entry = next(
            (e for e in view if e["kind"] == "command" and e["name"] == "dummy"), None
        )
        assert entry is not None
        assert entry["source"] == "local"
        # Sanity: built-ins discovered in the same view stay 'base'.
        ping = next(
            (e for e in view if e["kind"] == "command" and e["name"] == "ping"), None
        )
        assert ping is not None and ping["source"] == "base"


class TestBuildViewLocalServiceSource:
    """Local services (discovered via _discover_local_classes) must be tagged
    source='local' so the web viewer's save endpoint writes to the local
    config overlay instead of the base config.ini."""

    def test_local_service_gets_local_source(self, tmp_path):
        local_dir = tmp_path / "local_services"
        local_dir.mkdir()
        (local_dir / "dummy_service.py").write_text(
            "from modules.service_plugins.base_service import BaseServicePlugin\n\n"
            "class DummyService(BaseServicePlugin):\n"
            "    name = 'dummy'\n\n"
            "    async def start(self):\n"
            "        return None\n\n"
            "    async def stop(self):\n"
            "        return None\n",
            encoding="utf-8",
        )
        cfg = configparser.ConfigParser()
        view = build_plugin_settings_view(cfg, local_services_dir=str(local_dir))
        entry = next(
            (e for e in view if e["kind"] == "service" and e["name"] == "dummy"), None
        )
        assert entry is not None
        assert entry["source"] == "local"
        # Sanity: built-ins discovered in the same view stay 'base'.
        earthquake = next(
            (e for e in view if e["kind"] == "service" and e["name"] == "earthquake"),
            None,
        )
        assert earthquake is not None and earthquake["source"] == "base"


class TestBuildViewLocalCommandAndServiceCoexist:
    """Local commands and local services can be discovered together in a
    single view build without interfering with each other."""

    def test_local_command_and_service_both_appear(self, tmp_path):
        local_commands_dir = tmp_path / "local_commands"
        local_commands_dir.mkdir()
        (local_commands_dir / "common.py").write_text(
            "PLUGIN_NAME = 'dummycmd'\n",
            encoding="utf-8",
        )
        (local_commands_dir / "dummy_command.py").write_text(
            "from modules.commands.base_command import BaseCommand\n"
            "from .common import PLUGIN_NAME\n\n"
            "class DummyCommand(BaseCommand):\n"
            "    name = PLUGIN_NAME\n"
            "    keywords = ['dummycmd']\n\n"
            "    async def execute(self, message):\n"
            "        return None\n",
            encoding="utf-8",
        )

        local_services_dir = tmp_path / "local_services"
        local_services_dir.mkdir()
        (local_services_dir / "common.py").write_text(
            "PLUGIN_NAME = 'dummysvc'\n",
            encoding="utf-8",
        )
        (local_services_dir / "dummy_service.py").write_text(
            "from modules.service_plugins.base_service import BaseServicePlugin\n"
            "from .common import PLUGIN_NAME\n\n"
            "class DummyService(BaseServicePlugin):\n"
            "    name = PLUGIN_NAME\n\n"
            "    async def start(self):\n"
            "        return None\n\n"
            "    async def stop(self):\n"
            "        return None\n",
            encoding="utf-8",
        )

        cfg = configparser.ConfigParser()
        view = build_plugin_settings_view(
            cfg,
            local_commands_dir=str(local_commands_dir),
            local_services_dir=str(local_services_dir),
        )

        command_entry = next(
            (e for e in view if e["kind"] == "command" and e["name"] == "dummycmd"),
            None,
        )
        service_entry = next(
            (e for e in view if e["kind"] == "service" and e["name"] == "dummysvc"),
            None,
        )
        assert command_entry is not None and command_entry["source"] == "local"
        assert service_entry is not None and service_entry["source"] == "local"

    def test_local_name_collisions_match_runtime_and_are_skipped(self, tmp_path):
        local_commands_dir = tmp_path / "local_commands"
        local_commands_dir.mkdir()
        (local_commands_dir / "ping_local.py").write_text(
            "from modules.commands.base_command import BaseCommand\n\n"
            "class PingLocalCommand(BaseCommand):\n"
            "    name = 'ping'\n"
            "    keywords = ['ping-local']\n\n"
            "    async def execute(self, message):\n"
            "        return None\n",
            encoding="utf-8",
        )

        view = build_plugin_settings_view(
            configparser.ConfigParser(),
            local_commands_dir=str(local_commands_dir),
            local_services_dir=str(tmp_path / "no-services"),
        )

        ping_entries = [
            entry
            for entry in view
            if entry["kind"] == "command" and entry["name"] == "ping"
        ]
        assert len(ping_entries) == 1
        assert ping_entries[0]["source"] == "base"


class TestBuildViewPasswordRedaction:
    """Password-typed fields must never leak their stored value to the UI;
    the view should only report whether one is currently set."""

    class _Dummy:
        settings_schema = [
            {"key": "api_password", "type": "password", "label": "API Password"},
        ]

    def _field(self, cfg, section="Dummy_Command"):
        entry = _assemble_entry(
            cfg,
            self._Dummy,
            kind="command",
            name="dummy",
            section=section,
            label="Dummy",
            description="",
            category="general",
            enabled_default=True,
            managed=frozenset(),
        )
        return next(f for f in entry["fields"] if f["key"] == "api_password")

    def test_password_value_is_blanked_and_has_value_true(self):
        """A password field with a stored value returns empty string + has_value=True."""
        cfg = configparser.ConfigParser()
        cfg.add_section("Dummy_Command")
        cfg.set("Dummy_Command", "api_password", "s3cret-value")
        field = self._field(cfg)
        assert field["value"] == ""
        assert field["has_value"] is True

    def test_password_has_value_false_when_unset(self):
        """A password field with no stored value returns empty string + has_value=False."""
        cfg = configparser.ConfigParser()
        field = self._field(cfg)
        assert field["value"] == ""
        assert field["has_value"] is False


# ---------------------------------------------------------------------------
# settings_store
# ---------------------------------------------------------------------------

class TestConfigIniStore:
    def test_write_values_updates_memory_and_disk(self, tmp_path):
        p = tmp_path / "config.ini"
        p.write_text("[Bot]\nbot_name = A\n", encoding="utf-8")
        cfg = configparser.ConfigParser()
        cfg.read(p, encoding="utf-8")
        store = ConfigIniStore(cfg, str(p))
        store.write_values("Bot", {"bot_name": "B"})
        assert cfg.get("Bot", "bot_name") == "B"
        assert "bot_name = B" in p.read_text(encoding="utf-8")

    def test_percent_value_skips_memory_but_hits_disk(self, tmp_path):
        p = tmp_path / "config.ini"
        p.write_text("[Bot]\n", encoding="utf-8")
        cfg = configparser.ConfigParser()  # BasicInterpolation rejects lone %
        cfg.read(p, encoding="utf-8")
        store = ConfigIniStore(cfg, str(p))
        store.write_values("Bot", {"fmt": "%H"})
        raw = configparser.RawConfigParser()
        raw.read(p, encoding="utf-8")
        assert raw.get("Bot", "fmt") == "%H"

    def test_database_mode_falls_back_to_ini(self, tmp_path):
        p = tmp_path / "config.ini"
        p.write_text("[Bot]\npersist_settings = database\n", encoding="utf-8")
        cfg = configparser.ConfigParser()
        cfg.read(p, encoding="utf-8")
        store = get_settings_store(cfg, str(p))
        assert isinstance(store, ConfigIniStore)


# ---------------------------------------------------------------------------
# /api/plugins endpoints
# ---------------------------------------------------------------------------

@pytest.fixture
def viewer(tmp_path):
    """BotDataViewer against a temp config + empty DB (migrations create tables)."""
    from modules.web_viewer.app import BotDataViewer

    config = configparser.ConfigParser()
    config.add_section("Bot")
    config.set("Bot", "db_path", str(tmp_path / "meshcore_bot.db"))
    config.add_section("Web_Viewer")
    for k, v in [
        ("host", "127.0.0.1"), ("port", "8080"), ("enabled", "false"),
        ("auto_start", "false"), ("debug", "false"),
        ("cors_allowed_origins", "*"), ("web_viewer_password", ""),
    ]:
        config.set("Web_Viewer", k, v)
    config.add_section("Channels_List")
    config.set("Channels_List", "seattle", "Seattle chat")
    config.set("Channels_List", "tacoma", "Tacoma chat")

    config_path = str(tmp_path / "config.ini")
    with open(config_path, "w") as f:
        config.write(f)

    with patch.object(BotDataViewer, "_start_database_polling"), \
         patch.object(BotDataViewer, "_start_log_tailing"), \
         patch.object(BotDataViewer, "_start_cleanup_scheduler"), \
         patch.object(BotDataViewer, "_start_dashboard_refresher"), \
         patch.object(BotDataViewer, "_setup_socketio_handlers"), \
         patch("modules.web_viewer.app.RepeaterManager"):
        v = BotDataViewer(db_path=str(tmp_path / "meshcore_bot.db"), config_path=config_path)
    v.app.testing = True
    return v


class TestPluginsApi:
    def test_get_plugins_lists_view(self, viewer):
        client = viewer.app.test_client()
        resp = client.get("/api/plugins")
        assert resp.status_code == 200
        data = resp.get_json()
        assert "plugins" in data and len(data["plugins"]) > 20

    def test_save_unknown_plugin_404(self, viewer):
        client = viewer.app.test_client()
        resp = client.post("/api/plugins/command/nope", json={"values": {}})
        assert resp.status_code == 404

    def test_save_validation_error_400(self, viewer):
        client = viewer.app.test_client()
        resp = client.post(
            "/api/plugins/command/greeter",
            json={"values": {"rollout_days": "not-a-number"}},
        )
        assert resp.status_code == 400
        assert "rollout_days" in resp.get_json().get("errors", {})

    def test_save_writes_config_and_queues_reload(self, viewer, tmp_path):
        client = viewer.app.test_client()
        resp = client.post(
            "/api/plugins/command/ping",
            json={"enabled": True, "values": {}},
        )
        assert resp.status_code == 200
        body = resp.get_json()
        assert body["success"] is True
        assert body["reload_queued"] is True
        text = (tmp_path / "config.ini").read_text(encoding="utf-8")
        assert "[Ping_Command]" in text
        rows = viewer.db_manager.execute_query(
            "SELECT operation_type, status FROM channel_operations "
            "WHERE operation_type = 'config_reload'"
        )
        assert rows and rows[0]["status"] == "pending"

    def test_same_key_in_two_sections_saves_to_each(self, viewer, tmp_path):
        """wx has temperature_unit in [Weather] and as a [Wx_Command] override."""
        client = viewer.app.test_client()
        resp = client.post("/api/plugins/command/wx", json={"enabled": True, "values": {
            "temperature_unit@Weather": "celsius",
            "temperature_unit": "fahrenheit",
        }})
        assert resp.status_code == 200, resp.get_json()
        cfg = configparser.ConfigParser()
        cfg.read(tmp_path / "config.ini", encoding="utf-8")
        assert cfg.get("Weather", "temperature_unit") == "celsius"
        assert cfg.get("Wx_Command", "temperature_unit") == "fahrenheit"

    def test_bare_key_of_a_unique_shared_field_still_resolves(self, viewer, tmp_path):
        client = viewer.app.test_client()
        resp = client.post("/api/plugins/command/wx", json={"enabled": True, "values": {"default_city": "Tacoma"}})
        assert resp.status_code == 200, resp.get_json()
        cfg = configparser.ConfigParser()
        cfg.read(tmp_path / "config.ini", encoding="utf-8")
        assert cfg.get("Weather", "default_city") == "Tacoma"
        assert not cfg.has_option("Wx_Command", "default_city")

    def test_inherit_option_removes_the_override(self, viewer, tmp_path):
        client = viewer.app.test_client()
        client.post("/api/plugins/command/wx", json={"enabled": True, "values": {"temperature_unit": "celsius"}})
        resp = client.post("/api/plugins/command/wx", json={"enabled": True, "values": {"temperature_unit": ""}})
        assert resp.status_code == 200, resp.get_json()
        cfg = configparser.ConfigParser()
        cfg.read(tmp_path / "config.ini", encoding="utf-8")
        assert not cfg.has_option("Wx_Command", "temperature_unit")

    def test_blank_inheriting_broker_fields_are_not_written(self, viewer, tmp_path):
        """getint/getboolean read these when present, so a blank must not be saved."""
        client = viewer.app.test_client()
        resp = client.post("/api/plugins/service/packetcapture", json={
            "enabled": False,
            "values": {},
            "repeating_blocks": {"mqtt": [{"enabled": True, "values": {
                "server": "mqtt.example.org", "jwt_renewal_interval": "", "include_decoded": "",
            }}]},
        })
        assert resp.status_code == 200, resp.get_json()
        cfg = configparser.ConfigParser()
        cfg.read(tmp_path / "config.ini", encoding="utf-8")
        assert cfg.get("PacketCapture", "mqtt1_server") == "mqtt.example.org"
        assert not cfg.has_option("PacketCapture", "mqtt1_jwt_renewal_interval")
        assert not cfg.has_option("PacketCapture", "mqtt1_include_decoded")

    def test_cleared_number_field_removes_key(self, viewer, tmp_path):
        """A blank number must unset the key: `key =` makes getfloat raise."""
        client = viewer.app.test_client()
        resp = client.post(
            "/api/plugins/command/rain",
            json={"enabled": True, "values": {"default_lat": "47.6"}},
        )
        assert resp.status_code == 200, resp.get_json()
        resp = client.post(
            "/api/plugins/command/rain",
            json={"enabled": True, "values": {"default_lat": ""}},
        )
        assert resp.status_code == 200, resp.get_json()
        cfg = configparser.ConfigParser()
        cfg.read(tmp_path / "config.ini", encoding="utf-8")
        assert not cfg.has_option("Rain_Command", "default_lat")
        assert viewer.config.getfloat("Rain_Command", "default_lat", fallback=None) is None

    def test_new_local_command_saves_to_local_overlay(self, viewer, tmp_path):
        commands_dir = tmp_path / "local" / "commands"
        commands_dir.mkdir(parents=True)
        (commands_dir / "localonly_command.py").write_text(
            "from modules.commands.base_command import BaseCommand\n\n"
            "class LocalOnlyCommand(BaseCommand):\n"
            "    name = 'localonly'\n"
            "    keywords = ['localonly']\n\n"
            "    async def execute(self, message):\n"
            "        return None\n",
            encoding="utf-8",
        )

        client = viewer.app.test_client()
        resp = client.post(
            "/api/plugins/command/localonly",
            json={"enabled": True, "values": {"message": "local value"}},
        )

        assert resp.status_code == 200, resp.get_json()
        local_text = (tmp_path / "local" / "config.ini").read_text(encoding="utf-8")
        base_text = (tmp_path / "config.ini").read_text(encoding="utf-8")
        assert "[Localonly_Command]" in local_text
        assert "message = local value" in local_text
        assert "[Localonly_Command]" not in base_text

    def test_omitted_dynamic_sections_do_not_wipe_managed_keys(self, viewer, tmp_path):
        """A payload without dynamic_sections must leave [Channels_List] alone."""
        client = viewer.app.test_client()
        resp = client.post(
            "/api/plugins/command/channels",
            json={"enabled": True, "values": {}},
        )
        assert resp.status_code == 200
        cfg = configparser.ConfigParser()
        cfg.read(tmp_path / "config.ini", encoding="utf-8")
        assert cfg.get("Channels_List", "seattle") == "Seattle chat"
        assert cfg.get("Channels_List", "tacoma") == "Tacoma chat"

    def test_dynamic_sections_row_delete_and_add(self, viewer, tmp_path):
        client = viewer.app.test_client()
        resp = client.post(
            "/api/plugins/command/channels",
            json={
                "enabled": True,
                "values": {},
                "dynamic_sections": {
                    "Channels_List": [
                        {"key": "seattle", "value": "Seattle chat"},
                        {"key": "olympia", "value": "Olympia chat"},
                    ]
                },
            },
        )
        assert resp.status_code == 200, resp.get_json()
        cfg = configparser.ConfigParser()
        cfg.read(tmp_path / "config.ini", encoding="utf-8")
        assert cfg.get("Channels_List", "olympia") == "Olympia chat"
        assert not cfg.has_option("Channels_List", "tacoma")

    def test_dynamic_key_with_separator_rejected(self, viewer):
        client = viewer.app.test_client()
        resp = client.post(
            "/api/plugins/command/channels",
            json={
                "enabled": True,
                "values": {},
                "dynamic_sections": {
                    "Channels_List": [{"key": "bad=key", "value": "x"}]
                },
            },
        )
        assert resp.status_code == 400

    def test_dynamic_key_with_leading_hash_under_prefix_saved(self, viewer, tmp_path):
        """A hashtag channel is a valid bridge key: the full option is bridge.#test."""
        url = "https://discord.com/api/webhooks/1/abc"
        client = viewer.app.test_client()
        resp = client.post(
            "/api/plugins/service/discordbridge",
            json={
                "enabled": False,
                "values": {},
                "dynamic_sections": {"DiscordBridge": [{"key": "#test", "value": url}]},
            },
        )
        assert resp.status_code == 200, resp.get_json()
        cfg = configparser.ConfigParser()
        cfg.read(tmp_path / "config.ini", encoding="utf-8")
        assert cfg.get("DiscordBridge", "bridge.#test") == url

    def test_dynamic_key_typed_with_prefix_not_doubled(self, viewer, tmp_path):
        """Typing the prefix by hand must not write bridge.bridge.#test."""
        url = "https://discord.com/api/webhooks/1/abc"
        client = viewer.app.test_client()
        resp = client.post(
            "/api/plugins/service/discordbridge",
            json={
                "enabled": False,
                "values": {},
                "dynamic_sections": {"DiscordBridge": [{"key": "Bridge.#test", "value": url}]},
            },
        )
        assert resp.status_code == 200, resp.get_json()
        cfg = configparser.ConfigParser()
        cfg.read(tmp_path / "config.ini", encoding="utf-8")
        assert cfg.get("DiscordBridge", "bridge.#test") == url
        assert not cfg.has_option("DiscordBridge", "bridge.bridge.#test")

    def test_matrix_bridge_mapping_saved(self, viewer, tmp_path):
        """Matrix room mappings use the same dynamic bridge.* editor."""
        client = viewer.app.test_client()
        resp = client.post(
            "/api/plugins/service/matrixbridge",
            json={
                "enabled": False,
                "values": {"homeserver": "https://matrix.example"},
                "dynamic_sections": {
                    "MatrixBridge": [
                        {"key": "Public", "value": "!room:matrix.example"},
                        {"key": "emergency", "value": "#alias:matrix.example"},
                    ]
                },
            },
        )
        assert resp.status_code == 200, resp.get_json()
        cfg = configparser.ConfigParser()
        cfg.read(tmp_path / "config.ini", encoding="utf-8")
        assert cfg.get("MatrixBridge", "bridge.public") == "!room:matrix.example"
        assert cfg.get("MatrixBridge", "bridge.emergency") == "#alias:matrix.example"
        assert cfg.get("MatrixBridge", "homeserver") == "https://matrix.example"

    def test_dynamic_key_with_leading_hash_without_prefix_rejected(self, viewer):
        """Without a prefix a leading # would turn the option into a comment."""
        client = viewer.app.test_client()
        resp = client.post(
            "/api/plugins/command/channels",
            json={
                "enabled": True,
                "values": {},
                "dynamic_sections": {"Channels_List": [{"key": "#test", "value": "x"}]},
            },
        )
        assert resp.status_code == 400

    def test_reload_status_endpoint(self, viewer):
        client = viewer.app.test_client()
        resp = client.get("/api/plugins/reload-status")
        assert resp.status_code == 200
        assert resp.get_json()["status"] is None


class TestTemplatePreviewApi:
    def test_previews_a_piped_field(self, viewer):
        client = viewer.app.test_client()
        resp = client.post(
            "/api/plugins/command/test/template-preview",
            json={"key": "response_format", "template": "{hops_label}"},
        )
        assert resp.status_code == 200, resp.get_json()
        outputs = [s["output"] for s in resp.get_json()["scenarios"]]
        assert outputs == ["3 hops", "3 hops", "0 hops"]

    def test_previews_a_format_field(self, viewer):
        client = viewer.app.test_client()
        resp = client.post(
            "/api/plugins/command/greeter/template-preview",
            json={"key": "greeting_message", "template": "Hi {sender}|{nope}"},
        )
        assert resp.status_code == 200, resp.get_json()
        (row,) = resp.get_json()["scenarios"]
        assert "Unknown placeholder {nope}" in row["error"]

    def test_unknown_field_has_no_preview(self, viewer):
        client = viewer.app.test_client()
        resp = client.post(
            "/api/plugins/command/test/template-preview",
            json={"key": "nope", "template": "x"},
        )
        assert resp.status_code == 404

    def test_rejects_an_oversized_template(self, viewer):
        client = viewer.app.test_client()
        resp = client.post(
            "/api/plugins/command/test/template-preview",
            json={"key": "response_format", "template": "x" * 2001},
        )
        assert resp.status_code == 400


def _manage(monkeypatch, tmp_path, pairs):
    path = tmp_path / "ha_managed_keys.json"
    path.write_text(json.dumps(pairs), encoding="utf-8")
    monkeypatch.setenv(MANAGED_KEYS_ENV, str(path))


def _plugin(payload, kind, name):
    return next(item for item in payload["plugins"] if item["kind"] == kind and item["name"] == name)


class TestHomeAssistantManagedKeys:
    def test_schema_marks_managed_fields(self, viewer, monkeypatch, tmp_path):
        _manage(monkeypatch, tmp_path, [["Test_Command", "Distance_Unit"]])
        client = viewer.app.test_client()
        resp = client.get("/api/plugins")
        assert resp.status_code == 200
        plugin = _plugin(resp.get_json(), "command", "test")
        fields = {field["key"]: field for field in plugin["fields"]}
        assert fields["distance_unit"]["managed"] is True
        assert "managed" not in fields["response_format"]
        assert "enabled_managed" not in plugin

    def test_schema_unmarked_without_env(self, viewer, monkeypatch):
        monkeypatch.delenv(MANAGED_KEYS_ENV, raising=False)
        client = viewer.app.test_client()
        resp = client.get("/api/plugins")
        plugin = _plugin(resp.get_json(), "command", "test")
        fields = {field["key"]: field for field in plugin["fields"]}
        assert "managed" not in fields["distance_unit"]
        assert "managed_keys" not in plugin
        assert "enabled_managed" not in plugin

    def test_refuses_managed_update_and_keeps_unmanaged_write(self, viewer, monkeypatch, tmp_path):
        _manage(monkeypatch, tmp_path, [["Test_Command", "distance_unit"]])
        client = viewer.app.test_client()
        refused = client.post(
            "/api/plugins/command/test",
            json={"enabled": True, "values": {"distance_unit": "km", "response_format": "hello"}},
        )
        assert refused.status_code == 400
        body = refused.get_json()
        assert body["success"] is False
        assert "Managed by Home Assistant" in body["error"]
        assert "distance_unit" in body["error"]
        text = Path(viewer.config_path).read_text(encoding="utf-8")
        assert "hello" not in text
        assert "km" not in text

        accepted = client.post(
            "/api/plugins/command/test",
            json={"enabled": True, "values": {"response_format": "hello"}},
        )
        assert accepted.status_code == 200, accepted.get_json()
        cfg = configparser.ConfigParser()
        cfg.read(viewer.config_path, encoding="utf-8")
        assert cfg.get("Test_Command", "response_format") == "hello"
        assert not cfg.has_option("Test_Command", "distance_unit")

    def test_unchanged_managed_key_does_not_block_other_edits(self, viewer, monkeypatch, tmp_path):
        path = Path(viewer.config_path)
        path.write_text(
            path.read_text(encoding="utf-8") + "\n[Test_Command]\nenabled = true\ndistance_unit = auto\n",
            encoding="utf-8",
        )
        _manage(monkeypatch, tmp_path, [["Test_Command", "distance_unit"]])
        client = viewer.app.test_client()
        resp = client.post(
            "/api/plugins/command/test",
            json={"enabled": True, "values": {"distance_unit": "auto", "response_format": "hello"}},
        )
        assert resp.status_code == 200, resp.get_json()
        cfg = configparser.ConfigParser()
        cfg.read(viewer.config_path, encoding="utf-8")
        assert cfg.get("Test_Command", "distance_unit") == "auto"
        assert cfg.get("Test_Command", "response_format") == "hello"

    def test_refuses_managed_delete(self, viewer, monkeypatch, tmp_path):
        _manage(monkeypatch, tmp_path, [["Channels_List", "Tacoma"]])
        client = viewer.app.test_client()
        resp = client.get("/api/plugins")
        channels = _plugin(resp.get_json(), "command", "channels")
        listed = next(item for item in channels["dynamic_sections"] if item["section"] == "Channels_List")
        rows = {row["key"]: row for row in listed["items"]}
        assert rows["tacoma"]["managed"] is True
        assert "managed" not in rows["seattle"]

        refused = client.post(
            "/api/plugins/command/channels",
            json={
                "enabled": True,
                "values": {},
                "dynamic_sections": {
                    "Channels_List": [
                        {"key": "seattle", "value": "Seattle chat"},
                        {"key": "olympia", "value": "Olympia chat"},
                    ]
                },
            },
        )
        assert refused.status_code == 400
        assert "tacoma" in refused.get_json()["error"]
        cfg = configparser.ConfigParser()
        cfg.read(viewer.config_path, encoding="utf-8")
        assert cfg.get("Channels_List", "tacoma") == "Tacoma chat"
        assert not cfg.has_option("Channels_List", "olympia")

        accepted = client.post(
            "/api/plugins/command/channels",
            json={
                "enabled": True,
                "values": {},
                "dynamic_sections": {
                    "Channels_List": [
                        {"key": "seattle", "value": "Seattle chat"},
                        {"key": "tacoma", "value": "Tacoma chat"},
                        {"key": "olympia", "value": "Olympia chat"},
                    ]
                },
            },
        )
        assert accepted.status_code == 200, accepted.get_json()
        cfg.read(viewer.config_path, encoding="utf-8")
        assert cfg.get("Channels_List", "tacoma") == "Tacoma chat"
        assert cfg.get("Channels_List", "olympia") == "Olympia chat"

    def test_update_still_accepted_without_env(self, viewer, monkeypatch, tmp_path):
        monkeypatch.delenv(MANAGED_KEYS_ENV, raising=False)
        client = viewer.app.test_client()
        resp = client.post(
            "/api/plugins/command/test",
            json={"enabled": True, "values": {"distance_unit": "km"}},
        )
        assert resp.status_code == 200, resp.get_json()
        cfg = configparser.ConfigParser()
        cfg.read(viewer.config_path, encoding="utf-8")
        assert cfg.get("Test_Command", "distance_unit") == "km"

    def test_other_config_writers_refuse_managed_keys(self, viewer, monkeypatch, tmp_path):
        _manage(
            monkeypatch,
            tmp_path,
            [
                ["Connection", "radio_debug"],
                ["Connection", "radio_probe_interval_seconds"],
                ["Connection", "radio_zombie_alert_email"],
                ["Connection", "radio_offline_threshold"],
                ["Scheduled_Messages", "@daily"],
            ],
        )
        path = Path(viewer.config_path)
        path.write_text(
            path.read_text(encoding="utf-8") + "\n[Scheduled_Messages]\n@daily = general:hello\n",
            encoding="utf-8",
        )
        before = path.read_text(encoding="utf-8")
        client = viewer.app.test_client()

        cases = [
            ("/api/config/radio-debug", {"enabled": "true", "write_to_config": "true"}),
            (
                "/api/config/radio-probe",
                {"probe_interval_seconds": 360, "probe_fail_threshold": 3, "save_to_config": True},
            ),
            (
                "/api/config/zombie-alert",
                {"alert_enabled": "true", "alert_email": "ops@example.com", "write_to_config": "true"},
            ),
            (
                "/api/config/radio-offline-alert",
                {
                    "offline_threshold": 4,
                    "alert_enabled": False,
                    "alert_email": "",
                    "save_to_config": True,
                },
            ),
        ]
        for url, payload in cases:
            resp = client.post(url, json=payload)
            assert resp.status_code == 400, (url, resp.status_code, resp.get_json())
            assert resp.get_json()["success"] is False
            assert "Managed by Home Assistant" in resp.get_json()["error"]
            assert path.read_text(encoding="utf-8") == before

        deleted = client.delete("/api/scheduled-messages", json={"schedule": "@daily"})
        assert deleted.status_code == 400, deleted.get_json()
        assert "Managed by Home Assistant" in deleted.get_json()["error"]
        assert "@daily = general:hello" in path.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# [DEFAULT] keys must not leak into per-section raw values
# ---------------------------------------------------------------------------

def _config_with_default_secret() -> configparser.ConfigParser:
    cfg = configparser.ConfigParser(defaults={"meteoalarm_token": "SECRET"})
    cfg.add_section("Ping_Command")
    return cfg


class TestDefaultSectionLeak:
    def test_default_secret_absent_from_raw_values(self):
        view = build_plugin_settings_view(_config_with_default_secret())
        ping = next(e for e in view if e["kind"] == "command" and e["name"] == "ping")
        assert "meteoalarm_token" not in ping["values"]
        assert "SECRET" not in json.dumps(view)

    def test_section_own_keys_still_listed(self):
        cfg = _config_with_default_secret()
        cfg.read_string("[Ping_Command]\ncustom_key = 50%\n")
        view = build_plugin_settings_view(cfg)
        ping = next(e for e in view if e["kind"] == "command" and e["name"] == "ping")
        assert ping["values"] == {"custom_key": "50%"}

    def test_section_override_of_a_default_key_is_listed(self):
        """A key the section sets itself stays, even when [DEFAULT] has it too."""
        cfg = _config_with_default_secret()
        cfg.set("Ping_Command", "meteoalarm_token", "SECRET")
        assert section_own_items(cfg, "Ping_Command") == [("meteoalarm_token", "SECRET")]

    def test_section_own_items_missing_section(self):
        assert section_own_items(_config_with_default_secret(), "Nope") == []

    def test_read_section_items_skips_default_keys(self):
        cfg = _config_with_default_secret()
        cfg.add_section("Channels_List")
        cfg.set("Channels_List", "seattle", "Seattle chat")
        items = read_section_items(cfg, "Channels_List", "", frozenset())
        assert items == [{"key": "seattle", "value": "Seattle chat"}]

    def test_typed_field_reports_inherited_default(self):
        """Typed fields show what the bot actually reads, [DEFAULT] included."""
        cfg = configparser.ConfigParser(defaults={"rollout_days": "3"})
        cfg.add_section("Greeter_Command")
        field = {"key": "rollout_days", "type": "int", "default": 7}
        assert _read_typed(cfg, "Greeter_Command", field) == 3

    def test_inherited_password_is_masked(self):
        cfg = configparser.ConfigParser(defaults={"api_password": "s3cret-value"})
        cfg.add_section("Dummy_Command")
        field = TestBuildViewPasswordRedaction()._field(cfg)
        assert field["value"] == ""
        assert field["has_value"] is True


def _add_default_section(viewer, tmp_path: Path, body: str) -> Path:
    path = tmp_path / "config.ini"
    path.write_text(f"[DEFAULT]\n{body}\n" + path.read_text(encoding="utf-8"), encoding="utf-8")
    viewer.config = viewer._load_merged_config()
    return path


class TestPluginsApiDefaultSection:
    def test_get_plugins_never_sends_default_secret(self, viewer, tmp_path):
        _add_default_section(viewer, tmp_path, "meteoalarm_token = SECRET")
        resp = viewer.app.test_client().get("/api/plugins")
        assert resp.status_code == 200
        assert "SECRET" not in resp.get_data(as_text=True)

    def test_raw_values_round_trip_without_copying_defaults(self, viewer, tmp_path):
        path = _add_default_section(viewer, tmp_path, "meteoalarm_token = SECRET\nshared_note = hi")
        client = viewer.app.test_client()
        resp = client.post("/api/plugins/command/ping", json={"enabled": True, "values": {
            "custom_key": "50%",
        }})
        assert resp.status_code == 200, resp.get_json()

        ping = next(
            e for e in client.get("/api/plugins").get_json()["plugins"]
            if e["kind"] == "command" and e["name"] == "ping"
        )
        assert ping["values"] == {"custom_key": "50%"}

        # Save what the page shows, plus the [DEFAULT] keys a page loaded before
        # the fix would echo back: only the section's own keys get written.
        resp = client.post("/api/plugins/command/ping", json={"enabled": True, "values": {
            **ping["values"], "meteoalarm_token": "SECRET", "shared_note": "hi",
        }})
        assert resp.status_code == 200, resp.get_json()
        raw = configparser.RawConfigParser()
        raw.read(path, encoding="utf-8")
        own = dict(section_own_items(raw, "Ping_Command"))
        assert own == {"custom_key": "50%", "enabled": "true"}
        assert raw.defaults() == {"meteoalarm_token": "SECRET", "shared_note": "hi"}

    def test_changed_value_for_a_default_key_is_written(self, viewer, tmp_path):
        """Overriding a [DEFAULT] key with a different value is a real edit."""
        path = _add_default_section(viewer, tmp_path, "shared_note = hi")
        resp = viewer.app.test_client().post("/api/plugins/command/ping", json={
            "enabled": True, "values": {"shared_note": "bye"},
        })
        assert resp.status_code == 200, resp.get_json()
        raw = configparser.RawConfigParser()
        raw.read(path, encoding="utf-8")
        assert dict(section_own_items(raw, "Ping_Command"))["shared_note"] == "bye"

    def test_typed_inherited_value_saved_unchanged_is_not_copied(self, viewer, tmp_path):
        path = _add_default_section(viewer, tmp_path, "rollout_days = 3")
        client = viewer.app.test_client()
        resp = client.post("/api/plugins/command/greeter", json={"values": {"rollout_days": "3"}})
        assert resp.status_code == 200, resp.get_json()
        raw = configparser.RawConfigParser()
        raw.read(path, encoding="utf-8")
        assert "rollout_days" not in dict(section_own_items(raw, "Greeter_Command"))

        resp = client.post("/api/plugins/command/greeter", json={"values": {"rollout_days": "5"}})
        assert resp.status_code == 200, resp.get_json()
        raw = configparser.RawConfigParser()
        raw.read(path, encoding="utf-8")
        assert dict(section_own_items(raw, "Greeter_Command"))["rollout_days"] == "5"

    def test_dynamic_section_save_leaves_default_keys_alone(self, viewer, tmp_path):
        """Channels_List deletes rows that disappear; [DEFAULT] keys aren't rows."""
        path = _add_default_section(viewer, tmp_path, "meteoalarm_token = SECRET")
        client = viewer.app.test_client()
        entry = next(
            e for e in client.get("/api/plugins").get_json()["plugins"]
            if any(ds["section"] == "Channels_List" for ds in e.get("dynamic_sections", []))
        )
        ds = next(d for d in entry["dynamic_sections"] if d["section"] == "Channels_List")
        assert all(item["key"] != "meteoalarm_token" for item in ds["items"])
        resp = client.post(f"/api/plugins/{entry['kind']}/{entry['name']}", json={
            "enabled": entry["enabled"], "values": {},
            "dynamic_sections": {"Channels_List": ds["items"]},
        })
        assert resp.status_code == 200, resp.get_json()
        raw = configparser.RawConfigParser()
        raw.read(path, encoding="utf-8")
        assert raw.defaults() == {"meteoalarm_token": "SECRET"}
        assert dict(section_own_items(raw, "Channels_List")) == {
            "seattle": "Seattle chat", "tacoma": "Tacoma chat",
        }


class TestSecretFieldsAreMasked:
    """Secrets must be password fields, so an inherited [DEFAULT] value never reaches the browser."""

    SECRET_KEY = re.compile(r"(token|secret|password|passwd|api_?key|webhook)", re.IGNORECASE)
    NOT_SECRETS = {"use_auth_token", "token_audience", "auth_token_method"}

    def test_secret_looking_fields_are_password_type(self):
        view = build_plugin_settings_view(configparser.ConfigParser())
        offenders = [
            f"{entry['section']}.{field['key']} ({field.get('type')})"
            for entry in view
            for field in entry["fields"]
            if self.SECRET_KEY.search(field["key"])
            and field["key"] not in self.NOT_SECRETS
            and field.get("type") != "password"
        ]
        assert offenders == []

    def test_default_telegram_token_is_masked(self):
        cfg = configparser.ConfigParser(defaults={"api_token": "123:SECRET"})
        cfg.add_section("TelegramBridge")
        view = build_plugin_settings_view(cfg)
        assert "123:SECRET" not in json.dumps(view)


class TestRepeatingBlockInheritedEnable:
    def _block(self, cfg):
        view = build_plugin_settings_view(cfg)
        pc = next(e for e in view if e["section"] == "PacketCapture")
        rb = next(r for r in pc["repeating_blocks"] if r["id"] == "mqtt")
        return rb["blocks"][0]

    def test_disabled_flag_inherited_from_default(self):
        cfg = configparser.ConfigParser(defaults={"mqtt1_enabled": "false"})
        cfg.read_string("[PacketCapture]\nmqtt1_server = broker.example\n")
        assert self._block(cfg)["enabled"] is False

    def test_section_flag_wins_over_default(self):
        cfg = configparser.ConfigParser(defaults={"mqtt1_enabled": "false"})
        cfg.read_string("[PacketCapture]\nmqtt1_server = broker.example\nmqtt1_enabled = true\n")
        assert self._block(cfg)["enabled"] is True

    def test_unset_flag_defaults_enabled(self):
        cfg = configparser.ConfigParser()
        cfg.read_string("[PacketCapture]\nmqtt1_server = broker.example\n")
        assert self._block(cfg)["enabled"] is True
