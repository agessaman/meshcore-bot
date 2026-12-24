"""Weather service alert pushes: CAP link detection, the WHAT snippet, and the byte budget."""

import configparser
import xml.dom.minidom
from unittest.mock import AsyncMock, Mock, patch

import pytest

from modules.service_plugins.weather_service import WeatherService

BASE = "🟠Heat Advisory ... til 8PM by NWS SEW"


def _service(mock_logger, budget=130):
    config = configparser.ConfigParser()
    config.add_section("Weather")
    config.add_section("Weather_Service")
    config.set("Weather_Service", "my_position_lat", "47.6")
    config.set("Weather_Service", "my_position_lon", "-122.3")
    bot = Mock()
    bot.logger = mock_logger
    bot.config = config
    bot.db_manager = Mock()
    bot.command_manager = Mock()
    bot.command_manager.send_channel_message = AsyncMock()
    bot.command_manager.channel_body_budget = Mock(return_value=budget)
    service = WeatherService(bot)
    service._shorten_url = AsyncMock(return_value="https://v.gd/abc")
    return service


def _entry(links):
    feed = (
        '<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Heat Advisory</title>'
        + "".join(links)
        + "</entry></feed>"
    )
    return xml.dom.minidom.parseString(feed).getElementsByTagName("entry")[0]


async def _format(service, alert):
    with patch(
        "modules.service_plugins.weather_service.alert_format.format_alert_compact",
        return_value=BASE,
    ):
        return await service._format_alert_compact(alert, include_details=True)


class TestCapLinkDetection:
    def test_cap_link_with_query_string_does_not_replace_the_html_link(self, mock_logger):
        service = _service(mock_logger)
        entry = _entry([
            '<link rel="alternate" type="text/html" href="https://example.gov/alert.html"/>',
            '<link rel="alternate" href="https://api.weather.gov/alerts/urn:oid:1.cap?format=cap"/>',
        ])
        alert = service._parse_alert_entry(entry, "id-1")
        assert alert["link"] == "https://example.gov/alert.html"

    def test_nws_alternate_cap_link_becomes_the_readable_alert(self, mock_logger):
        service = _service(mock_logger)
        entry = _entry(['<link rel="alternate" href="https://api.weather.gov/alerts/urn:oid:1.cap"/>'])
        alert = service._parse_alert_entry(entry, "id-1")
        assert alert["link"] == "https://api.weather.gov/alerts/urn:oid:1"


class TestWhatSnippet:
    @pytest.mark.asyncio
    async def test_empty_what_block_does_not_swallow_where(self, mock_logger):
        service = _service(mock_logger)
        alert = {
            "summary": "* WHAT...\n\n* WHERE...King County.",
            "nws_headline": "HEAT ADVISORY IN EFFECT UNTIL 8 PM PDT",
            "link": "",
        }
        result = await _format(service, alert)
        assert "WHERE" not in result
        assert "King County" not in result
        assert result == f"{BASE} - HEAT ADVISORY"

    @pytest.mark.asyncio
    async def test_what_sentence_is_used(self, mock_logger):
        service = _service(mock_logger)
        alert = {"summary": "* WHAT...Hot temperatures up to 98.\n\n* WHERE...King County.", "link": ""}
        assert await _format(service, alert) == f"{BASE} - Hot temperatures up to 98."


class TestByteBudget:
    @pytest.mark.parametrize("budget", [90, 110, 123, 130, 143])
    @pytest.mark.asyncio
    async def test_push_fits_the_channel_budget_in_bytes(self, mock_logger, budget):
        service = _service(mock_logger, budget=budget)
        alert = {
            "summary": "* WHAT...Hot temperatures up to 98°F expected with overnight lows near 70°F, "
                       "making it hard to cool off.",
            "link": "https://api.weather.gov/alerts/urn:oid:1",
        }
        result = await _format(service, alert)
        assert len(result.encode("utf-8")) <= budget
        assert result.startswith(BASE)

    @pytest.mark.asyncio
    async def test_budget_comes_from_the_alerts_channel(self, mock_logger):
        service = _service(mock_logger, budget=123)
        await _format(service, {"summary": "", "link": ""})
        service.bot.command_manager.channel_body_budget.assert_called_with(
            channel=service.alerts_channel, scope=service.get_mesh_flood_scope()
        )
