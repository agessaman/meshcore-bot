"""PacketCapture MQTT reconnection behaviour (issue #248).

paho owns reconnection once loop_start() is running. The watchdog must observe
rather than drive the socket, brokers must not share a client ID, and a renewed
token has to be put in force before the old one expires.
"""

from __future__ import annotations

import asyncio
import configparser
import logging
import threading
from unittest.mock import AsyncMock, MagicMock

import pytest

from modules.service_plugins.packet_capture_service import PacketCaptureService


def _bot_from_ini(ini: str) -> MagicMock:
    cp = configparser.ConfigParser()
    cp.read_string(ini.strip())
    bot = MagicMock()
    bot.config = cp
    return bot


def _service() -> PacketCaptureService:
    svc = object.__new__(PacketCaptureService)
    svc.logger = logging.getLogger("test-packet-capture")
    svc.debug = False
    svc.mqtt_enabled = True
    svc.mqtt_clients = []
    svc.should_exit = False
    return svc


def _client_info(svc, *, connected: bool, thread_alive: bool | None, **config) -> dict:
    client = MagicMock()
    client.is_connected.return_value = connected

    def start_loop():
        client._thread = MagicMock()
        client._thread.is_alive.return_value = True

    client.loop_start.side_effect = start_loop
    if thread_alive is None:
        client._thread = None
    else:
        thread = MagicMock()
        thread.is_alive.return_value = thread_alive
        client._thread = thread
    info = {
        "client": client,
        "config": {"host": "broker.example", **config},
        "connected": connected,
        "token_exp": None,
        "down_since": None,
        "stall_warned": False,
        "cycle_lock": asyncio.Lock(),
    }
    svc.mqtt_clients.append(info)
    return info


# --- client identity -------------------------------------------------------


def test_generated_client_ids_are_distinct_per_broker(monkeypatch):
    """Brokers behind one cluster evict each other when they share an ID."""
    bot = _bot_from_ini(
        """
        [Bot]
        bot_name = observer
        [PacketCapture]
        enabled = true
        mqtt1_server = mqtt-a.waev.app
        mqtt2_server = mqtt-b.waev.app
        """
    )
    svc = _service()
    svc.bot = bot
    svc.mqtt_brokers = PacketCaptureService._parse_mqtt_brokers(svc, bot.config)

    created_ids = []

    def fake_client(client_id=None, transport=None):
        created_ids.append(client_id)
        client = MagicMock()
        client.is_connected.return_value = True
        return client

    fake_mqtt = MagicMock()
    fake_mqtt.Client.side_effect = fake_client
    monkeypatch.setattr("modules.service_plugins.packet_capture_service.mqtt", fake_mqtt)

    asyncio.run(PacketCaptureService.connect_mqtt_brokers(svc))

    assert len(created_ids) == 2
    assert created_ids[0] != created_ids[1]


def test_explicit_client_id_is_respected(monkeypatch):
    bot = _bot_from_ini(
        """
        [Bot]
        bot_name = observer
        [PacketCapture]
        enabled = true
        mqtt1_server = mqtt-a.waev.app
        mqtt1_client_id = my-fixed-id
        """
    )
    svc = _service()
    svc.bot = bot
    svc.mqtt_brokers = PacketCaptureService._parse_mqtt_brokers(svc, bot.config)

    created_ids = []
    fake_mqtt = MagicMock()
    fake_mqtt.Client.side_effect = lambda client_id=None, transport=None: (
        created_ids.append(client_id) or MagicMock()
    )
    monkeypatch.setattr("modules.service_plugins.packet_capture_service.mqtt", fake_mqtt)

    asyncio.run(PacketCaptureService.connect_mqtt_brokers(svc))
    assert created_ids == ["my-fixed-id"]


# --- watchdog --------------------------------------------------------------


def test_watchdog_does_not_reconnect_while_paho_retries():
    """The storm in #248: reconnect() called under a live network thread."""
    svc = _service()
    info = _client_info(svc, connected=False, thread_alive=True)

    asyncio.run(svc._check_mqtt_client(info, now=1000.0))

    info["client"].reconnect.assert_not_called()
    info["client"].connect.assert_not_called()
    info["client"].disconnect.assert_not_called()
    assert info["connected"] is False


def test_watchdog_restarts_a_dead_network_loop():
    svc = _service()
    info = _client_info(svc, connected=False, thread_alive=False)

    asyncio.run(svc._check_mqtt_client(info, now=1000.0))

    info["client"].reconnect.assert_called_once()
    info["client"].loop_start.assert_called_once()


def test_watchdog_restarts_when_no_thread_was_ever_started():
    svc = _service()
    info = _client_info(svc, connected=False, thread_alive=None)

    asyncio.run(svc._check_mqtt_client(info, now=1000.0))

    info["client"].reconnect.assert_called_once()


def test_watchdog_clears_downtime_once_connected():
    svc = _service()
    info = _client_info(svc, connected=False, thread_alive=True)
    asyncio.run(svc._check_mqtt_client(info, now=1000.0))
    assert info["down_since"] == 1000.0

    info["client"].is_connected.return_value = True
    asyncio.run(svc._check_mqtt_client(info, now=1030.0))

    assert info["connected"] is True
    assert info["down_since"] is None


def test_watchdog_warns_once_when_an_outage_persists(caplog):
    svc = _service()
    info = _client_info(svc, connected=False, thread_alive=True)

    asyncio.run(svc._check_mqtt_client(info, now=1000.0))
    with caplog.at_level(logging.WARNING, logger="test-packet-capture"):
        asyncio.run(svc._check_mqtt_client(info, now=1000.0 + svc.MQTT_STALL_WARN_AFTER))
        asyncio.run(svc._check_mqtt_client(info, now=1000.0 + svc.MQTT_STALL_WARN_AFTER + 30))

    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1


def test_watchdog_refreshes_an_expiring_token_without_touching_the_socket():
    svc = _service()
    info = _client_info(svc, connected=False, thread_alive=True, use_auth_token=True)
    info["token_exp"] = 1000.0 + 10  # inside the refresh margin

    renewed = []

    async def fake_renew(client_info):
        renewed.append(client_info)
        return True

    svc._renew_mqtt_auth_token = fake_renew
    asyncio.run(svc._check_mqtt_client(info, now=1000.0))

    assert renewed == [info]
    info["client"].reconnect.assert_not_called()


def test_watchdog_leaves_a_valid_token_alone():
    svc = _service()
    info = _client_info(svc, connected=False, thread_alive=True, use_auth_token=True)
    info["token_exp"] = 1000.0 + 3600

    renewed = []

    async def fake_renew(client_info):
        renewed.append(client_info)
        return True

    svc._renew_mqtt_auth_token = fake_renew
    asyncio.run(svc._check_mqtt_client(info, now=1000.0))

    assert renewed == []


# --- connection cycling ----------------------------------------------------


def test_cycle_serializes_teardown_before_reconnect():
    """loop_stop() must join the network thread before this one drives the socket."""
    svc = _service()
    info = _client_info(svc, connected=True, thread_alive=True)
    calls = []
    for name in ("disconnect", "loop_stop", "reconnect", "loop_start"):
        getattr(info["client"], name).side_effect = (
            lambda *_a, _n=name, **_kw: calls.append(_n)
        )

    asyncio.run(svc._cycle_mqtt_client(info, "test"))

    assert calls == ["disconnect", "loop_stop", "reconnect", "loop_start"]


def _schedule_one_renewal(svc, info, monkeypatch):
    info["config"].update(use_auth_token=True, jwt_renewal_interval=3600)
    svc.bot = MagicMock()
    svc.bot.meshcore.self_info = {"public_key": "abcd"}
    svc.auth_token_method = "device"
    svc.jwt_ttl_seconds = 86400
    svc.private_key_hex = svc.owner_public_key = svc.owner_email = None
    svc.global_iata = "SEA"
    svc._wait_with_shutdown = AsyncMock(side_effect=[False, True])
    monkeypatch.setattr(
        "modules.service_plugins.packet_capture_service.create_auth_token_async",
        AsyncMock(return_value="fresh"),
    )


def test_old_callbacks_after_jwt_cycle_cannot_change_either_broker(monkeypatch):
    async def run():
        svc = _service()
        svc._get_bot_name = lambda: "test"
        svc.mqtt_brokers = [{"host": host, "port": 1883} for host in ("a.example", "b.example")]
        fake_mqtt = MagicMock()
        fake_mqtt.Client.side_effect = [MagicMock(), MagicMock()]
        monkeypatch.setattr("modules.service_plugins.packet_capture_service.mqtt", fake_mqtt)
        monkeypatch.setattr("socket.gethostbyname", lambda host: "127.0.0.1")
        sleep = asyncio.sleep
        monkeypatch.setattr(asyncio, "sleep", lambda delay: sleep(0))
        await svc.connect_mqtt_brokers()
        first, second = svc.mqtt_clients
        for info in svc.mqtt_clients:
            client = info["client"]
            client.is_connected.return_value = True
            await asyncio.to_thread(client.on_connect, client, None, {}, 0)
        await sleep(0)
        assert first["connected"] and second["connected"]
        old = first["client"]
        stale_disconnect, stale_connect = old.on_disconnect, old.on_connect
        _schedule_one_renewal(svc, first, monkeypatch)
        await svc.jwt_renewal_scheduler_for_client(first)
        old.username_pw_set.assert_called_once_with("v1_ABCD", "fresh")
        current = first["client"]
        await asyncio.to_thread(current.on_connect, current, None, {}, 0)
        await asyncio.to_thread(stale_disconnect, old, None, 7)
        await sleep(0)
        assert first["connected"] and second["connected"] and svc.mqtt_connected

        current.on_disconnect(current, None, 0)
        stale_connect(old, None, {}, 0)
        await sleep(0)
        assert not first["connected"] and svc.mqtt_connected
        second["client"].on_disconnect(second["client"], None, 0)
        await sleep(0)
        assert not svc.mqtt_connected

    asyncio.run(run())


def test_monitor_and_watchdog_during_jwt_teardown_share_one_cycle(monkeypatch):
    async def run():
        svc = _service()
        info = _client_info(svc, connected=True, thread_alive=True)
        _schedule_one_renewal(svc, info, monkeypatch)
        client = info["client"]
        loop = asyncio.get_running_loop()
        stopped = asyncio.Event()
        resume = threading.Event()

        def stop_loop():
            client.is_connected.return_value = False
            client._thread = None
            loop.call_soon_threadsafe(stopped.set)
            assert resume.wait(5)

        client.loop_stop.side_effect = stop_loop
        start_loop = client.loop_start.side_effect

        def reconnect():
            start_loop()
            client.is_connected.return_value = True

        client.loop_start.side_effect = reconnect
        sleep = asyncio.sleep
        monitor_passes = 0

        async def tick(delay):
            nonlocal monitor_passes
            if delay == 30:
                monitor_passes += 1
                if monitor_passes > 1:
                    raise asyncio.CancelledError
            await sleep(0)

        monkeypatch.setattr(asyncio, "sleep", tick)
        renewal = asyncio.create_task(svc.jwt_renewal_scheduler_for_client(info))
        try:
            await asyncio.wait_for(stopped.wait(), 2)
            monitor = asyncio.create_task(svc.mqtt_reconnection_monitor())
            check = asyncio.create_task(svc._check_mqtt_client(info, now=1000))
            await sleep(0)
            await sleep(0)
        finally:
            resume.set()
        await asyncio.gather(renewal, monitor, check)
        assert monitor_passes == 2
        client.reconnect.assert_called_once()
        assert info["connected"] and svc.mqtt_connected

    asyncio.run(run())


def test_cancellation_holds_ownership_until_executor_finishes():
    async def run():
        svc = _service()
        info = _client_info(svc, connected=True, thread_alive=True)
        loop = asyncio.get_running_loop()
        started = asyncio.Event()
        resume = threading.Event()

        def disconnect():
            loop.call_soon_threadsafe(started.set)
            assert resume.wait(5)

        info["client"].disconnect.side_effect = disconnect
        cycle = asyncio.create_task(svc._cycle_mqtt_client(info, "renewal"))
        try:
            await asyncio.wait_for(started.wait(), 2)
            cycle.cancel()
            await asyncio.sleep(0)
            assert info["cycle_lock"].locked()
            assert not await svc._cycle_mqtt_client(info, "watchdog")
        finally:
            resume.set()
        with pytest.raises(asyncio.CancelledError):
            await cycle
        assert not info["cycle_lock"].locked()
        info["client"].reconnect.assert_not_called()

    asyncio.run(run())


def test_dead_thread_overrides_stale_connected_snapshot(monkeypatch):
    svc = _service()
    info = _client_info(svc, connected=True, thread_alive=False)
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    asyncio.run(svc._check_mqtt_client(info, now=1000))
    info["client"].reconnect.assert_called_once()


def test_failed_cycle_releases_broker_for_retry(monkeypatch):
    async def run():
        svc = _service()
        info = _client_info(svc, connected=True, thread_alive=False)
        client = info["client"]
        start_loop = client.loop_start.side_effect
        client.loop_start.side_effect = RuntimeError("failed")
        monkeypatch.setattr(asyncio, "sleep", AsyncMock())
        assert not await svc._cycle_mqtt_client(info, "first")
        assert not info["connected"] and not svc.mqtt_connected
        client.loop_start.side_effect = start_loop
        assert await svc._cycle_mqtt_client(info, "retry")
        assert client.reconnect.call_count == 2
        assert svc.mqtt_connected

    asyncio.run(run())


def test_aggregate_tracks_individual_watchdog_observations():
    svc = _service()
    first = _client_info(svc, connected=False, thread_alive=True)
    second = _client_info(svc, connected=False, thread_alive=True)
    for info, connected, expected in (
        (first, True, True), (second, True, True), (first, False, True), (second, False, False)
    ):
        info["client"].is_connected.return_value = connected
        asyncio.run(svc._check_mqtt_client(info, now=1000))
        assert svc.mqtt_connected is expected


# --- config ----------------------------------------------------------------


def test_keepalive_defaults_and_overrides():
    bot = _bot_from_ini(
        """
        [PacketCapture]
        enabled = false
        mqtt1_server = a.example
        mqtt2_server = b.example
        mqtt2_keepalive = 30
        """
    )
    svc = object.__new__(PacketCaptureService)
    svc.bot = bot
    brokers = PacketCaptureService._parse_mqtt_brokers(svc, bot.config)
    assert brokers[0]["keepalive"] == 60
    assert brokers[1]["keepalive"] == 30


def test_jwt_reconnect_on_renew_defaults_on():
    bot = _bot_from_ini(
        """
        [PacketCapture]
        enabled = false
        mqtt1_server = a.example
        mqtt2_server = b.example
        mqtt2_jwt_reconnect_on_renew = false
        """
    )
    svc = object.__new__(PacketCaptureService)
    svc.bot = bot
    brokers = PacketCaptureService._parse_mqtt_brokers(svc, bot.config)
    assert brokers[0]["jwt_reconnect_on_renew"] is True
    assert brokers[1]["jwt_reconnect_on_renew"] is False


# --- logging ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("rc", "fragment"),
    [(7, "rc=7"), (2, "rc=2")],
)
def test_disconnect_reason_names_the_paho_error(rc, fragment):
    reason = PacketCaptureService._disconnect_reason(rc)
    assert fragment in reason
    # A bare number reads as a CONNACK code; the description is the point.
    assert reason != fragment
