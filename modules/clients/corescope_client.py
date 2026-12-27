#!/usr/bin/env python3
"""CoreScope client: what an observer network heard of one packet.

CoreScope (e.g. https://analyzer.comchan.net) collects MeshCore packets from many
observers. One packet reaches each observer by its own route, so CoreScope sees a
far wider spread than any single radio: on the packet this client was developed
against, 46 observations from 25 observers carried 40 distinct routes, where the
bot's own radio heard a handful.

The API is a single call, ``GET /api/packets/<hash>``, keyed on the MeshCore packet
hash. It needs no authentication and is case-insensitive on the hash.

CoreScope does **not** return a route count. ``observation_count`` counts
receptions, so the count here is this client's own: distinct hop sequences,
lowercased, with paths that fail validation left out. See
:meth:`CoreScopeClient.lookup`.

Blocking: :meth:`CoreScopeClient.lookup` does network I/O with ``requests``, so a
caller on the event loop must run it in an executor.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Literal, Optional
from urllib.parse import urlparse

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

# MeshCore packet hash: 8 bytes, 16 hex chars. The bot keeps it uppercase and
# CoreScope serves it lowercase; the API accepts either.
_HASH_RE = re.compile(r"^[0-9a-fA-F]{16}$")

# One hop is a 1-, 2- or 3-byte prefix of a repeater's key.
_HOP_RE = re.compile(r"^(?:[0-9a-f]{2}|[0-9a-f]{4}|[0-9a-f]{6})$")

# A MeshCore path field holds at most 64 bytes, so a longer route is not one a
# packet could have carried.
MAX_PATH_BYTES = 64

# A widely relayed packet carries a long observation list: 46 observations were
# 80KB, and a flood has no fixed ceiling. Abandon rather than read an unbounded
# body into the bot's memory.
MAX_RESPONSE_BYTES = 2 * 1024 * 1024

# How long to wait for CoreScope to answer. Internal: the command already waits
# for observers to report first, and the user is waiting on the reply.
TIMEOUT_SECONDS = 4.0

LookupStatus = Literal["found", "not_found", "unavailable", "bad_response"]


@dataclass(frozen=True)
class ScopePacket:
    """What CoreScope holds for one packet.

    ``paths`` are comma-joined lowercase hop prefixes that passed
    :func:`validate_hops`. ``direct_observations`` heard the packet with an
    empty path (no repeater in between); ``rejected_paths`` counts the
    observations whose path failed validation and was left out.
    """

    observations: int
    observers: int
    paths: tuple[str, ...] = ()
    direct_observations: int = 0
    rejected_paths: int = 0

    @property
    def unique_paths(self) -> int:
        return len(self.paths)

    @property
    def max_hops(self) -> int:
        return max((p.count(",") + 1 for p in self.paths), default=0)


@dataclass(frozen=True)
class ScopeLookup:
    """The outcome of one lookup, so a caller can tell the failures apart.

    - ``found``: CoreScope answered with observations; ``packet`` is set.
    - ``not_found``: CoreScope answered 404, so no observer has reported it.
    - ``unavailable``: no usable answer (timeout, connection error, a status
      other than 200 or 404); ``detail`` says which.
    - ``bad_response``: CoreScope answered 200 with a body this client cannot
      use (not JSON, too large, no observations).
    """

    status: LookupStatus
    packet: Optional[ScopePacket] = None
    detail: str = ""


def normalize_base_url(base: Optional[str]) -> str:
    """Trim a configured base URL, adding ``https://`` when no scheme is given.

    Returns ``""`` for anything unusable, which callers treat as "not
    configured": there is no default instance to fall back to.
    """
    raw = (base or "").strip()
    if not raw:
        return ""
    # Check the scheme before trimming: stripping "/" from a bare "https://"
    # first leaves "https:", which would then read as a scheme-less host.
    if "://" not in raw:
        raw = f"https://{raw}"
    parsed = urlparse(raw)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return ""
    return raw.rstrip("/")


def is_packet_hash(value: Optional[str]) -> bool:
    """True for a 16-hex-character MeshCore packet hash."""
    return bool(_HASH_RE.match(value or ""))


def validate_hops(hops: Any) -> Optional[list[str]]:
    """Hops as lowercase hex prefixes, or ``None`` if the path is not plausible.

    A path is accepted only when it is a list of 1-, 2- or 3-byte hex prefixes,
    all the same width (a MeshCore path has one hash size), and no longer than a
    path field can hold. An empty list is a valid direct reception.
    """
    if not isinstance(hops, list):
        return None
    out: list[str] = []
    for hop in hops:
        if not isinstance(hop, str):
            return None
        h = hop.strip().lower()
        if not _HOP_RE.match(h):
            return None
        out.append(h)
    if out:
        if len({len(h) for h in out}) != 1:
            return None
        if len(out) * (len(out[0]) // 2) > MAX_PATH_BYTES:
            return None
    return out


def _make_session() -> requests.Session:
    """A session that retries once, so the worst case stays near two timeouts."""
    session = requests.Session()
    retry = Retry(
        total=1,
        backoff_factor=0.3,
        status_forcelist=[500, 502, 503, 504],
        allowed_methods=["GET"],
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry, pool_connections=2, pool_maxsize=4)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


class CoreScopeClient:
    """Looks up one packet hash on a CoreScope instance."""

    def __init__(
        self,
        base_url: str,
        *,
        logger: Any = None,
        session: Optional[requests.Session] = None,
        timeout: float = TIMEOUT_SECONDS,
    ) -> None:
        self.base_url = normalize_base_url(base_url)
        self.logger = logger
        self.timeout = timeout
        self._session = session

    @property
    def configured(self) -> bool:
        return bool(self.base_url)

    def map_url(self, packet_hash: str) -> str:
        """Deep link to the packet's map page with every path drawn.

        ``""`` when unconfigured or given a malformed hash, so a caller never
        builds a link around something that is not a packet hash.
        """
        if not self.configured or not is_packet_hash(packet_hash):
            return ""
        return f"{self.base_url}/#/map?packet={packet_hash.lower()}&paths=all"

    def _debug(self, msg: str) -> None:
        if self.logger is not None:
            self.logger.debug(msg)

    def _get_session(self) -> requests.Session:
        if self._session is None:
            self._session = _make_session()
        return self._session

    def lookup(self, packet_hash: str) -> ScopeLookup:
        """Ask CoreScope what it holds for *packet_hash*.

        Never raises for a network or data problem: every outcome is a
        :class:`ScopeLookup` the caller can word for the user.
        """
        if not self.configured:
            return ScopeLookup("unavailable", detail="not configured")
        if not is_packet_hash(packet_hash):
            # A malformed hash would only 404, which reads as "nobody heard it".
            return ScopeLookup("unavailable", detail="malformed packet hash")

        key = packet_hash.lower()
        url = f"{self.base_url}/api/packets/{key}"
        response: Optional[requests.Response] = None
        try:
            response = self._get_session().get(url, timeout=self.timeout, stream=True)
            if response.status_code == 404:
                self._debug(f"CoreScope: no data for {key}")
                return ScopeLookup("not_found")
            if response.status_code != 200:
                self._debug(f"CoreScope: HTTP {response.status_code} for {key}")
                return ScopeLookup("unavailable", detail=f"HTTP {response.status_code}")

            body = self._read_body(response, key)
            if body is None:
                return ScopeLookup("bad_response", detail="response too large")
        except requests.exceptions.Timeout:
            self._debug(f"CoreScope: timed out fetching {key}")
            return ScopeLookup("unavailable", detail="timed out")
        except requests.exceptions.ConnectionError:
            self._debug(f"CoreScope: connection failed fetching {key}")
            return ScopeLookup("unavailable", detail="connection failed")
        except requests.exceptions.RequestException as e:
            self._debug(f"CoreScope: request failed for {key}: {e}")
            return ScopeLookup("unavailable", detail="request failed")
        finally:
            if response is not None:
                response.close()

        packet = self._parse(body)
        if packet is None:
            return ScopeLookup("bad_response", detail="unusable response")
        return ScopeLookup("found", packet=packet)

    def _read_body(self, response: requests.Response, key: str) -> Optional[str]:
        """The body as text, or ``None`` past :data:`MAX_RESPONSE_BYTES`."""
        declared = response.headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > MAX_RESPONSE_BYTES:
            self._debug(f"CoreScope: refusing {declared} byte response for {key}")
            return None
        chunks: list[bytes] = []
        total = 0
        for chunk in response.iter_content(chunk_size=65536):
            if not chunk:
                continue
            total += len(chunk)
            if total > MAX_RESPONSE_BYTES:
                self._debug(f"CoreScope: response for {key} exceeded {MAX_RESPONSE_BYTES} bytes")
                return None
            chunks.append(chunk)
        return b"".join(chunks).decode("utf-8", errors="replace")

    def _parse(self, body: str) -> Optional[ScopePacket]:
        """Count observers and distinct routes. ``None`` if the body is unusable."""
        try:
            data = json.loads(body)
        except ValueError:
            self._debug("CoreScope: response was not JSON")
            return None
        if not isinstance(data, dict):
            return None
        # The payload nests under "packet"; tolerate a flat one too.
        packet = data.get("packet")
        if not isinstance(packet, dict):
            packet = data
        observations = packet.get("observations")
        if not isinstance(observations, list) or not observations:
            self._debug("CoreScope: response carried no observations")
            return None

        paths: set[str] = set()
        observers: set[str] = set()
        counted = direct = rejected = 0
        for observation in observations:
            if not isinstance(observation, dict):
                continue
            counted += 1
            observer = observation.get("observer_id") or observation.get("observer_name")
            if observer:
                observers.add(str(observer))
            hops = validate_hops(self._hops_of(observation))
            if hops is None:
                rejected += 1
            elif not hops:
                direct += 1
            else:
                paths.add(",".join(hops))

        if not counted:
            return None
        if rejected:
            self._debug(f"CoreScope: left out {rejected} observation(s) with an implausible path")
        return ScopePacket(
            observations=counted,
            observers=len(observers),
            paths=tuple(sorted(paths)),
            direct_observations=direct,
            rejected_paths=rejected,
        )

    @staticmethod
    def _hops_of(observation: dict[str, Any]) -> Any:
        """``path_json`` (a JSON string, or already a list); ``None`` when absent or unreadable."""
        raw = observation.get("path_json")
        if isinstance(raw, list):
            return raw
        if isinstance(raw, str):
            try:
                return json.loads(raw or "[]")
            except ValueError:
                return None
        return None
