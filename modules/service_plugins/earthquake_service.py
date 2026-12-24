#!/usr/bin/env python3
"""
Earthquake Alert Service for MeshCore Bot
Polls USGS Earthquake API and notifies a channel when earthquakes occur in a configured region.
"""

import asyncio
import contextlib  # noqa: F401  importable from this module on dev
import json as _json
from datetime import datetime, timedelta, timezone
from enum import Enum as _Enum
from typing import Any, Optional

import requests

from ..channel_retry import PartialSend, send_with_progress
from .base_service import BaseServicePlugin

# California bounding box defaults (decimal degrees)
DEFAULT_MIN_LAT = 32.5
DEFAULT_MAX_LAT = 42.0
DEFAULT_MIN_LON = -124.5
DEFAULT_MAX_LON = -114.0
USGS_QUERY_URL = "https://earthquake.usgs.gov/fdsnws/event/1/query"
SEEN_IDS_MAX = 500
METADATA_KEY_LAST_POSTED_TIME = "earthquake_last_posted_time"
_PROGRESS_KEY = "earthquake_alert_progress"


class _Outcome(_Enum):
    SKIPPED = "skipped"
    FAILED = "failed"
    ACCEPTED = "accepted"


class EarthquakeService(BaseServicePlugin):
    """Service that polls USGS for earthquakes in a region and posts alerts to a channel."""

    config_section = "Earthquake_Service"
    description = "Earthquake alerts for a configured region (USGS API)"

    # Web-viewer settings schema (see modules/settings_schema.py)
    settings_schema = [
        {
            "key": "channel",
            "label": "Channel",
            "type": "str",
            "default": "general",
            "help": "Channel name to post alerts to (e.g. #alerts).",
            "required": True,
        },
        {
            "key": "poll_interval",
            "label": "Poll interval",
            "type": "int",
            "min": 1000,
            "default": 60000,
            "unit": "ms",
            "help": "How often to poll USGS, in milliseconds.",
        },
        {
            "key": "time_window_minutes",
            "label": "Time window",
            "type": "int",
            "min": 1,
            "default": 10,
            "unit": "min",
            "help": "Look-back window for new events, in minutes.",
        },
        {
            "key": "min_magnitude",
            "label": "Minimum magnitude",
            "type": "float",
            "min": 0,
            "max": 10,
            "default": 3.0,
            "help": "Only alert on quakes at or above this magnitude.",
        },
        {
            "key": "minlatitude", "label": "Min latitude", "type": "float",
            "min": -90, "max": 90, "default": DEFAULT_MIN_LAT,
            "help": "Southern bound of the monitored region.",
        },
        {
            "key": "maxlatitude", "label": "Max latitude", "type": "float",
            "min": -90, "max": 90, "default": DEFAULT_MAX_LAT,
            "help": "Northern bound of the monitored region.",
        },
        {
            "key": "minlongitude", "label": "Min longitude", "type": "float",
            "min": -180, "max": 180, "default": DEFAULT_MIN_LON,
            "help": "Western bound of the monitored region.",
        },
        {
            "key": "maxlongitude", "label": "Max longitude", "type": "float",
            "min": -180, "max": 180, "default": DEFAULT_MAX_LON,
            "help": "Eastern bound of the monitored region.",
        },
        {
            "key": "send_link",
            "label": "Include USGS link",
            "type": "bool",
            "default": True,
            "help": "Append a link to the USGS event page in alerts.",
        },
        {"key": "flood_scope", "label": "Flood scope", "type": "str", "default": "",
         "help": "Optional regional TC_FLOOD scope for mesh posts (e.g. #west)."},
    ]

    def __init__(self, bot: Any) -> None:
        super().__init__(bot)

        section = "Earthquake_Service"
        self.channel = self.bot.config.get(section, "channel", fallback="general")
        poll_ms = self.bot.config.getint(section, "poll_interval", fallback=60000)
        self.poll_interval_seconds = poll_ms / 1000.0
        self.time_window_minutes = self.bot.config.getint(
            section, "time_window_minutes", fallback=10
        )
        self.min_magnitude = self.bot.config.getfloat(
            section, "min_magnitude", fallback=3.0
        )
        self.minlatitude = self.bot.config.getfloat(
            section, "minlatitude", fallback=DEFAULT_MIN_LAT
        )
        self.maxlatitude = self.bot.config.getfloat(
            section, "maxlatitude", fallback=DEFAULT_MAX_LAT
        )
        self.minlongitude = self.bot.config.getfloat(
            section, "minlongitude", fallback=DEFAULT_MIN_LON
        )
        self.maxlongitude = self.bot.config.getfloat(
            section, "maxlongitude", fallback=DEFAULT_MAX_LON
        )
        self.send_link = self.bot.config.getboolean(
            section, "send_link", fallback=True
        )

        self._running = False
        self._poll_task: Optional[asyncio.Task] = None
        self._last_posted_time_ms: int = self._load_last_posted_time_ms()
        self._completed: dict[str, int] = {}
        self._alert_progress: dict[str, PartialSend] = {}
        self._pending: dict[str, int] = {}
        self._load_progress()
        self.seen_event_ids: set[str] = set(self._completed)
        self._session = requests.Session()

        self.logger.info(
            "Earthquake service initialized: channel=%s, region lat %.1f–%.1f lon %.1f–%.1f, M>=%.1f",
            self.channel,
            self.minlatitude,
            self.maxlatitude,
            self.minlongitude,
            self.maxlongitude,
            self.min_magnitude,
        )

    async def start(self) -> None:
        if not self.enabled:
            self.logger.info("Earthquake service is disabled, not starting")
            return
        self._running = True
        self.logger.info("Starting earthquake service")
        self._poll_task = asyncio.create_task(self._poll_loop())
        self.logger.info("Earthquake service started")

    async def stop(self) -> None:
        self._running = False
        self.logger.info("Stopping earthquake service")
        await self._cancel_tasks(self._poll_task)
        self._poll_task = None
        self._session.close()
        self.logger.info("Earthquake service stopped")

    def _load_last_posted_time_ms(self) -> int:
        """Load last posted event time (ms) from bot_metadata to avoid reposts after restart."""
        if not getattr(self.bot, "db_manager", None):
            return 0
        raw = self.bot.db_manager.get_metadata(METADATA_KEY_LAST_POSTED_TIME)
        if not raw:
            return 0
        try:
            return int(raw)
        except ValueError:
            return 0

    def _load_progress(self) -> None:
        if not getattr(self.bot, "db_manager", None):
            return
        raw = self.bot.db_manager.get_metadata(_PROGRESS_KEY)
        if not raw:
            return
        try:
            state = _json.loads(raw)
            completed = {k: int(t) for k, t in state["completed"].items()}
            pending = {k: int(t) for k, t in state["pending"].items()}
            watermark = int(state["watermark"])
        except (ValueError, TypeError, KeyError, AttributeError):
            self.logger.warning("Invalid earthquake alert progress")
            return
        if watermark >= self._last_posted_time_ms:
            self._last_posted_time_ms = watermark
            self._completed = completed
            self._pending = pending

    async def _poll_loop(self) -> None:
        self.logger.info(
            "Earthquake poll loop started (interval=%.1fs, window=%d min)",
            self.poll_interval_seconds,
            self.time_window_minutes,
        )
        await self.run_periodic(
            self._check_earthquakes, lambda: self.poll_interval_seconds, "Error in earthquake poll loop"
        )

    async def _check_earthquakes(self) -> None:
        end_time = datetime.now(timezone.utc)
        start_time = end_time - timedelta(minutes=self.time_window_minutes)
        params = {
            "format": "geojson",
            "starttime": start_time.strftime("%Y-%m-%dT%H:%M:%S"),
            "endtime": end_time.strftime("%Y-%m-%dT%H:%M:%S"),
            "minmagnitude": self.min_magnitude,
            "minlatitude": self.minlatitude,
            "maxlatitude": self.maxlatitude,
            "minlongitude": self.minlongitude,
            "maxlongitude": self.maxlongitude,
            "orderby": "magnitude",
        }

        loop = asyncio.get_running_loop()
        try:
            response = await loop.run_in_executor(
                None,
                lambda: self._session.get(USGS_QUERY_URL, params=params, timeout=10),
            )
            response.raise_for_status()
            data = response.json()
        except requests.exceptions.RequestException as e:
            self.logger.warning("USGS request failed: %s", e)
            return
        except (ValueError, KeyError) as e:
            self.logger.warning("USGS response parse error: %s", e)
            return

        cutoff = int(start_time.timestamp() * 1000)
        changed = False
        for event_id, timestamp in list(self._pending.items()):
            if timestamp < cutoff:
                self.logger.warning("Giving up on expired earthquake alert: %s", event_id)
                del self._pending[event_id]
                self._alert_progress.pop(event_id, None)
                changed = True

        # Legacy timestamps have no IDs, so their entire millisecond stays closed.
        boundary_known = self._last_posted_time_ms in self._completed.values()
        for quake in data.get("features", []):
            event_id = quake.get("id")
            event_time_ms = quake.get("properties", {}).get("time") or 0
            if not event_id or event_id in self.seen_event_ids or event_id in self._completed:
                continue
            if event_time_ms < cutoff or event_time_ms < self._last_posted_time_ms:
                continue
            if event_time_ms == self._last_posted_time_ms and not boundary_known:
                continue

            outcome = await self._send_alert(quake)
            changed = True
            if outcome is _Outcome.FAILED:
                self._pending[event_id] = event_time_ms
                continue
            self._pending.pop(event_id, None)
            self._completed[event_id] = event_time_ms
            self.seen_event_ids.add(event_id)

        if changed:
            self._save_progress()

        if len(self.seen_event_ids) > SEEN_IDS_MAX:
            self.seen_event_ids = set(list(self.seen_event_ids)[-SEEN_IDS_MAX:])

    async def _send_alert(self, quake: dict) -> _Outcome:
        event_id = quake["id"]
        try:
            prior = self._alert_progress.get(event_id)
            text = prior.text if prior else self._format_quake(quake)
            if not text:
                return _Outcome.SKIPPED
            outcome = await send_with_progress(
                self.bot.command_manager, self._alert_progress, event_id,
                self.channel, text, scope=self.get_mesh_flood_scope(),
            )
            if not outcome.ok:
                self.logger.warning("Earthquake alert not accepted: %s", event_id)
                return _Outcome.FAILED
        except Exception as e:
            self.logger.error("Error sending earthquake alert: %s", e)
            return _Outcome.FAILED

        url_detail = quake.get("properties", {}).get("url", "")
        if self.send_link and url_detail:
            try:
                # Second part of the same post: the reply limiter already let the first through.
                if not await self.bot.command_manager.send_channel_message(
                    self.channel, url_detail, scope=self.get_mesh_flood_scope(),
                    skip_user_rate_limit=True,
                ):
                    self.logger.warning("Earthquake link not accepted: %s", event_id)
            except Exception as e:
                # The alert itself was accepted, so this never re-sends it.
                self.logger.warning("Earthquake link failed: %s: %s", event_id, e)
        self.logger.info("Earthquake alert sent: %s", event_id)
        return _Outcome.ACCEPTED

    def _save_progress(self) -> None:
        # Keep successes at the boundary and beyond any gap, even if USGS omits
        # the failed event from the next poll.
        oldest = min(self._pending.values(), default=None)
        watermark = max(
            (t for t in self._completed.values() if oldest is None or t < oldest),
            default=self._last_posted_time_ms,
        )
        self._completed = {k: t for k, t in self._completed.items() if t >= watermark}
        if getattr(self.bot, "db_manager", None):
            # Save a complete snapshot before updating the legacy timestamp.
            state = {"watermark": watermark, "completed": self._completed, "pending": self._pending}
            self.bot.db_manager.set_metadata(_PROGRESS_KEY, _json.dumps(state))
            if watermark > self._last_posted_time_ms:
                self.bot.db_manager.set_metadata(METADATA_KEY_LAST_POSTED_TIME, str(watermark))
        self._last_posted_time_ms = watermark

    def _format_quake(self, quake: dict) -> str:
        props = quake.get("properties", {})
        geometry = quake.get("geometry", {})
        coords = geometry.get("coordinates", [])

        mag = props.get("mag")
        mag_type = props.get("magType", "")
        place = props.get("place", "Unknown location")
        depth = coords[2] if len(coords) > 2 else None
        lon = coords[0] if len(coords) > 0 else None
        lat = coords[1] if len(coords) > 1 else None

        quake_time_ms = props.get("time")
        if quake_time_ms:
            quake_time = datetime.fromtimestamp(
                quake_time_ms / 1000, tz=timezone.utc
            )
            time_str = quake_time.strftime("%H:%M:%S UTC")
        else:
            time_str = "Unknown"

        parts = ["Earthquake M%.1f" % (mag if mag is not None else 0)]
        if mag_type:
            parts[0] += f" {mag_type}"
        parts.append(place)
        parts.append(time_str)
        if depth is not None:
            parts.append("depth %s km" % (int(depth) if isinstance(depth, (int, float)) else depth))
        if lat is not None and lon is not None:
            parts.append(f"{lat:.2f}N {abs(lon):.2f}W")

        # When send_link is true the link is sent in a separate follow-up message
        return " | ".join(str(p) for p in parts)
