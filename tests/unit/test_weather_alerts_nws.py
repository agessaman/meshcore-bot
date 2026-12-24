#!/usr/bin/env python3
"""Unit tests for NWS alert coverage and delivery."""

import asyncio
import configparser
from unittest.mock import AsyncMock, Mock, call

import pytest
import requests

from modules import nws_coverage
from modules.command_manager import ChannelSendOutcome
from modules.commands.wx_command import WxCommand
from modules.service_plugins.weather_service import WeatherService

_MINIMAL_ATOM = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry>
    <id>urn:oid:2.49.test.alert</id>
    <title>Test Warning issued June 27 at 10:00AM until June 28 at 6:00AM by NWS Seattle WA</title>
    <updated>2026-06-27T10:00:00Z</updated>
  </entry>
</feed>"""


def _build_bot(mock_logger, config):
    bot = Mock()
    bot.logger = mock_logger
    bot.config = config
    bot.db_manager = Mock()
    bot.command_manager = Mock()
    bot.command_manager.send_channel_message_outcome = AsyncMock()
    return bot


def _weather_service(mock_logger, lat=51.5074, lon=-0.1278):
    config = configparser.ConfigParser()
    config.add_section("Weather")
    config.add_section("Weather_Service")
    config.set("Weather_Service", "my_position_lat", str(lat))
    config.set("Weather_Service", "my_position_lon", str(lon))
    service = WeatherService(_build_bot(mock_logger, config))
    return service


def _wx_command(mock_logger):
    config = configparser.ConfigParser()
    config.add_section("Weather")
    config.set("Weather", "weather_provider", "noaa")
    config.add_section("Wx_Command")
    bot = _build_bot(mock_logger, config)
    bot.db_manager.get_cached_geocoding = Mock(return_value=(None, None))
    bot.db_manager.cache_geocoding = Mock()
    return WxCommand(bot)


def _mock_response(*, ok=True, status_code=200, text=""):
    response = Mock()
    response.ok = ok
    response.status_code = status_code
    response.text = text
    return response


@pytest.mark.asyncio
async def test_weather_service_intl_400_skips_after_first_poll(mock_logger):
    service = _weather_service(mock_logger)
    call_count = 0

    def _fake_get(_url, timeout=0):
        nonlocal call_count
        call_count += 1
        return _mock_response(ok=False, status_code=400)

    service.api_session = Mock()
    service.api_session.get = _fake_get

    await service._check_weather_alerts()
    await service._check_weather_alerts()

    assert call_count == 1
    assert service._nws_no_coverage.is_unavailable(51.5074, -0.1278)
    mock_logger.warning.assert_called_once()


@pytest.mark.asyncio
async def test_weather_service_us_200_does_not_cache_no_coverage(mock_logger):
    service = _weather_service(mock_logger, lat=47.6062, lon=-122.3321)
    service.api_session = Mock()
    service.api_session.get = Mock(
        return_value=_mock_response(ok=True, status_code=200, text=_MINIMAL_ATOM)
    )

    await service._check_weather_alerts()

    assert not service._nws_no_coverage._points
    service.api_session.get.assert_called_once()


@pytest.mark.asyncio
async def test_weather_service_timeout_retries_next_poll(mock_logger):
    service = _weather_service(mock_logger)
    call_count = 0

    def _fake_get(_url, timeout=0):
        nonlocal call_count
        call_count += 1
        raise requests.exceptions.Timeout("timed out")

    service.api_session = Mock()
    service.api_session.get = _fake_get

    await service._check_weather_alerts()
    await service._check_weather_alerts()

    assert call_count == 2
    assert not service._nws_no_coverage._points


def test_wx_command_intl_400_skips_after_first_request(mock_logger):
    cmd = _wx_command(mock_logger)
    call_count = 0

    def _fake_get(_url, timeout=0):
        nonlocal call_count
        call_count += 1
        return _mock_response(ok=False, status_code=400)

    cmd.noaa_session = Mock()
    cmd.noaa_session.get = _fake_get

    assert cmd.get_weather_alerts_noaa(51.5074, -0.1278) == cmd.ERROR_FETCHING_DATA
    assert cmd.get_weather_alerts_noaa(51.5074, -0.1278) == cmd.ERROR_FETCHING_DATA

    assert call_count == 1
    assert cmd._nws_no_coverage.is_unavailable(51.5074, -0.1278)
    mock_logger.warning.assert_called_once()


def test_wx_command_us_200_does_not_cache_no_coverage(mock_logger):
    cmd = _wx_command(mock_logger)
    cmd.noaa_session = Mock()
    cmd.noaa_session.get = Mock(
        return_value=_mock_response(ok=True, status_code=200, text=_MINIMAL_ATOM)
    )

    result = cmd.get_weather_alerts_noaa(47.6062, -122.3321, return_full_data=True)

    assert isinstance(result, tuple)
    assert not cmd._nws_no_coverage._points
    cmd.noaa_session.get.assert_called_once()


@pytest.fixture(params=["wx", "service"])
def alert_client(request, mock_logger):
    if request.param == "wx":
        client = _wx_command(mock_logger)
        client.noaa_session = Mock()
        get = client.noaa_session.get

        async def fetch(lat, lon):
            return client.get_weather_alerts_noaa(lat, lon)
    else:
        client = _weather_service(mock_logger)
        client.api_session = Mock()
        get = client.api_session.get

        async def fetch(lat, lon):
            client.my_position_lat, client.my_position_lon = lat, lon
            return await client._check_weather_alerts()

    return client, fetch, get


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [400, 404])
async def test_no_coverage_only_suppresses_same_rounded_point(alert_client, mock_logger, status):
    _client, fetch, get = alert_client
    get.side_effect = [
        _mock_response(ok=False, status_code=status),
        _mock_response(text="<feed />"),
    ]

    await fetch(51.5074, -0.1278)
    await fetch(47.6062, -122.3321)
    await fetch(51.508, -0.128)

    assert get.call_count == 2
    assert [args[0] for args, _kwargs in get.call_args_list] == [
        "https://api.weather.gov/alerts/active.atom?point=51.5074,-0.1278",
        "https://api.weather.gov/alerts/active.atom?point=47.6062,-122.3321",
    ]
    mock_logger.warning.assert_called_once_with(
        "NWS weather alerts unavailable (HTTP %s); NOAA alerts are US-only; "
        "point %s,%s is outside NWS coverage",
        status, 51.51, -0.13,
    )
    assert mock_logger.debug.call_args_list.count(call(
        "Skipping NWS weather alerts for cached point %s,%s outside NWS coverage", 51.51, -0.13,
    )) == 1


@pytest.fixture
def coverage_clock(monkeypatch):
    clock = Mock(monotonic=Mock(return_value=100.0))
    monkeypatch.setattr(nws_coverage, "time", clock)
    return clock.monotonic


@pytest.mark.asyncio
async def test_no_coverage_expires_after_24_hours(alert_client, coverage_clock, mock_logger):
    _client, fetch, get = alert_client
    get.return_value = _mock_response(ok=False, status_code=404)

    await fetch(51.5074, -0.1278)
    coverage_clock.return_value = 100.0 + 24 * 60 * 60 - 0.001
    await fetch(51.5074, -0.1278)
    assert get.call_count == 1
    mock_logger.warning.assert_called_once()

    coverage_clock.return_value = 100.0 + 24 * 60 * 60
    await fetch(51.5074, -0.1278)
    assert get.call_count == 2
    assert mock_logger.warning.call_count == 2


@pytest.mark.asyncio
async def test_success_clears_only_its_points_entry(alert_client, coverage_clock):
    client, fetch, get = alert_client
    cache = client._nws_no_coverage
    cache.mark_unavailable(47.6062, -122.3321)

    def successful_response(*_args, **_kwargs):
        # A concurrent no-coverage response may arrive while this request is in flight.
        cache.mark_unavailable(51.5074, -0.1278)
        return _mock_response(text="<feed />")

    get.side_effect = successful_response
    await fetch(51.5074, -0.1278)

    assert (51.51, -0.13) not in cache._points
    assert cache.is_unavailable(47.6062, -122.3321)
    await fetch(51.5074, -0.1278)
    assert get.call_count == 2


@pytest.mark.asyncio
async def test_no_coverage_cache_is_bounded_and_evicts_least_recently_used(alert_client, coverage_clock):
    client, fetch, get = alert_client
    get.return_value = _mock_response(ok=False, status_code=404)
    cache = client._nws_no_coverage

    for index in range(256):
        await fetch(index / 100, 0.0)
        assert len(cache._points) <= 256

    await fetch(0.0, 0.0)
    assert get.call_count == 256
    await fetch(2.56, 0.0)
    assert len(cache._points) == 256
    assert cache.is_unavailable(0.0, 0.0)
    assert not cache.is_unavailable(0.01, 0.0)

    await fetch(0.01, 0.0)
    assert get.call_count == 258
    assert len(cache._points) == 256


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [429, 500, 503])
async def test_other_http_errors_do_not_suppress_requests(alert_client, status):
    client, fetch, get = alert_client
    get.return_value = _mock_response(ok=False, status_code=status)
    await fetch(51.5074, -0.1278)
    await fetch(51.5074, -0.1278)
    assert get.call_count == 2
    assert not client._nws_no_coverage._points


def test_wx_command_timeout_retries_next_request(mock_logger):
    cmd = _wx_command(mock_logger)
    call_count = 0

    def _fake_get(_url, timeout=0):
        nonlocal call_count
        call_count += 1
        raise requests.exceptions.ConnectionError("connection reset")

    cmd.noaa_session = Mock()
    cmd.noaa_session.get = _fake_get

    assert cmd.get_weather_alerts_noaa(51.5074, -0.1278) == cmd.ERROR_FETCHING_DATA
    assert cmd.get_weather_alerts_noaa(51.5074, -0.1278) == cmd.ERROR_FETCHING_DATA

    assert call_count == 2
    assert not cmd._nws_no_coverage._points


_SENT = ChannelSendOutcome(1, 1)
_DECLINED = ChannelSendOutcome(0, 1)


@pytest.fixture
def alert_poll(mock_logger, monkeypatch):
    service = _weather_service(mock_logger, lat=47.6062, lon=-122.3321)
    clock = Mock(return_value=service._parse_iso_time("2026-06-27T10:01:00Z"))
    monkeypatch.setattr("modules.service_plugins.weather_service.time", Mock(time=clock))
    sleep = AsyncMock()
    monkeypatch.setattr("modules.service_plugins.weather_service.asyncio.sleep", sleep)
    service._format_alert_compact = AsyncMock(side_effect=lambda alert, **kw: alert["id"])
    send = service.bot.command_manager.send_channel_message_outcome
    send.return_value = _SENT

    async def poll(*ids, updated="2026-06-27T10:00:00Z", expires="2026-06-27T11:00:00Z"):
        entries = "".join(
            f"<entry><id>{key}</id><title>Test Warning</title>"
            f"<updated>{updated}</updated><cap:expires>{expires}</cap:expires></entry>"
            for key in ids
        )
        feed = f'<feed xmlns:cap="urn:oasis:names:tc:emergency:cap:1.2">{entries}</feed>'
        service._get_api_text = Mock(return_value=(_mock_response(), feed))
        await service._check_weather_alerts()
        clock.return_value += 120

    return service, poll, send, sleep


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [_DECLINED, RuntimeError("offline")])
async def test_alert_failed_send_retries_outside_issue_window(alert_poll, failure, mock_logger):
    service, poll, send, sleep = alert_poll
    send.side_effect = [failure, _SENT]
    await poll("a", "a")
    assert not service.seen_alert_ids
    assert send.await_count == 1
    assert call("Weather alert sent: Test Warning") not in mock_logger.info.call_args_list
    assert sleep.await_count == int(failure is _DECLINED)
    await poll("a", "old")
    assert not service._alert_failures
    await poll("a")
    assert [args.args[1] for args in send.await_args_list] == ["a", "a"]
    assert service.seen_alert_ids == {"a"}


@pytest.mark.asyncio
async def test_alert_duplicate_in_and_across_polls(alert_poll):
    service, poll, send, sleep = alert_poll
    await poll("a", "a")
    await poll("a")
    assert send.await_count == 1
    sleep.assert_awaited_once_with(2)
    assert service.seen_alert_ids == {"a"}


@pytest.mark.asyncio
async def test_alert_partial_batch(alert_poll):
    service, poll, send, sleep = alert_poll
    send.side_effect = [_SENT, _DECLINED, _SENT, _SENT]
    await poll("a", "b", "c")
    assert sleep.await_args_list == [call(2)] * 3
    assert service.seen_alert_ids == {"a", "c"}
    await poll("a", "b", "c")
    assert [args.args[1] for args in send.await_args_list] == ["a", "b", "c", "b"]


@pytest.mark.asyncio
async def test_alert_stop_during_pacing(alert_poll):
    service, poll, send, sleep = alert_poll
    send.side_effect = [_SENT, _DECLINED, _SENT, _SENT]
    sleep.side_effect = [None, asyncio.CancelledError()]
    with pytest.raises(asyncio.CancelledError):
        await poll("a", "b", "c")
    assert service.seen_alert_ids == {"a"}
    sleep.side_effect = None
    await poll("a", "b", "c")
    assert [args.args[1] for args in send.await_args_list] == ["a", "b", "b", "c"]


@pytest.mark.asyncio
async def test_alert_retry_requires_active_unexpired_entry(alert_poll):
    service, poll, send, _ = alert_poll
    send.return_value = _DECLINED
    await poll("expired", "gone", expires="2026-06-27T10:03:00Z")
    await poll("expired", expires="2026-06-27T10:03:00Z")
    assert send.await_count == 2
    assert service._format_alert_compact.await_count == 2
    assert not service.seen_alert_ids


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [_DECLINED, RuntimeError("offline")])
async def test_alert_attempt_limit(alert_poll, mock_logger, failure):
    service, poll, send, _ = alert_poll
    send.side_effect = [failure] * 4
    for _ in range(4):
        await poll("a")
    assert send.await_count == 3
    assert not service.seen_alert_ids
    mock_logger.warning.assert_called_with("Giving up on weather alert %s after %s attempts", "a", 3)


@pytest.mark.asyncio
async def test_alert_trim_does_not_replay_active_ids_without_issue_time(alert_poll):
    service, poll, send, _ = alert_poll
    ids = [str(i) for i in range(101)]
    await poll(*ids, updated="")
    assert len(service.seen_alert_ids) == 100
    await poll(*ids, updated="")
    assert send.await_count == len(ids)


@pytest.mark.asyncio
@pytest.mark.parametrize("expiry, attempts", [("", 2), ("invalid", 1)])
async def test_alert_retry_without_iso_expiry(alert_poll, expiry, attempts):
    _, poll, send, _ = alert_poll
    send.return_value = _DECLINED
    await poll("a", expires=expiry)
    await poll("a", expires=expiry)
    assert send.await_count == attempts


@pytest.mark.asyncio
async def test_alert_expires_during_formatting(alert_poll):
    from modules.service_plugins import weather_service

    service, poll, send, sleep = alert_poll

    async def format_alert(alert, **kwargs):
        weather_service.time.time.return_value += 61
        return alert["id"]

    service._format_alert_compact.side_effect = format_alert
    await poll("a", expires="2026-06-27T10:02:00Z")
    service._format_alert_compact.assert_awaited_once()
    send.assert_not_awaited()
    sleep.assert_not_awaited()
    assert not service.seen_alert_ids
    assert not service._alert_failures


@pytest.mark.asyncio
async def test_alert_absence_clears_active_state_but_preserves_history(alert_poll):
    service, poll, send, _ = alert_poll
    send.side_effect = [_SENT, _DECLINED]
    await poll("sent", "failed")
    await poll()
    assert not service._active_deliveries
    assert not service._alert_failures
    await poll("sent", updated="")
    assert send.await_count == 2


@pytest.mark.asyncio
async def test_alert_issued_at_previous_check_is_included(alert_poll):
    _, poll, send, _ = alert_poll
    await poll()
    await poll("edge", updated="2026-06-27T10:01:00Z")
    send.assert_awaited_once()


@pytest.mark.asyncio
async def test_partial_weather_alert_reuses_formatted_text_after_exception(alert_poll):
    service, poll, send, _ = alert_poll
    service._format_alert_compact.side_effect = ["original link", "different link"]
    send.side_effect = [ChannelSendOutcome(2, 4), RuntimeError("offline"), ChannelSendOutcome(4, 4)]
    await poll("a")
    await poll("a")
    assert not service.seen_alert_ids
    await poll("a")
    assert [c.kwargs["start_chunk"] for c in send.await_args_list] == [0, 2, 2]
    assert [c.args[1] for c in send.await_args_list] == ["original link"] * 3
    service._format_alert_compact.assert_awaited_once()
    assert service.seen_alert_ids == {"a"}
    assert not service._alert_progress


@pytest.mark.asyncio
async def test_partial_weather_alert_cleanup(alert_poll):
    service, poll, send, _ = alert_poll
    send.return_value = ChannelSendOutcome(1, 2)
    await poll("gone", "expired", expires="2026-06-27T10:03:00Z")
    assert set(service._alert_progress) == {"gone", "expired"}
    await poll("expired", expires="2026-06-27T10:03:00Z")
    assert not service._alert_progress
    for _ in range(3):
        await poll("limit", updated="")
    assert service._alert_failures["limit"] == 3
    assert not service._alert_progress
    assert not service.seen_alert_ids
