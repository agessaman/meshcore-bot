#!/usr/bin/env python3
"""Earthquake alert delivery: retries, high-water progress and restart."""

import asyncio
import configparser
import time
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


def _quake(event_id, timestamp, url=""):
    return {"id": event_id, "properties": {"time": timestamp, "place": event_id, "url": url}}


def _earthquake_service(metadata, *results):
    from modules.service_plugins.earthquake_service import EarthquakeService

    bot = MagicMock()
    bot.config = configparser.ConfigParser()
    bot.db_manager.get_metadata.side_effect = metadata.get
    bot.db_manager.set_metadata.side_effect = metadata.__setitem__
    bot.command_manager.send_channel_message = AsyncMock(side_effect=results)
    with patch("requests.Session"):
        service = EarthquakeService(bot)
    service._format_quake = lambda quake: quake["id"]
    return service


def _poll_quakes(service, *features):
    service._session.get.return_value.json.return_value = {"features": features}
    send = service.bot.command_manager.send_channel_message
    send.reset_mock()
    asyncio.run(service._check_earthquakes())
    return [call.args[1] for call in send.await_args_list]


def test_earthquake_link_follows_the_alert_past_the_reply_limiter():
    service = _earthquake_service({}, True, True)
    url = "https://example.invalid/q1"
    assert _poll_quakes(service, _quake("q1", int(time.time() * 1000), url)) == ["q1", url]
    calls = service.bot.command_manager.send_channel_message.await_args_list
    assert calls[1].kwargs.get("skip_user_rate_limit") is True


@pytest.mark.parametrize("failure", [False, RuntimeError("offline")])
def test_earthquake_main_failure(failure):
    service = _earthquake_service({}, failure, True, True)
    quake = _quake("q1", int(time.time() * 1000), "link")
    assert _poll_quakes(service, quake) == ["q1"]
    assert not service.seen_event_ids
    assert service._last_posted_time_ms == 0
    assert _poll_quakes(service, quake) == ["q1", "link"]


@pytest.mark.parametrize("failure", [False, RuntimeError("offline")])
@pytest.mark.parametrize("gap", [0, 1000])
@pytest.mark.parametrize("same_poll", [True, False])
def test_earthquake_older_failure_newer_success(failure, gap, same_poll):
    metadata = {}
    now = int(time.time() * 1000)
    old, new = _quake("old", now - gap), _quake("new", now)
    service = _earthquake_service(metadata, failure, True)
    if same_poll:
        assert _poll_quakes(service, old, new) == ["old", "new"]
    else:
        assert _poll_quakes(service, old) == ["old"]
        service = _earthquake_service(metadata, True)
        assert _poll_quakes(service, new) == ["new"]
    assert service._last_posted_time_ms == 0
    assert service.seen_event_ids == {"new"}
    service = _earthquake_service(metadata, True)
    assert _poll_quakes(service, old, new) == ["old"]
    assert int(metadata["earthquake_last_posted_time"]) == now
    assert _poll_quakes(_earthquake_service(metadata), old, new) == []
    del metadata["earthquake_last_posted_time"]
    assert _poll_quakes(_earthquake_service(metadata), old, new) == []


def test_earthquake_equal_time_after_restart():
    now = int(time.time() * 1000)
    metadata = {"earthquake_last_posted_time": str(now - 1)}
    service = _earthquake_service(metadata, True, True)
    first, second = _quake("first", now), _quake("second", now)
    assert _poll_quakes(service, _quake("legacy", now - 1), first, second) == ["first", "second"]
    service = _earthquake_service(metadata, True)
    assert _poll_quakes(service, first, second, _quake("late", now)) == ["late"]


@pytest.mark.parametrize("failure", [False, RuntimeError("offline")])
def test_earthquake_link_failure(failure):
    metadata = {}
    service = _earthquake_service(metadata, True, failure)
    quake = _quake("q1", int(time.time() * 1000), "link")
    assert _poll_quakes(service, quake) == ["q1", "link"]
    service.logger.warning.assert_called_once()
    assert _poll_quakes(_earthquake_service(metadata), quake) == []


def test_earthquake_expired_failure_releases_progress():
    now = int(time.time() * 1000)
    old, new = _quake("old", now - 590_000), _quake("new", now)
    metadata = {}
    service = _earthquake_service(metadata, True, False)
    assert _poll_quakes(service, new, old) == ["new", "old"]
    service = _earthquake_service(metadata)
    with patch("modules.service_plugins.earthquake_service.datetime") as clock:
        clock.now.return_value = datetime.fromtimestamp(now / 1000 + 20, timezone.utc)
        assert _poll_quakes(service, new, old) == []
    service.logger.warning.assert_called_once_with("Giving up on expired earthquake alert: %s", "old")
    assert int(metadata["earthquake_last_posted_time"]) == now


def test_earthquake_skipped_alert_is_seen():
    service = _earthquake_service({})
    service._format_quake = lambda quake: ""
    assert _poll_quakes(service, _quake("skip", int(time.time() * 1000))) == []
    assert service.seen_event_ids == {"skip"}
