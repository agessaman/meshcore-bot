"""Unit tests for modules.clients.corescope_client.

No network: every test drives the client through a fake ``requests.Session``. The
fixture in ``tests/fixtures/corescope/`` is a real response from a CoreScope
instance, trimmed to six observations from four observers: a route heard by two
observers, nested prefixes, a 12-hop outlier and a one-hop route.
"""

import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import requests

from modules.clients.corescope_client import (
    MAX_RESPONSE_BYTES,
    TIMEOUT_SECONDS,
    CoreScopeClient,
    normalize_base_url,
    validate_hops,
)

FIXTURE = Path(__file__).parent.parent / "fixtures" / "corescope" / "packet-7ba8bf11.json"
HASH = "7ba8bf1119ca1fe1"
BASE = "https://analyzer.example.net"


def _fixture_text() -> str:
    return FIXTURE.read_text(encoding="utf-8")


def _body(*paths, observers=None):
    """A response body with one observation per path (``None`` = no path_json)."""
    observations = []
    for i, path in enumerate(paths):
        obs = {"observer_id": (observers or {}).get(i, f"obs{i}")}
        if path is not None:
            obs["path_json"] = path if isinstance(path, str) else json.dumps(path)
        observations.append(obs)
    return json.dumps({"packet": {"hash": HASH, "observations": observations}})


def _response(*, status=200, body="", headers=None):
    raw = body.encode("utf-8") if isinstance(body, str) else body
    response = MagicMock(spec=requests.Response)
    response.status_code = status
    response.headers = headers or {}
    response.iter_content = lambda chunk_size=65536: [
        raw[i:i + chunk_size] for i in range(0, len(raw), chunk_size)
    ]
    response.close = MagicMock()
    return response


def _client(*, body=None, status=200, headers=None, raises=None, base=BASE):
    session = MagicMock(spec=requests.Session)
    if raises is not None:
        session.get.side_effect = raises
    else:
        session.get.return_value = _response(
            status=status,
            body=_fixture_text() if body is None else body,
            headers=headers,
        )
    return CoreScopeClient(base, session=session), session


class TestNormalizeBaseUrl:
    def test_adds_https_when_no_scheme(self):
        assert normalize_base_url("analyzer.example.net") == "https://analyzer.example.net"

    def test_strips_trailing_slash_and_whitespace(self):
        assert normalize_base_url("  https://a.example/  ") == "https://a.example"

    def test_keeps_an_explicit_http_scheme(self):
        assert normalize_base_url("http://localhost:8080") == "http://localhost:8080"

    @pytest.mark.parametrize("value", ["", "   ", None, "ftp://a.example", "https://"])
    def test_unusable_values_are_not_configured(self, value):
        assert normalize_base_url(value) == ""


class TestMapUrl:
    def test_ends_in_paths_all_and_lowercases_the_hash(self):
        client, _ = _client()
        assert client.map_url(HASH.upper()) == f"{BASE}/#/map?packet={HASH}&paths=all"

    @pytest.mark.parametrize("bad", ["", "7ba8", "zz" * 8, HASH + "00", "../../etc/passwd"])
    def test_empty_for_anything_but_a_packet_hash(self, bad):
        client, _ = _client()
        assert client.map_url(bad) == ""

    def test_empty_when_unconfigured(self):
        client, _ = _client(base="")
        assert client.map_url(HASH) == ""


class TestValidateHops:
    @pytest.mark.parametrize("hops, expected", [
        ([], []),
        (["DB82", "E34C"], ["db82", "e34c"]),
        (["a1", "b2", "c3"], ["a1", "b2", "c3"]),
        (["a1b2c3"], ["a1b2c3"]),
        ([" Ab "], ["ab"]),
    ])
    def test_accepts_plausible_paths(self, hops, expected):
        assert validate_hops(hops) == expected

    @pytest.mark.parametrize("hops", [
        None,
        "db82,e34c",
        ["db82", 7],
        ["xyz1"],
        ["a"],
        ["a1b2c3d4"],
        ["a1", "b2c3"],
        ["@everyone"],
        ["db82\nhello"],
        ["a1"] * 65,
        ["a1b2"] * 33,
    ])
    def test_rejects_anything_else(self, hops):
        assert validate_hops(hops) is None

    def test_the_longest_paths_that_fit_are_accepted(self):
        assert validate_hops(["a1"] * 64) is not None
        assert validate_hops(["a1b2"] * 32) is not None


class TestLookupCounting:
    def test_counts_the_fixture(self):
        client, _ = _client()
        result = client.lookup(HASH)
        assert result.status == "found"
        packet = result.packet
        assert packet.observations == 6
        assert packet.observers == 4
        assert packet.unique_paths == 5
        assert packet.max_hops == 12
        assert packet.direct_observations == 0
        assert packet.rejected_paths == 0

    def test_one_route_heard_by_two_observers_counts_once(self):
        client, _ = _client(body=_body(["a1", "b2"], ["A1", "B2"]))
        packet = client.lookup(HASH).packet
        assert packet.unique_paths == 1
        assert packet.observers == 2

    def test_a_route_that_prefixes_another_counts_separately(self):
        client, _ = _client(body=_body(["a1"], ["a1", "b2"]))
        assert client.lookup(HASH).packet.paths == ("a1", "a1,b2")

    def test_direct_receptions_are_counted_but_are_not_routes(self):
        client, _ = _client(body=_body([], [], ["a1"]))
        packet = client.lookup(HASH).packet
        assert packet.unique_paths == 1
        assert packet.direct_observations == 2

    def test_implausible_paths_are_left_out_and_counted(self):
        client, _ = _client(body=_body(["a1", "zz-top"], "not json", None, ["a1", "b2"]))
        packet = client.lookup(HASH).packet
        assert packet.paths == ("a1,b2",)
        assert packet.rejected_paths == 3
        assert packet.observations == 4

    def test_observation_count_from_the_server_is_not_trusted(self):
        body = json.loads(_body(["a1"]))
        body["packet"]["observation_count"] = 999
        client, _ = _client(body=json.dumps(body))
        assert client.lookup(HASH).packet.observations == 1

    def test_a_flat_payload_without_the_packet_wrapper(self):
        flat = json.dumps(json.loads(_body(["a1"]))["packet"])
        client, _ = _client(body=flat)
        assert client.lookup(HASH).packet.unique_paths == 1


class TestLookupOutcomes:
    def test_404_is_not_found(self):
        client, _ = _client(status=404, body="")
        assert client.lookup(HASH).status == "not_found"

    def test_server_error_is_unavailable_with_the_status(self):
        client, _ = _client(status=502, body="")
        result = client.lookup(HASH)
        assert (result.status, result.detail) == ("unavailable", "HTTP 502")

    def test_timeout_is_unavailable(self):
        client, _ = _client(raises=requests.exceptions.Timeout())
        result = client.lookup(HASH)
        assert (result.status, result.detail) == ("unavailable", "timed out")

    def test_connection_error_is_unavailable(self):
        client, _ = _client(raises=requests.exceptions.ConnectionError())
        assert client.lookup(HASH).detail == "connection failed"

    @pytest.mark.parametrize("body", ["<html>", "[]", json.dumps({"packet": {"observations": []}}), "{}"])
    def test_an_unusable_body_is_a_bad_response(self, body):
        client, _ = _client(body=body)
        assert client.lookup(HASH).status == "bad_response"

    @pytest.mark.parametrize("bad", ["", "7ba8", "zz" * 8, "../api"])
    def test_a_bad_hash_never_makes_a_request(self, bad):
        client, session = _client()
        assert client.lookup(bad).status == "unavailable"
        session.get.assert_not_called()

    def test_unconfigured_never_makes_a_request(self):
        client, session = _client(base="")
        assert client.lookup(HASH).status == "unavailable"
        session.get.assert_not_called()


class TestResponseSizeCeiling:
    def test_a_declared_oversize_length_is_refused(self):
        client, _ = _client(headers={"content-length": str(MAX_RESPONSE_BYTES + 1)})
        assert client.lookup(HASH).status == "bad_response"

    def test_an_undeclared_oversize_body_is_abandoned(self):
        client, _ = _client(body="x" * (MAX_RESPONSE_BYTES + 1))
        assert client.lookup(HASH).status == "bad_response"


class TestRequestShape:
    def test_calls_the_packets_endpoint_with_the_internal_timeout(self):
        client, session = _client()
        client.lookup(HASH.upper())
        url = session.get.call_args.args[0]
        assert url == f"{BASE}/api/packets/{HASH}"
        assert session.get.call_args.kwargs["timeout"] == TIMEOUT_SECONDS

    def test_the_response_is_closed(self):
        client, session = _client()
        client.lookup(HASH)
        session.get.return_value.close.assert_called_once()
