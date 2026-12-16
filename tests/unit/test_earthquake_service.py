#!/usr/bin/env python3
"""Earthquake alert delivery: retries, high-water progress and restart."""

import asyncio
import configparser
import time
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from modules.command_manager import ChannelSendOutcome


def _quake(event_id, timestamp, url=""):
    return {"id": event_id, "properties": {"time": timestamp, "place": event_id, "url": url}}


def _earthquake_service(metadata, *results):
    from modules.service_plugins.earthquake_service import EarthquakeService

    bot = MagicMock()
    bot.config = configparser.ConfigParser()
    if metadata is None:
        bot.db_manager = None
    else:
        bot.db_manager.get_metadata.side_effect = metadata.get
        bot.db_manager.set_metadata.side_effect = metadata.__setitem__
    replies = iter(results)

    async def send_main(*args, **kwargs):
        result = next(replies)
        if isinstance(result, Exception):
            raise result
        return ChannelSendOutcome(int(result), 1) if isinstance(result, bool) else result

    bot.command_manager.send_channel_message_outcome = AsyncMock(side_effect=send_main)
    bot.command_manager.send_channel_message = AsyncMock(side_effect=replies)
    with patch("requests.Session"):
        service = EarthquakeService(bot)
    service._format_quake = lambda quake: quake["id"]
    return service


def _poll_quakes(service, *features):
    service._session.get.return_value.json.return_value = {"features": features}
    manager = service.bot.command_manager
    manager.reset_mock()
    asyncio.run(service._check_earthquakes())
    return [
        call.args[1] for call in manager.mock_calls
        if call[0] in ("send_channel_message_outcome", "send_channel_message")
    ]


def test_earthquake_link_follows_the_alert_past_the_reply_limiter():
    service = _earthquake_service({}, True, True)
    url = "https://example.invalid/q1"
    assert _poll_quakes(service, _quake("q1", int(time.time() * 1000), url)) == ["q1", url]
    calls = service.bot.command_manager.send_channel_message.await_args_list
    assert calls[0].kwargs.get("skip_user_rate_limit") is True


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


def test_earthquake_progress_without_database():
    service = _earthquake_service(None, True)
    now = int(time.time() * 1000)
    quake = _quake("q1", now)
    assert _poll_quakes(service, quake) == ["q1"]
    assert service._last_posted_time_ms == now
    assert _poll_quakes(service, quake) == []


@pytest.mark.parametrize("raw", [
    "not JSON",
    '{"watermark": 200, "completed": {"q": 200}}',
    '{"watermark": 200, "completed": [], "pending": {}}',
    '{"watermark": null, "completed": {"q": 200}, "pending": {"p": 300}}',
    '{"watermark": 200, "completed": {}, "pending": {"p": "bad"}}',
])
def test_earthquake_invalid_progress_keeps_legacy_timestamp(raw):
    service = _earthquake_service({"earthquake_last_posted_time": "100", "earthquake_alert_progress": raw})
    service.logger.warning.assert_called_once_with("Invalid earthquake alert progress")
    assert service._last_posted_time_ms == 100
    assert not service.seen_event_ids
    assert not service._pending


def test_earthquake_older_snapshot_is_ignored():
    service = _earthquake_service({
        "earthquake_last_posted_time": "200",
        "earthquake_alert_progress": '{"watermark": 100, "completed": {"q": 100}, "pending": {"p": 300}}',
    })
    assert service._last_posted_time_ms == 200
    assert not service.seen_event_ids
    assert not service._pending


def test_earthquake_at_window_start_remains_retryable():
    service = _earthquake_service({}, False, True)
    now = 1_800_000_000
    cutoff = (now - service.time_window_minutes * 60) * 1000
    quake = _quake("edge", cutoff)
    with patch("modules.service_plugins.earthquake_service.datetime") as clock:
        clock.now.return_value = datetime.fromtimestamp(now, timezone.utc)
        assert _poll_quakes(service, _quake("expired", cutoff - 1), quake) == ["edge"]
        assert _poll_quakes(service) == []
        assert service._pending == {"edge": cutoff}
        assert _poll_quakes(service, quake) == ["edge"]


def test_earthquake_completed_ids_survive_seen_history_trim():
    service = _earthquake_service({}, True, True)
    now = int(time.time() * 1000)
    quakes = [_quake("a", now), _quake("b", now)]
    with patch("modules.service_plugins.earthquake_service.SEEN_IDS_MAX", 1):
        assert _poll_quakes(service, *quakes) == ["a", "b"]
        assert len(service.seen_event_ids) == 1
        assert _poll_quakes(service, *quakes) == []


def test_earthquake_snapshot_keeps_successes_from_boundary_through_gaps():
    metadata = {}
    service = _earthquake_service(metadata, True, True, False, True, False)
    now = int(time.time() * 1000)
    ids = ["past", "boundary", "first_gap", "later", "second_gap"]
    quakes = [_quake(key, now - 4 + i) for i, key in enumerate(ids)]
    assert _poll_quakes(service, *quakes) == ids

    restored = _earthquake_service(metadata, True, True)
    assert restored._last_posted_time_ms == now - 3
    assert restored.seen_event_ids == {"boundary", "later"}
    assert _poll_quakes(restored, *quakes) == ["first_gap", "second_gap"]
    assert restored._last_posted_time_ms == now


def test_partial_quake_reuses_text_and_progress_after_exception():
    metadata = {}
    service = _earthquake_service(metadata, ChannelSendOutcome(2, 4), RuntimeError("offline"), ChannelSendOutcome(4, 4))
    quake = _quake("q", int(time.time() * 1000))
    service._format_quake = MagicMock(side_effect=["original", "changed"])
    send = service.bot.command_manager.send_channel_message_outcome
    for start in (0, 2, 2):
        assert _poll_quakes(service, quake) == ["original"]
        assert send.await_args.kwargs["start_chunk"] == start
        assert "original" not in metadata["earthquake_alert_progress"]
    service._format_quake.assert_called_once()
    assert not service._alert_progress
    assert not service._pending
    assert service.seen_event_ids == {"q"}


def test_partial_quake_expires_from_pending():
    service = _earthquake_service({}, ChannelSendOutcome(1, 2))
    now = int(time.time())
    assert _poll_quakes(service, _quake("q", now * 1000)) == ["q"]
    assert "q" in service._alert_progress
    with patch("modules.service_plugins.earthquake_service.datetime") as clock:
        clock.now.return_value = datetime.fromtimestamp(now + service.time_window_minutes * 60 + 1, timezone.utc)
        assert _poll_quakes(service) == []
    assert not service._pending
    assert not service._alert_progress
