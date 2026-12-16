"""In-memory progress for retrying multipart channel sends."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, TypeVar

if TYPE_CHECKING:
    from .command_manager import ChannelSendOutcome, CommandManager

_Key = TypeVar("_Key", int, str)


@dataclass(frozen=True)
class PartialSend:
    """Chunks already accepted for one text, valid only for the same split."""

    channel: str
    text: str
    scope: str | None
    budget: int
    accepted_chunks: int


async def send_with_progress(
    manager: CommandManager,
    progress: dict[_Key, PartialSend],
    key: _Key,
    channel: str,
    text: str,
    scope: str | None = None,
) -> ChannelSendOutcome:
    """Resume only the same split. An exception leaves the prior count intact."""
    budget = manager.channel_body_budget(channel=channel, scope=scope)
    prior = progress.get(key)
    start = 0
    if prior and (prior.channel, prior.text, prior.scope, prior.budget) == (channel, text, scope, budget):
        start = prior.accepted_chunks

    outcome = await manager.send_channel_message_outcome(channel, text, scope=scope, start_chunk=start)
    if outcome.partial:
        progress[key] = PartialSend(channel, text, scope, budget, outcome.accepted_chunks)
    else:
        progress.pop(key, None)
    return outcome
