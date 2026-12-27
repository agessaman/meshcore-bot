"""Keep a reply inside one radio message, and remember the ones that would not fit.

A channel message carries the bot's own name, so a long name shrinks every reply.
A reply that misses the budget by a few bytes used to send a second message holding
one leftover line. The helpers here drop decoration, or pick a shorter wording,
before that happens. ``ReplySplitLog`` records the replies that still split so the
web viewer can say when a shorter bot name would have avoided it.

All sizes are UTF-8 bytes.
"""

from __future__ import annotations

import json
import re
import time
import unicodedata
from collections.abc import Iterable, Sequence
from typing import Any

from .models import CHANNEL_REGIONAL_FLOOD_SCOPE_BODY_OVERHEAD, channel_body_limit
from .utils import truncate_to_bytes

_SPACE_RUNS = re.compile(r"[ \t]{2,}")
_LINE_EDGE_SPACE = re.compile(r"[ \t]*\n\s*")

# Joiners and variation selectors that belong to the emoji they follow.
_EMOJI_GLUE = {"\u200d", "\ufe0e", "\ufe0f"}

SPLIT_LOG_KEY = "bot.reply_splits"
SPLIT_LOG_SIZE = 50
SPLIT_WINDOW_SECONDS = 7 * 86400
# One split can be a fluke of the data. Several in a week is a pattern.
SPLIT_NOTICE_MIN = 3
# Do not advise a name shorter than this; the reply is the problem at that point.
MIN_SUGGESTED_NAME_BYTES = 8


def byte_len(text: str) -> int:
    return len(text.encode("utf-8"))


def _drop_leading_emoji(text: str) -> str:
    """Remove a leading emoji and the whitespace after it, if text follows."""
    end = 0
    while end < len(text) and (
        text[end] in _EMOJI_GLUE or unicodedata.category(text[end]) in ("So", "Sk")
    ):
        end += 1
    rest = text[end:].lstrip()
    if end and rest and text[end].isspace():
        return rest
    return text


def tighten(text: str, max_bytes: int) -> str:
    """Trim decoration from *text* if that alone makes it fit, else return it unchanged.

    Repeated spaces and blank lines go first, then a leading emoji. Words, numbers
    and links are never touched.
    """
    if byte_len(text) <= max_bytes:
        return text
    compact = _SPACE_RUNS.sub(" ", _LINE_EDGE_SPACE.sub("\n", text.strip()))
    if byte_len(compact) <= max_bytes:
        return compact
    compact = _drop_leading_emoji(compact)
    return compact if byte_len(compact) <= max_bytes else text


def fit_reply(variants: Sequence[str], max_bytes: int) -> str:
    """The first of *variants* (fullest first) that fits, tightened if needed.

    When none fits, the fullest is returned: the send splits it either way, so
    nothing should be left out.
    """
    for variant in variants:
        candidate = tighten(variant, max_bytes)
        if byte_len(candidate) <= max_bytes:
            return candidate
    return variants[0]


def take_lines(lines: Iterable[str], max_bytes: int) -> str:
    """Join the leading *lines* that fit whole; cut the first one if even it is too long."""
    taken: list[str] = []
    used = 0
    for line in lines:
        size = byte_len(line) + (1 if taken else 0)
        if used + size > max_bytes:
            if not taken:
                return truncate_to_bytes(line, max_bytes - 3).rstrip() + "..."
            break
        taken.append(line)
        used += size
    return "\n".join(taken)


class ReplySplitLog:
    """Recent channel replies that needed more than one message, kept in bot metadata.

    Only the bot process writes. Sizes are stored rather than a verdict, so the
    viewer can re-check each one against the current name.
    """

    def __init__(self, db_manager: Any, logger: Any) -> None:
        self._db = db_manager
        self._logger = logger
        self._entries: list[dict[str, Any]] | None = None

    def record(self, *, body_bytes: int, budget: int, name: str, regional: bool) -> None:
        """Store one split. Never raises: this must not affect a reply already sent."""
        # A reply far past the budget is long by nature, whatever the name is.
        if body_bytes - budget > byte_len(name) - MIN_SUGGESTED_NAME_BYTES:
            return
        try:
            if self._entries is None:
                self._entries = load_splits(self._db.get_metadata(SPLIT_LOG_KEY))
            self._entries.append(
                {"ts": int(time.time()), "bytes": body_bytes, "name": name, "regional": regional}
            )
            del self._entries[:-SPLIT_LOG_SIZE]
            self._db.set_metadata(SPLIT_LOG_KEY, json.dumps(self._entries, ensure_ascii=False))
        except Exception as e:  # noqa: BLE001 - bookkeeping only
            self._logger.debug("Could not record split reply: %s", e)


def load_splits(raw: Any) -> list[dict[str, Any]]:
    """Parse the stored log, dropping anything malformed."""
    if not isinstance(raw, str) or not raw:
        return []
    try:
        entries = json.loads(raw)
    except ValueError:
        return []
    if not isinstance(entries, list):
        return []
    return [
        entry for entry in entries
        if isinstance(entry, dict)
        and isinstance(entry.get("ts"), int)
        and isinstance(entry.get("bytes"), int)
        and isinstance(entry.get("name"), str)
    ]


def split_notice(
    entries: list[dict[str, Any]], *, current_name: str | None = None, now: float | None = None
) -> dict[str, Any] | None:
    """What to tell the operator about recent near-miss splits, or None.

    Pass *current_name* when the configured name is what the radio will use;
    otherwise the name on the latest split is taken. Splits that the current name
    would no longer cause are ignored, so renaming the bot clears the notice.
    """
    cutoff = (time.time() if now is None else now) - SPLIT_WINDOW_SECONDS
    recent = [entry for entry in entries if entry["ts"] >= cutoff]
    if not recent:
        return None
    name = current_name or recent[-1]["name"]
    name_bytes = byte_len(name)

    overflows = []
    for entry in recent:
        budget = channel_body_limit(name)
        if entry.get("regional"):
            budget -= CHANNEL_REGIONAL_FLOOD_SCOPE_BODY_OVERHEAD
        overflow = entry["bytes"] - budget
        if 0 < overflow <= name_bytes - MIN_SUGGESTED_NAME_BYTES:
            overflows.append(overflow)
    if len(overflows) < SPLIT_NOTICE_MIN:
        return None
    return {
        "count": len(overflows),
        "name": name,
        "name_bytes": name_bytes,
        "max_overflow": max(overflows),
        "suggested_bytes": name_bytes - max(overflows),
    }
