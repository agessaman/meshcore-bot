#!/usr/bin/env python3
"""
Command management functionality for the MeshCore Bot
Handles all bot commands, keyword matching, and response generation
"""

import asyncio
import contextlib
import inspect
import math
import random
import re
import time
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from importlib import resources
from pathlib import Path
from typing import Any

from meshcore import EventType

from .command_prefix import (
    load_command_prefix_settings,
    parse_command_prefixes,
)
from .command_prefix import (
    normalize_command_content as normalize_command_content_text,
)
from .commands.base_command import BaseCommand, help_text_for
from .config_validation import (
    PUBLIC_CHANNEL_KEY_HEX,  # noqa: F401 — re-exported; used by core.py
    PUBLIC_CHANNEL_OVERRIDE_KEY,
    _channel_name_is_public,
    strip_optional_quotes,
)
from .flood_scope import (
    channel_scope_entry,
    is_global_marker,
    normalize_channel_for_scope,
    normalize_scope_name,
    outgoing_override,
    section_flood_scope,
)
from .models import (
    CHANNEL_REGIONAL_FLOOD_SCOPE_BODY_OVERHEAD,
    DM_BODY_LIMIT,
    MeshMessage,
    channel_body_limit,
    self_info_name,
)

# Default for [Bot] dm_min_ack_timeout: the shortest per-attempt wait for a DM's
# ACK, in seconds. See CommandManager._dm_min_ack_timeout.
DM_MIN_ACK_TIMEOUT_DEFAULT = 8.0
DM_MIN_ACK_TIMEOUT_MAX = 60.0

# Links the bot puts on the air, for keeping them intact across a chunk boundary.
# Explicit schemes and "www." only: matching bare "host.tld/path" would take
# ordinary prose ("gusts 40mph.Take shelter") for a link and move split points for
# no reason. Shortener output, NWS alert URLs and shlink links all qualify.
#
# The body stops at whitespace, at delimiters no emitted link contains, and at the
# start of the *next* link. That last guard matters: a plain \S+ run swallows
# "linkA|Details:linkB" whole as one span starting at index 0, and a span starting
# at 0 cannot be retreated to, so the second link would be cut. Over-matching is
# harmless here -- it only ever moves a boundary earlier -- while under-matching is
# what breaks a link.
_LINK_PATTERN = re.compile(
    r"(?:https?://|www\.)(?:(?!https?://|www\.)[^\s<>\"'|])*",
    re.IGNORECASE,
)

from .plugin_loader import PluginLoader
from .security_utils import sanitize_name, validate_safe_path
from .utils import check_internet_connectivity_async, decode_escape_sequences, format_keyword_response_with_placeholders


def _call_with_optional_user_id(method: Any, user_id: str | None) -> Any:
    """Call a cooldown hook with ``user_id`` when it accepts one.

    Bundled commands take ``user_id``; local plugin commands written against the
    older zero-argument API (``get_remaining_cooldown()``,
    ``_record_execution()``) are still supported.
    """
    if inspect.signature(method).parameters:
        return method(user_id)
    return method()


@dataclass(frozen=True)
class ChannelSendOutcome:
    """Cumulative progress through a channel message."""

    accepted_chunks: int
    total_chunks: int

    @property
    def ok(self) -> bool:
        return self.accepted_chunks == self.total_chunks

    @property
    def partial(self) -> bool:
        return 0 < self.accepted_chunks < self.total_chunks


@dataclass
class InternetStatusCache:
    """Thread-safe cache for internet connectivity status.

    Attributes:
        has_internet: Boolean indicating if internet is available.
        timestamp: Timestamp of the last check.
        _lock: Asyncio lock for thread-safe operations (lazily initialized).
    """
    has_internet: bool
    timestamp: float
    _lock: asyncio.Lock | None = None

    def _get_lock(self) -> asyncio.Lock:
        """Lazily initialize the async lock.

        Creates the lock only when first needed in an async context,
        preventing RuntimeError when instantiated before event loop is running.

        Returns:
            asyncio.Lock: The lock instance.
        """
        if self._lock is None:
            self._lock = asyncio.Lock()
        return self._lock

    def is_valid(self, cache_duration: float) -> bool:
        """Check if cache entry is still valid.

        Args:
            cache_duration: Duration in seconds for which the cache is valid.

        Returns:
            bool: True if the cache is still valid, False otherwise.
        """
        return time.time() - self.timestamp < cache_duration


@dataclass
class QueuedCommand:
    """Represents a queued command waiting for cooldown to expire."""
    command: BaseCommand
    message: MeshMessage
    queued_at: float
    expires_at: float  # When cooldown expires


class CommandManager:
    """Manages all bot commands and responses using dynamic plugin loading.

    This class handles loading commands from plugins, matching messages against
    commands and keywords, checking permissions and rate limits, and executing
    command logic. It also manages channel monitoring and banned users.
    """

    def __init__(self, bot):
        self.bot = bot
        self.logger = bot.logger

        # Load configuration
        self.keywords = self.load_keywords()
        self.custom_syntax = self.load_custom_syntax()
        self.banned_users = self.load_banned_users()
        self.monitor_channels = self.load_monitor_channels()
        self.channel_keywords = self.load_channel_keywords()
        self.command_prefixes, self.require_command_prefix = load_command_prefix_settings(
            self.bot.config
        )
        self._command_prefix_default = (
            self.command_prefixes[0] if self.command_prefixes else ''
        )

        # Initialize plugin loader and load all plugins
        local_commands_dir = (
            str(bot._local_root / "commands")
            if getattr(bot, "_local_root", None) is not None
            else str(bot.bot_root / "local" / "commands")
        )
        self.plugin_loader = PluginLoader(bot, local_commands_dir=local_commands_dir)
        self.commands = self.plugin_loader.load_all_plugins()

        # Cache for internet connectivity status to avoid checking on every command
        # Thread-safe cache with asyncio.Lock
        self._internet_cache = InternetStatusCache(has_internet=True, timestamp=0)
        self._internet_cache_duration = 30  # Cache for 30 seconds

        # Command queue for near-expiring global cooldowns
        # Key: (command_name, user_id) tuple, Value: QueuedCommand
        self._command_queue: dict[tuple[str, str], QueuedCommand] = {}
        self._queue_processor_task: asyncio.Task | None = None

        # Multi-scope reply: map of normalized scope name → 16-byte HMAC key.
        # flood_scope_allow_global is True when '*' (or equivalent) appears in
        # flood_scopes, meaning unscoped FLOOD messages are also permitted.
        self.flood_scope_allow_global: bool = False
        self.flood_scope_keys: dict[str, bytes] = self._load_flood_scope_keys()

        self.logger.info(f"CommandManager initialized with {len(self.commands)} plugins")

    def _flood_scopes_config_raw(self) -> str:
        """Raw flood_scopes value; [Channels] is canonical, [Bot] accepted with a warning."""
        for section in ("Channels", "Bot"):
            if self.bot.config.has_section(section) and self.bot.config.has_option(
                section, "flood_scopes"
            ):
                raw = (self.bot.config.get(section, "flood_scopes") or "").strip()
                if not raw:
                    continue
                if section != "Channels":
                    self.logger.warning(
                        "flood_scopes is set in [Bot]; move it to [Channels] "
                        "(still loaded for this run)"
                    )
                return raw
        return ""

    def _load_flood_scope_keys(self) -> dict[str, bytes]:
        """Load flood_scopes config into a name→16-byte-key dict for HMAC matching.

        Global/wildcard entries ('*', '', '0', 'None') are not added to the key
        dict (they have no HMAC) but set flood_scope_allow_global so unscoped
        FLOOD messages are still permitted through the allowlist check.
        """
        scope_keys: dict[str, bytes] = {}
        raw = self._flood_scopes_config_raw()
        if not raw:
            return scope_keys
        for entry in (s.strip() for s in raw.split(",") if s.strip()):
            normalized = self._normalize_scope_name(entry)
            if is_global_marker(normalized):
                self.flood_scope_allow_global = True
            elif normalized:
                scope_keys[normalized] = sha256(normalized.encode()).digest()[:16]
        if scope_keys or self.flood_scope_allow_global:
            self.logger.info(
                f"Flood scope allowlist active: {list(scope_keys.keys())} "
                f"(global/unscoped permitted: {self.flood_scope_allow_global})"
            )
        return scope_keys

    # Canonical implementation lives in modules.flood_scope so the web viewer,
    # a separate process, can validate what the operator types without
    # importing the bot's command machinery.
    _normalize_scope_name = staticmethod(normalize_scope_name)

    @staticmethod
    def _normalize_channel_name_for_scope_config(channel: str) -> str:
        """Normalize channel names for [Channels] flood_scope.<channel> lookups."""
        return normalize_channel_for_scope(channel)

    def _outgoing_flood_scope_override(self) -> str:
        """[Channels] outgoing_flood_scope_override when set, else empty string."""
        return outgoing_override(self.bot.config)

    def _channel_flood_scope(self, channel: str | None) -> str | None:
        """Return [Channels] flood_scope.<channel> when configured, including global markers."""
        entry = channel_scope_entry(self.bot.config, channel)
        return None if entry is None else self._normalize_scope_name(entry)

    def resolve_channel_send_scope(
        self,
        *,
        scope: str | None = None,
        message: MeshMessage | None = None,
        config_section: str | None = None,
        channel: str | None = None,
    ) -> str | None:
        """Resolve explicit regional scope before send_channel_message applies override.

        Precedence: explicit ``scope`` arg → ``message.reply_scope`` (mirror incoming) →
        ``flood_scope`` in ``config_section`` → per-channel ``flood_scope.<channel>``.
        Returns ``None`` when unset so ``send_channel_message`` falls back to
        ``outgoing_flood_scope_override``.
        """
        if scope is not None:
            return scope
        if message is not None and message.reply_scope is not None:
            return message.reply_scope
        section_scope = section_flood_scope(self.bot.config, config_section)
        if section_scope is not None:
            return section_scope
        channel_scope = self._channel_flood_scope(channel or (message.channel if message else None))
        if channel_scope is not None:
            return channel_scope
        return None

    def _should_queue_command(self, command: BaseCommand, message: MeshMessage) -> tuple[bool, float]:
        """Check if command should be queued instead of rejected.

        Only queues for global cooldowns when near expiring, and only if the user
        didn't just execute the command themselves.

        Args:
            command: The command to check.
            message: The message triggering the command.

        Returns:
            Tuple[bool, float]: (should_queue, remaining_seconds)
                should_queue: True if command should be queued
                remaining_seconds: Seconds until cooldown expires (0 if not queuing)
        """
        # Only queue for global cooldowns (not per-user)
        if not message.sender_id:
            return False, 0.0

        if command.cooldown_seconds <= 0:
            return False, 0.0

        # Check global cooldown
        can_execute, remaining = command.check_cooldown(None)  # None = global
        if can_execute:
            return False, 0.0

        # Don't queue if this user just executed the command
        # Check if user has a recent per-user cooldown entry
        if message.sender_id in command._user_cooldowns:
            user_last_exec = command._user_cooldowns[message.sender_id]
            time_since_user_exec = time.time() - user_last_exec

            # If user executed within last 3 seconds, they likely just triggered the global cooldown
            # Don't queue in this case
            if time_since_user_exec < 3.0:
                return False, 0.0

        # Check if within queue threshold
        threshold = command.get_queue_threshold_seconds()
        if remaining <= threshold:
            return True, remaining

        return False, 0.0

    def _queue_command(self, command: BaseCommand, message: MeshMessage, remaining_seconds: float) -> bool:
        """Queue a command for execution after cooldown expires.

        Args:
            command: The command to queue.
            message: The message to queue.
            remaining_seconds: Seconds until cooldown expires.

        Returns:
            bool: True if queued, False if user already has queued command
        """
        user_id = message.sender_id or 'global'
        queue_key = (command.name, user_id)

        # Max 1 command per user
        if queue_key in self._command_queue:
            return False

        current_time = time.time()
        self._command_queue[queue_key] = QueuedCommand(
            command=command,
            message=message,
            queued_at=current_time,
            expires_at=current_time + remaining_seconds
        )

        self.logger.debug(f"Queued command '{command.name}' for user {user_id}, "
                         f"expires in {remaining_seconds:.1f}s")

        # Start processor if not running
        if self._queue_processor_task is None or self._queue_processor_task.done():
            self._start_queue_processor()

        return True

    def _start_queue_processor(self):
        """Start background task to process command queue."""
        if hasattr(self.bot, 'main_event_loop') and self.bot.main_event_loop:
            self._queue_processor_task = asyncio.create_task(self._process_command_queue())
        else:
            # Bot not fully started yet, will start in bot.start()
            pass

    async def _process_command_queue(self):
        """Background task to process queued commands when cooldown expires."""
        while True:
            try:
                current_time = time.time()
                ready_commands = []

                # Find commands ready to execute
                for queue_key, queued_cmd in list(self._command_queue.items()):
                    if current_time >= queued_cmd.expires_at:
                        ready_commands.append((queue_key, queued_cmd))

                # Execute ready commands
                for queue_key, queued_cmd in ready_commands:
                    command = queued_cmd.command
                    message = queued_cmd.message
                    del self._command_queue[queue_key]

                    self.logger.debug(f"Executing queued command '{command.name}' for user {message.sender_id}")

                    # Record execution to prevent immediate re-queuing
                    command.record_execution(message.sender_id if message.sender_id else None)

                    # Execute the command (bypass normal flow)
                    try:
                        await self._execute_queued_command(command, message)
                    except Exception as e:
                        self.logger.error(f"Error executing queued command '{command.name}': {e}",
                                        exc_info=True)

                # Wait before next check
                if ready_commands:
                    await asyncio.sleep(0.1)  # Small delay between executions
                else:
                    await asyncio.sleep(0.5)  # Check every 500ms when idle

            except asyncio.CancelledError:
                break
            except Exception as e:
                self.logger.error(f"Error in command queue processor: {e}", exc_info=True)
                await asyncio.sleep(1.0)

    async def _execute_queued_command(self, command: BaseCommand, message: MeshMessage):
        """Execute a queued command (bypasses normal cooldown checks).

        Args:
            command: The command to execute.
            message: The queued message.
        """
        # Execute directly
        success = await command.execute(message)

        # Record in stats
        self.record_command_stat(message, command.name, success)

    def _viewer_bridge(self) -> Any:
        """The web viewer's bot-side bridge, or None when the viewer integration is off."""
        integration = getattr(self.bot, "web_viewer_integration", None)
        return integration.bot_integration if integration else None

    def record_command_stat(self, message: MeshMessage, command_name: str, response_sent: bool) -> None:
        """Record one command execution in the stats table, if the stats command is loaded."""
        stats_command = self.commands.get('stats')
        if stats_command:
            stats_command.record_command(message, command_name, response_sent)

    def _chunk_spacing_seconds(self) -> float:
        """Pause between the parts of a multi-part send: the TX rate limit plus slack, at least 1 s."""
        rate_limit_seconds = self.bot.config.getfloat('Bot', 'bot_tx_rate_limit_seconds', fallback=1.0)
        return max(rate_limit_seconds + 0.5, 1.0)

    async def _apply_tx_delay(self):
        """Apply transmission delay to prevent message collisions"""
        if self.bot.tx_delay_ms > 0:
            self.logger.debug(f"Applying {self.bot.tx_delay_ms}ms transmission delay")
            await asyncio.sleep(self.bot.tx_delay_ms / 1000.0)

    def get_rate_limit_key(self, message: MeshMessage) -> str | None:
        """Return the key used for per-user rate limiting (pubkey when available, else sender name)."""
        return message.sender_pubkey or message.sender_id or None

    def get_rate_limit_wait_seconds(self, rate_limit_key: str | None = None) -> float:
        """Return seconds to wait until we could pass rate limits (for reply retry)."""
        wait = 0.0
        if not self.bot.rate_limiter.can_send():
            wait = max(wait, self.bot.rate_limiter.time_until_next())
        if getattr(self.bot, "per_user_rate_limit_enabled", False) and rate_limit_key:
            per_user = getattr(self.bot, "per_user_rate_limiter", None)
            if per_user and not per_user.can_send(rate_limit_key):
                wait = max(wait, per_user.time_until_next(rate_limit_key))
        return wait

    async def _check_rate_limits(
        self,
        skip_user_rate_limit: bool = False,
        rate_limit_key: str | None = None,
        channel: str | None = None,
        skip_channel_rate_limit: bool = False,
    ) -> tuple[bool, str]:
        """Check all rate limits before sending.

        Checks both the user-specific rate limits and the global bot transmission
        limits. Also applies transmission delays if configured.

        Args:
            skip_user_rate_limit: If True, skip the user rate limiter check (for automated responses).
            rate_limit_key: Optional key for per-user rate limit (e.g. from get_rate_limit_key(message)).
            channel: Optional channel name for per-channel rate limit check.
            skip_channel_rate_limit: If True, skip the per-channel rate limiter check
                (for continuation chunks of an already-admitted multi-part send).

        Returns:
            Tuple[bool, str]: A tuple containing:
                - can_send: True if the message can be sent, False otherwise.
                - reason: Reason string if rate limited, empty string otherwise.
        """
        # Check global user rate limiter (unless skipped for automated responses)
        if not skip_user_rate_limit:
            if not self.bot.rate_limiter.can_send():
                wait_time = self.bot.rate_limiter.time_until_next()
                if wait_time > 0.1:
                    return False, f"Rate limited. Wait {wait_time:.1f} seconds"
                return False, ""
            # Per-user rate limit when enabled and key present.
            # Admin ACL controls command authorization only; it does not bypass send rate limits.
            if getattr(self.bot, 'per_user_rate_limit_enabled', False) and rate_limit_key:
                per_user = getattr(self.bot, 'per_user_rate_limiter', None)
                if per_user and not per_user.can_send(rate_limit_key):
                    wait_time = per_user.time_until_next(rate_limit_key)
                    if wait_time > 0.1:
                        return False, f"Rate limited. Wait {wait_time:.1f} seconds"
                    return False, ""

        # Per-channel rate limit (skipped for continuation chunks of a multi-part send)
        if channel and not skip_channel_rate_limit:
            ch_limiter = getattr(self.bot, 'channel_rate_limiter', None)
            if ch_limiter and not ch_limiter.can_send(channel):
                wait_time = ch_limiter.time_until_next(channel)
                if wait_time > 0.1:
                    return False, f"Channel {channel!r} rate limited. Wait {wait_time:.1f} seconds"
                return False, ""

        # Wait for bot TX rate limiter
        await self.bot.bot_tx_rate_limiter.wait_for_tx()

        # Apply transmission delay
        await self._apply_tx_delay()

        return True, ""

    def _is_no_event_received(self, result) -> bool:
        """Return True when result is an ERROR event with reason 'no_event_received'."""
        if not result or not hasattr(result, 'type'):
            return False
        if result.type != EventType.ERROR:
            return False
        payload = result.payload if hasattr(result, 'payload') else {}
        return isinstance(payload, dict) and payload.get('reason') == 'no_event_received'

    def _record_transmission(
        self, content: str, target: str, message_type: str, command_id: str | None, **extra: Any
    ) -> str | None:
        """Register an outgoing send for repeat tracking; never lets tracking break the send.

        Returns the command id used, generating ``<type>_<target>_<epoch>`` when none
        was given and a tracker is present.
        """
        try:
            if hasattr(self.bot, 'transmission_tracker') and self.bot.transmission_tracker:
                if not command_id:
                    command_id = f"{message_type}_{target}_{int(time.time())}"
                self.bot.transmission_tracker.record_transmission(
                    content=content,
                    target=target,
                    message_type=message_type,
                    command_id=command_id,
                    **extra,
                )
        except Exception as e:
            self.logger.debug(f"Error recording transmission for repeat tracking: {e}")
        return command_id

    def _record_successful_send(self, rate_limit_key: str | None) -> None:
        """Charge a successful send to the global, TX and (when enabled) per-user limiters."""
        self.bot.rate_limiter.record_send()
        self.bot.bot_tx_rate_limiter.record_tx()
        if getattr(self.bot, 'per_user_rate_limit_enabled', False) and rate_limit_key:
            per_user = getattr(self.bot, 'per_user_rate_limiter', None)
            if per_user:
                per_user.record_send(rate_limit_key)

    def _handle_send_result(
        self,
        result,
        operation_name: str,
        target: str,
        used_retry_method: bool = False,
        rate_limit_key: str | None = None,
    ) -> bool:
        """Handle result from message send operations.

        Args:
            result: Result object from meshcore send operation.
            operation_name: Name of the operation ("DM" or "Channel message").
            target: Recipient name or channel name for logging.
            used_retry_method: True if send_msg_with_retry was used (affects logging).
            rate_limit_key: Optional key for per-user rate limit recording.

        Returns:
            bool: True if send succeeded (ACK received or sent successfully), False otherwise.
        """
        if not result:
            if used_retry_method:
                self.logger.error(f"❌ {operation_name} to {target} failed - no ACK received after retries")
            else:
                self.logger.error(f"❌ {operation_name} to {target} failed - no result returned")
            return False

        if hasattr(result, 'type'):
            if result.type == EventType.ERROR:
                error_payload = result.payload if hasattr(result, 'payload') else {}
                self.logger.error(f"❌ {operation_name} failed to {target}: {error_payload if error_payload else 'Unknown error'}")
                return False

            if result.type in (EventType.MSG_SENT, EventType.OK):
                if used_retry_method and operation_name == "DM":
                    self.logger.info(f"✅ {operation_name} sent and ACK received from {target}")
                else:
                    self.logger.info(f"✅ {operation_name} sent to {target}")
                self._record_successful_send(rate_limit_key)
                return True

            # Handle unexpected event types
            event_name = getattr(result.type, 'name', str(result.type))

            # Special handling for channel messages with timeout/no_event_received
            if operation_name == "Channel message":
                error_payload = result.payload if hasattr(result, 'payload') else {}
                if isinstance(error_payload, dict) and error_payload.get('reason') == 'no_event_received':
                    # Message likely sent but confirmation timed out - treat as success with warning
                    self.logger.warning(f"Channel message sent to {target} but confirmation event not received (message may have been sent)")
                    self._record_successful_send(rate_limit_key)
                    return True

            # Unknown event type - log warning
            self.logger.warning(f"{operation_name} to {target}: unexpected event type {event_name}")
            return False

        # Assume success if result exists but has no type attribute
        self.logger.info(f"✅ {operation_name} sent to {target} (result: {result})")
        self._record_successful_send(rate_limit_key)
        return True

    def load_keywords(self) -> dict[str, str]:
        """Load keywords from config.

        Returns:
            Dict[str, str]: Dictionary mapping keywords to response strings.
        """
        keywords = {}
        if self.bot.config.has_section('Keywords'):
            for keyword, response in self.bot.config.items('Keywords'):
                # Strip quotes from the response if present
                if response.startswith('"') and response.endswith('"'):
                    response = response[1:-1]
                # Decode escape sequences (e.g., \n for newlines)
                response = decode_escape_sequences(response)
                keywords[keyword.lower()] = response
        return keywords

    def load_custom_syntax(self) -> dict[str, str]:
        """Load custom syntax patterns from config"""
        syntax_patterns = {}
        if self.bot.config.has_section('Custom_Syntax'):
            for pattern, response_format in self.bot.config.items('Custom_Syntax'):
                # Strip quotes from the response format if present
                if response_format.startswith('"') and response_format.endswith('"'):
                    response_format = response_format[1:-1]
                # Decode escape sequences (e.g., \n for newlines)
                response_format = decode_escape_sequences(response_format)
                syntax_patterns[pattern] = response_format
        return syntax_patterns

    def load_banned_users(self) -> list[str]:
        """Load banned users from config"""
        if not self.bot.config.has_section('Banned_Users'):
            return []
        banned = self.bot.config.get('Banned_Users', 'banned_users', fallback='')
        return [user.strip() for user in banned.split(',') if user.strip()]

    def is_user_banned(self, sender_id: str | None) -> bool:
        """Check if sender is banned using prefix (starts-with) matching.

        A banned entry "Awful Username" matches "Awful Username" and "Awful Username 🍆".
        """
        if not sender_id:
            return False
        return any(sender_id.startswith(entry) for entry in self.banned_users)

    def load_monitor_channels(self) -> list[str]:
        """Load monitored channels from config.
        Values may be quoted, e.g. \"#bot,#bot-everett,#bots\" or unquoted.
        """
        raw = self.bot.config.get('Channels', 'monitor_channels', fallback='')
        channels = strip_optional_quotes(raw)
        channel_list = [channel.strip() for channel in channels.split(',') if channel.strip()]

        if any(_channel_name_is_public(ch) for ch in channel_list):
            override = self.bot.config.get("Bot", PUBLIC_CHANNEL_OVERRIDE_KEY, fallback="").strip().lower()
            if override != "true":
                self.logger.error(
                    "FATAL: monitor_channels includes the Public channel. Running a bot on "
                    "Public is disruptive to other mesh users. To override, add to [Bot]:\n"
                    f"  {PUBLIC_CHANNEL_OVERRIDE_KEY} = true"
                )
                raise SystemExit(1)

        return channel_list

    def load_channel_keywords(self) -> list[str] | None:
        """Load channel keyword whitelist from config.

        When set, only these triggers (command/keyword names) are answered in channels;
        DMs always get all triggers. Use to reduce channel floods by making heavy
        triggers DM-only. Names are case-insensitive.
        """
        raw = self.bot.config.get('Channels', 'channel_keywords', fallback='').strip()
        if not raw:
            return None
        return [k.strip().lower() for k in raw.split(',') if k.strip()]

    def _is_channel_trigger_allowed(self, trigger: str, message: MeshMessage) -> bool:
        """Return True if this trigger is allowed for the message context.
        When channel_keywords is set, channel messages only allow listed triggers."""
        if message.is_dm:
            return True
        if self.channel_keywords is None:
            return True
        return trigger.lower() in self.channel_keywords

    @property
    def command_prefix(self) -> str:
        """Default command prefix (first configured prefix) for backward compatibility."""
        return self._command_prefix_default

    @command_prefix.setter
    def command_prefix(self, value: str) -> None:
        """Update prefix list when tests or callers assign ``command_prefix`` directly."""
        self.command_prefixes = parse_command_prefixes(value.strip() if value else '')
        self._command_prefix_default = (
            self.command_prefixes[0] if self.command_prefixes else ''
        )

    def normalize_command_content(self, raw: str) -> str | None:
        """Strip configured prefix(es) from raw message text.

        Returns:
            Normalized content, or ``None`` if the message should be ignored.
        """
        return normalize_command_content_text(
            raw,
            self.command_prefixes,
            require_prefix=self.require_command_prefix,
        )

    def format_keyword_response(self, response_format: str, message: MeshMessage) -> str:
        """Format a keyword response string with message data.

        Args:
            response_format: The response string format with placeholders.
            message: The message object containing context for placeholders.

        Returns:
            str: The formatted response string.
        """
        # Use shared formatting function from utils
        return format_keyword_response_with_placeholders(
            response_format,
            message,
            self.bot,
            mesh_info=None  # Keywords don't use mesh info placeholders
        )

    def get_max_message_length(self, message: MeshMessage) -> int:
        """Return max message body size in UTF-8 bytes (DM=158, channel per firmware budget).

        Regional (non-global) flood scope reduces the channel body budget by
        ``CHANNEL_REGIONAL_FLOOD_SCOPE_BODY_OVERHEAD`` bytes.

        Mirrors ``BaseCommand.get_max_message_length`` but works on the manager level so it
        can be called outside of a specific command instance.
        """
        if message.is_dm:
            return DM_BODY_LIMIT
        username: str | None = None
        try:
            if hasattr(self.bot, 'meshcore') and self.bot.meshcore:
                username = self_info_name(
                    getattr(self.bot.meshcore, 'self_info', None), ('name', 'user_name')
                )
        except Exception:
            pass
        if not username:
            username = self.bot.config.get('Bot', 'bot_name', fallback='Bot')
        max_length = channel_body_limit(username)
        if not MeshMessage.is_global_flood_scope(message.effective_outgoing_flood_scope(self.bot)):
            max_length -= CHANNEL_REGIONAL_FLOOD_SCOPE_BODY_OVERHEAD
        return max_length

    def _send_scope(
        self, *, scope: str | None, channel: str | None
    ) -> tuple[str | None, str, bool]:
        """``(resolved, scope_to_use, is_global)`` for a channel send.

        ``resolved`` is resolve_channel_send_scope's answer (None: fall back to
        outgoing_flood_scope_override); ``scope_to_use`` is normalized unless the
        scope is global, where it is the raw marker.
        """
        resolved = self.resolve_channel_send_scope(scope=scope, channel=channel)
        scope_to_use = (
            resolved if resolved is not None else self._outgoing_flood_scope_override()
        ) or ""
        # is_global_marker, not a bare membership test: a hand-written
        # "none" normalizes to the global marker everywhere else, so
        # treating it as the region "#none" here would send scoped.
        scope_is_global = is_global_marker(scope_to_use)
        if not scope_is_global:
            scope_to_use = self._normalize_scope_name(scope_to_use)
        return resolved, scope_to_use, scope_is_global

    def effective_channel_send_scope(
        self, *, channel: str | None = None, scope: str | None = None
    ) -> str | None:
        """The flood scope ``send_channel_message`` will actually apply to a send.

        Mirrors that method's own resolution order so a caller can size a body
        before handing it over. Budgeting on the raw ``scope`` argument alone
        overshoots whenever the send goes on to resolve a regional scope from
        ``flood_scope.<channel>`` or ``outgoing_flood_scope_override``.

        Returns:
            The scope string the send will use, or ``None`` for global flood.
        """
        try:
            # The same resolution send_channel_message runs: this function exists
            # to predict that decision, so any divergence would size the body
            # against a scope the send will not use.
            _, scope_to_use, scope_is_global = self._send_scope(scope=scope, channel=channel)
            if scope_is_global:
                return None
            return scope_to_use
        except Exception:  # noqa: BLE001 - budgeting must never break a send
            # Unknown means assume regional, which only ever makes bodies smaller.
            return "#unknown"

    def channel_body_budget(
        self, *, channel: str | None = None, scope: str | None = None
    ) -> int:
        """UTF-8 byte budget for one channel message body.

        Channel messages go on the air framed as ``"<username>: <body>"`` inside
        the firmware's 160-byte text limit, and a regional flood scope costs a
        further ``CHANNEL_REGIONAL_FLOOD_SCOPE_BODY_OVERHEAD`` bytes. Callers with
        no ``MeshMessage`` in hand -- the webhook, services, the central guard in
        ``send_channel_message`` -- use this instead of ``get_max_message_length``.

        The size itself comes from ``models.channel_body_limit``, the same helper
        ``get_max_message_length`` and the web viewer use. It has to: a guard that
        computed a smaller budget than commands size their output against would
        split replies that were already the right length.
        """
        username = ""
        try:
            self_info = getattr(getattr(self.bot, "meshcore", None), "self_info", None)
            username = self_info_name(self_info, ("name", "user_name")) or ""
        except Exception:  # noqa: BLE001 - budget must never break a send
            username = ""
        if not isinstance(username, str) or not username:
            try:
                username = self.bot.config.get("Bot", "bot_name", fallback="") or ""
            except Exception:  # noqa: BLE001 - budget must never break a send
                username = ""
        # A stubbed or misconfigured source can hand back a non-string; fall back to
        # the most conservative budget rather than raising inside the send path.
        if not isinstance(username, str):
            username = ""

        budget = channel_body_limit(username)
        if self.effective_channel_send_scope(channel=channel, scope=scope):
            budget -= CHANNEL_REGIONAL_FLOOD_SCOPE_BODY_OVERHEAD
        return budget

    def check_keywords(self, message: MeshMessage) -> list[tuple]:
        """Check message content for keywords and return matching responses.

        Evaluates the message against configured keywords, custom syntax patterns,
        and command triggers.

        Args:
            message: The incoming message to check.

        Returns:
            List[tuple]: List of (trigger, response) tuples for matched keywords.
        """
        matches: list[tuple[str, str | None]] = []
        normalized = self.normalize_command_content(message.content)
        if normalized is None:
            return matches
        content = normalized
        content_lower = content.lower()

        # Persist the normalized (prefix-stripped) content to the shared message once,
        # before iterating commands. Each command's cleanup_message_for_matching would
        # otherwise re-strip/re-reject the prefix off this same object; the first
        # keyword command would consume the prefix and break matching for every command
        # after it. The flag tells per-command cleanup the prefix is already handled.
        message.content = content
        message.content_lower = content_lower
        message.prefix_normalized = True

        # Check for help requests first (special handling).
        # Check both English "help" and translated help keywords.
        #
        # Respect the [Help_Command] enabled flag: this special path bypasses the
        # plugin loop (where can_execute() normally enforces enablement), so without
        # this guard it would respond to "help" even when the command is disabled.
        # When no help command is loaded we keep the legacy default of responding to
        # the literal "help" keyword (help defaults to enabled).
        help_command = self.commands.get('help')
        help_enabled = getattr(help_command, 'help_enabled', True) if help_command is not None else True
        if help_enabled:
            help_keywords = ['help']
            if help_command is not None and hasattr(help_command, 'keywords'):
                help_keywords = [k.lower() for k in help_command.keywords]

            # Check if message starts with any help keyword
            for help_keyword in help_keywords:
                if content_lower.startswith(help_keyword + ' ') or content_lower == help_keyword:
                    # Check channel restrictions for help keyword (same as other keywords/commands)
                    # DMs are allowed if respond_to_dms is enabled
                    if message.is_dm:
                        if not self.bot.config.getboolean('Channels', 'respond_to_dms', fallback=True):
                            break  # DMs disabled, skip help keyword
                    else:
                        # For channel messages, honor the help command's channel access:
                        # its per-command `channels` override when set, otherwise the
                        # global monitor_channels. Without this the special path would
                        # ignore [Help_Command] channels = ... (it bypasses the plugin
                        # loop where is_channel_allowed is normally enforced). Fall back
                        # to a bare monitor_channels check when no help command is loaded.
                        if help_command is not None and hasattr(help_command, 'is_channel_allowed'):
                            if not help_command.is_channel_allowed(message):
                                break  # Not allowed in this channel, skip help keyword
                        elif message.channel not in self.monitor_channels:
                            break  # Channel not monitored, skip help keyword
                        # When channel_keywords is set, only allow listed triggers in channel
                        if not self._is_channel_trigger_allowed('help', message):
                            break

                    # Channel check passed, process help request
                    if content_lower.startswith(help_keyword + ' '):
                        command_name = content_lower[len(help_keyword):].strip()  # Remove help keyword prefix
                        help_text = self.get_help_for_command(command_name, message)
                        # Format the help response with message data (same as other keywords)
                        help_text = self.format_keyword_response(help_text, message)
                        matches.append(('help', help_text))
                        return matches
                    elif content_lower == help_keyword:
                        help_text = self.get_general_help(message)
                        # Format the help response with message data (same as other keywords)
                        help_text = self.format_keyword_response(help_text, message)
                        matches.append(('help', help_text))
                        return matches

        # Check all loaded plugins for matches
        for command_name, command in self.commands.items():
            if command.should_execute(message):
                # Check if we should queue instead of skip (for global cooldowns near expiring)
                should_queue, remaining = self._should_queue_command(command, message)
                if should_queue and self._queue_command(command, message, remaining):
                    continue  # Silently queue, don't add to matches
                    # Queue failed, fall through to normal check

                # Check if command can execute (includes channel access check)
                if not command.can_execute(message):
                    continue  # Skip this command if it can't execute (wrong channel, cooldown, etc.)

                # Check network connectivity for commands that require internet
                if command.requires_internet:
                    has_internet = self._check_internet_cached()
                    if not has_internet:
                        self.logger.warning(f"Command '{command_name}' requires internet but network is unavailable")
                        # Skip this command - don't add to matches
                        continue

                # When channel_keywords is set, only allow listed triggers in channel
                if not self._is_channel_trigger_allowed(command_name, message):
                    continue

                # Get response format and generate response
                response_format = command.get_response_format()
                if response_format:
                    response = command.format_response(message, response_format)
                    matches.append((command_name, response))
                else:
                    # For commands without response format, they handle their own response
                    # We'll mark them as matched but let execute_commands handle the actual execution
                    matches.append((command_name, None))

        # Check remaining keywords that don't have plugins
        for keyword, response_format in self.keywords.items():
            # Skip if we already have a plugin handling this keyword
            if any(keyword.lower() in [k.lower() for k in cmd.keywords] for cmd in self.commands.values()):
                continue

            # Check channel restrictions for plain keywords (same as commands)
            # DMs are allowed if respond_to_dms is enabled
            if message.is_dm:
                if not self.bot.config.getboolean('Channels', 'respond_to_dms', fallback=True):
                    continue  # DMs disabled, skip this keyword
            else:
                # For channel messages, check if channel is in monitor_channels
                if message.channel not in self.monitor_channels:
                    continue  # Channel not monitored, skip this keyword
                # When channel_keywords is set, only allow listed triggers in channel
                if not self._is_channel_trigger_allowed(keyword, message):
                    continue

            keyword_lower = keyword.lower()

            # Check for exact match first
            if keyword_lower == content_lower:
                try:
                    # Format the response with available message data
                    response = self.format_keyword_response(response_format, message)
                    matches.append((keyword, response))
                except Exception as e:
                    # Fallback to simple response if formatting fails
                    self.logger.warning(f"Error formatting response for '{keyword}': {e}")
                    matches.append((keyword, response_format))
            # Check if the message starts with the keyword (followed by space or end of string)
            # This ensures the keyword is the first word in the message
            elif content_lower.startswith(keyword_lower):
                # Check if it's followed by a space or is the end of the message
                if len(content_lower) == len(keyword_lower) or content_lower[len(keyword_lower)] == ' ':
                    try:
                        # Format the response with available message data
                        response = self.format_keyword_response(response_format, message)
                        matches.append((keyword, response))
                    except Exception as e:
                        # Fallback to simple response if formatting fails
                        self.logger.warning(f"Error formatting response for '{keyword}': {e}")
                        matches.append((keyword, response_format))

        return matches

    def _normalize_trigger_text(self, raw: str) -> str:
        """
        Normalize user input / triggers:
        - strip configured command_prefix if present
        - strip legacy leading "!" if no command_prefix configured
        - lowercase
        - trim + collapse whitespace
        """
        if raw is None:
            return ""
        normalized = self.normalize_command_content(raw)
        if normalized is None:
            return ""

        # case-insensitive + ignore extra spaces
        return " ".join(normalized.lower().split())

    def match_randomline(self, message: MeshMessage) -> tuple[str, str] | None:
        """
        Exact-match message content against RandomLine triggers.
        Returns (key, response) or None.
        Matching is case-insensitive and ignores extra spaces.
        """
        if not self.bot.config.has_section('RandomLine'):
            return None

        if getattr(message, 'prefix_normalized', False):
            content = (message.content or "").strip()
        else:
            normalized = self.normalize_command_content(message.content or "")
            if normalized is None:
                return None
            content = normalized

        # Normalize: lowercase + collapse whitespace
        content_norm = " ".join(content.lower().split())
        if not content_norm:
            return None

        # Build trigger -> key map from config: triggers.<key> = csv list
        trigger_map = {}
        for cfg_key, cfg_val in self.bot.config.items('RandomLine'):
            if not cfg_key.startswith('triggers.'):
                continue

            key = cfg_key.split('.', 1)[1].strip()
            if not key:
                continue

            raw_triggers = [t.strip() for t in (cfg_val or "").split(",") if t.strip()]
            for trig in raw_triggers:
                trig_norm = " ".join(trig.lower().split())
                if trig_norm:
                    trigger_map[trig_norm] = key

        key = trigger_map.get(content_norm)
        if not key:
            return None

        # Channel restrictions (mirror the plain keyword restrictions)
        if message.is_dm:
            if not self.bot.config.getboolean('Channels', 'respond_to_dms', fallback=True):
                return None
        else:
            # Optional per-trigger channel list: channel.<key> or channels.<key> (e.g. channel.momjoke = #jokes)
            # When set, trigger is allowed only in those channels (even if not in global monitor_channels)
            channel_opt = self.bot.config.get('RandomLine', f'channel.{key}', fallback='').strip()
            if not channel_opt:
                channel_opt = self.bot.config.get('RandomLine', f'channels.{key}', fallback='').strip()
            if channel_opt:
                allowed = [ch.strip() for ch in channel_opt.split(',') if ch.strip()]
                if allowed:
                    # Normalize for comparison: lowercase, strip optional #
                    msg_ch = (message.channel or '').lower().strip().lstrip('#')
                    allowed_normalized = {ch.lower().strip().lstrip('#') for ch in allowed}
                    if msg_ch not in allowed_normalized:
                        return None
                    # Per-trigger channels allowed even when not in monitor_channels; skip global check
                else:
                    if message.channel not in self.monitor_channels:
                        return None
            else:
                if message.channel not in self.monitor_channels:
                    return None
            if not self._is_channel_trigger_allowed(key, message):
                return None

        configured_file_path = self.bot.config.get('RandomLine', f'file.{key}', fallback='').strip()
        if not configured_file_path:
            self.logger.warning(f"RandomLine matched '{key}' but missing config file.{key}")
            return None

        try:
            validated_path = validate_safe_path(configured_file_path, allow_absolute=True)
        except ValueError:
            validated_path = None
        if validated_path is None:
            self.logger.warning(
                f"RandomLine: unsafe or restricted path rejected for '{key}': {configured_file_path}"
            )
            return None
        file_path = str(validated_path)

        # Read usable lines
        try:
            if Path(file_path).is_file():
                with open(file_path, encoding="utf-8") as f:
                    lines = [ln.strip() for ln in f.readlines()]
            else:
                # Shipped RandomLine defaults live in package data in wheels.
                # Only map the documented data/randomlines path; arbitrary
                # missing custom files must still fail instead of silently
                # selecting a same-named bundled file.
                normalized = configured_file_path.replace("\\", "/").lstrip("./")
                marker = "data/randomlines/"
                if not normalized.startswith(marker):
                    raise FileNotFoundError(file_path)
                resource_name = normalized.removeprefix(marker)
                if not resource_name or "/" in resource_name:
                    raise FileNotFoundError(file_path)
                bundled = resources.files("data.randomlines").joinpath(resource_name)
                if not bundled.is_file():
                    raise FileNotFoundError(file_path)
                lines = [ln.strip() for ln in bundled.read_text(encoding="utf-8").splitlines()]
            lines = [ln for ln in lines if ln]  # drop blank lines
        except Exception as e:
            self.logger.error(f"RandomLine error reading {file_path} for '{key}': {e}", exc_info=True)
            return None

        if not lines:
            self.logger.warning(f"RandomLine file is empty for '{key}': {file_path}")
            return None

        chosen = random.choice(lines)

        prefix = self.bot.config.get('RandomLine', f'prefix.{key}', fallback='').strip()
        if not prefix:
            prefix = (self.bot.config.get('RandomLine', 'prefix.default', fallback='') or '').strip()

        response = f"{prefix} {chosen}".strip() if prefix else chosen
        return key, response

    async def handle_advert_command(self, message: MeshMessage):
        """Handle the advert command from DM.

        Executes the advert command specifically, ensuring proper stat recording
        and response handling.

        Args:
            message: The message triggering the advert command.
        """
        command = self.commands['advert']
        await command.execute(message)

        # Small delay to ensure send_response has completed
        await asyncio.sleep(0.1)

        # Determine if a response was sent
        response_sent = False
        if hasattr(command, 'last_response') and command.last_response or hasattr(self, '_last_response') and self._last_response:
            response_sent = True

        # Record command execution in stats database
        self.record_command_stat(message, 'advert', response_sent)

    async def send_dm(
        self,
        recipient_id: str,
        content: str,
        command_id: str | None = None,
        skip_user_rate_limit: bool = False,
        rate_limit_key: str | None = None,
    ) -> bool:
        """Send a direct message using meshcore-cli command.

        Handles contact lookup, rate limiting, and uses retry logic if available.

        Args:
            recipient_id: The recipient's name or ID.
            content: The message content to send.
            command_id: Optional command_id for repeat tracking (if not provided, one will be generated).
            skip_user_rate_limit: If True, skip user rate limiter checks (for automated responses).
            rate_limit_key: Optional key for per-user rate limiting (e.g. from get_rate_limit_key(message)).

        Returns:
            bool: True if sent successfully, False otherwise.
        """
        if not self.bot.connected or not self.bot.meshcore:
            return False

        if self.bot.is_radio_zombie:
            self.bot.logger.warning("send_dm suppressed — radio is in zombie state; power cycle required")
            return False
        if self.bot.is_radio_offline:
            allowed, trial = self.bot._admit_measured_send()
            if not allowed:
                self.bot.logger.warning("send_dm suppressed — radio is offline (repeated send timeouts)")
                return False
            return await self.bot._send_as_offline_trial(
                trial,
                lambda: self.send_dm(
                    recipient_id, content, command_id=command_id,
                    skip_user_rate_limit=skip_user_rate_limit, rate_limit_key=rate_limit_key,
                ),
            )

        # Check all rate limits
        can_send, reason = await self._check_rate_limits(
            skip_user_rate_limit=skip_user_rate_limit, rate_limit_key=rate_limit_key
        )
        if not can_send:
            if reason:
                self.logger.warning(reason)
            return False

        try:
            # Name lookup first (backward compatible), then pubkey/prefix in the
            # radio snapshot and NEW_CONTACT pending list (not yet in contacts).
            contact = self.bot.meshcore.get_contact_by_name(recipient_id)
            lookup_type = "name"
            if not contact:
                recipient_key = (recipient_id or "").strip()
                sources: list[tuple[str, dict[str, Any]]] = []
                contacts = getattr(self.bot.meshcore, "contacts", None)
                if isinstance(contacts, dict) and contacts:
                    sources.append(("pubkey_prefix", contacts))
                pending = getattr(self.bot.meshcore, "pending_contacts", None)
                if isinstance(pending, dict) and pending:
                    sources.append(("pending_contact", pending))
                for source_name, source in sources:
                    for contact_data in source.values():
                        if not isinstance(contact_data, dict):
                            continue
                        public_key = (contact_data.get("public_key", "") or "").strip()
                        if not public_key:
                            continue
                        if public_key == recipient_key or public_key.startswith(recipient_key):
                            contact = contact_data
                            lookup_type = source_name
                            self.logger.debug(
                                "Resolved DM recipient '%s' via %s lookup",
                                sanitize_name(recipient_key),
                                source_name,
                            )
                            break
                    if contact:
                        break

            if not contact:
                self.logger.error(
                    "Contact not found for DM recipient identifier: %s",
                    sanitize_name(recipient_id),
                )
                return False

            # Use the contact name for logging
            contact_name = contact.get('name', contact.get('adv_name', recipient_id))
            if lookup_type != "name":
                self.logger.info(
                    "Sending DM to %s (resolved via %s)",
                    sanitize_name(contact_name),
                    lookup_type,
                )
            else:
                self.logger.info("Sending DM to %s", sanitize_name(contact_name))

            command_id = self._record_transmission(
                content, contact_name, 'dm', command_id,
                recipient_key=contact.get('public_key') if isinstance(contact, dict) else None,
            )

            # Central DM length guard: firmware MAX_TEXT_LEN is 160; bot budget is 158.
            dm_max_bytes = DM_BODY_LIMIT
            content_bytes = len(content.encode("utf-8"))
            if content_bytes > dm_max_bytes:
                chunks = self.split_text_into_utf8_chunks(content, dm_max_bytes)
                self.logger.warning(
                    "DM to %s exceeds %d UTF-8 bytes (%d); auto-splitting into %d chunk(s)",
                    sanitize_name(contact_name),
                    dm_max_bytes,
                    content_bytes,
                    len(chunks),
                )
                sleep_time = self._chunk_spacing_seconds()
                for i, chunk in enumerate(chunks):
                    if i > 0:
                        await self.bot.bot_tx_rate_limiter.wait_for_tx()
                        await asyncio.sleep(sleep_time)
                        can_send_chunk, reason = await self._check_rate_limits(
                            skip_user_rate_limit=True, rate_limit_key=rate_limit_key
                        )
                        if not can_send_chunk:
                            if reason:
                                self.logger.warning(reason)
                            return False
                    if not await self._send_dm_payload(
                        contact, contact_name, chunk, rate_limit_key=rate_limit_key
                    ):
                        self.logger.warning(
                            "Auto-split DM failed at chunk %d of %d to %s",
                            i + 1,
                            len(chunks),
                            sanitize_name(contact_name),
                        )
                        return False
                return True

            return await self._send_dm_payload(
                contact, contact_name, content, rate_limit_key=rate_limit_key
            )

        except Exception as e:
            self.logger.error(f"Failed to send DM: {e}")
            return False

    def _dm_min_ack_timeout(self) -> float:
        """Shortest time to wait for a DM's ACK on each attempt, in seconds.

        ``send_msg_with_retry`` otherwise waits 1.2x the radio's
        ``suggested_timeout``, which the firmware derives from the packet's
        airtime and hop count with only ~750 ms of fixed allowance. The round
        trip also carries fixed costs that do not shrink with airtime: the
        recipient's ACK delay, each repeater's retransmit and rx delays, the
        radio's TX queue, and the host link. On a fast preset a zero-hop estimate is barely over a second, so the ACK of
        a message that arrived lands after the last attempt has given up, and
        the send reports a failure for a delivered message. A floor only
        lengthens the wait before declaring failure; an ACK still ends it at
        once.
        """
        try:
            value = self.bot.config.getfloat(
                'Bot', 'dm_min_ack_timeout', fallback=DM_MIN_ACK_TIMEOUT_DEFAULT
            )
        except ValueError:
            return DM_MIN_ACK_TIMEOUT_DEFAULT
        # NaN fails every comparison, so it would pass the cap below untouched.
        if math.isnan(value) or value < 0:
            return DM_MIN_ACK_TIMEOUT_DEFAULT
        # A value meant as milliseconds would otherwise hold one DM for hours.
        return min(value, DM_MIN_ACK_TIMEOUT_MAX)

    async def _send_dm_payload(
        self,
        contact: Any,
        contact_name: str,
        content: str,
        *,
        rate_limit_key: str | None = None,
    ) -> bool:
        """Send a single DM payload that is already within the RF byte budget."""
        try:
            try:
                self.logger.debug("Using send_msg_with_retry for improved reliability")

                # Use send_msg_with_retry with configurable retry parameters
                max_attempts = self.bot.config.getint('Bot', 'dm_max_retries', fallback=3)
                max_flood_attempts = self.bot.config.getint('Bot', 'dm_max_flood_attempts', fallback=2)
                flood_after = self.bot.config.getint('Bot', 'dm_flood_after', fallback=2)
                timeout = 0  # Use suggested timeout from meshcore
                min_timeout = self._dm_min_ack_timeout()

                self.logger.debug(
                    f"Attempting DM send with {max_attempts} max attempts "
                    f"(ACK wait at least {min_timeout:g}s per attempt)"
                )
                result = await self.bot.meshcore.commands.send_msg_with_retry(
                    contact,
                    content,
                    max_attempts=max_attempts,
                    max_flood_attempts=max_flood_attempts,
                    flood_after=flood_after,
                    timeout=timeout,
                    min_timeout=min_timeout,
                )

            except AttributeError:
                # Fallback to regular send_msg for older meshcore versions
                self.logger.debug("send_msg_with_retry not available, using send_msg")
                result = await self.bot.meshcore.commands.send_msg(contact, content)

            # Check if send_msg_with_retry was used
            used_retry_method = (hasattr(self.bot.meshcore, 'commands') and
                               hasattr(self.bot.meshcore.commands, 'send_msg_with_retry'))

            # Handle result using unified handler
            return self._handle_send_result(
                result, "DM", contact_name, used_retry_method, rate_limit_key=rate_limit_key
            )
        except Exception as e:
            self.logger.error(f"Failed to send DM payload: {e}")
            return False

    async def send_channel_message(
        self,
        channel: str,
        content: str,
        command_id: str | None = None,
        skip_user_rate_limit: bool = False,
        rate_limit_key: str | None = None,
        scope: str | None = None,
        timestamp: datetime | None = None,
        _skip_length_guard: bool = False,
        skip_channel_rate_limit: bool = False,
    ) -> bool:
        """Send a channel message using meshcore_py (optional flood scope).

        Resolves channel names to numbers and handles rate limiting. A body over
        the RF budget is split and sent as several messages (see the length guard
        below); ``_skip_length_guard`` is internal and stops
        ``send_channel_messages_chunked`` re-entering that split.
        If [Channels] outgoing_flood_scope_override is set (or scope is passed explicitly),
        uses that scope for this send then restores global flood. When neither is set,
        scope defaults to global flood. Scope values "" / "*" / "0" mean global.
        """
        outcome = await self.send_channel_message_outcome(
            channel, content, command_id=command_id,
            skip_user_rate_limit=skip_user_rate_limit, rate_limit_key=rate_limit_key,
            scope=scope, timestamp=timestamp, _skip_length_guard=_skip_length_guard,
            skip_channel_rate_limit=skip_channel_rate_limit,
        )
        return outcome.ok

    async def send_channel_message_outcome(
        self,
        channel: str,
        content: str,
        command_id: str | None = None,
        skip_user_rate_limit: bool = False,
        rate_limit_key: str | None = None,
        scope: str | None = None,
        timestamp: datetime | None = None,
        _skip_length_guard: bool = False,
        skip_channel_rate_limit: bool = False,
        *,
        start_chunk: int = 0,
    ) -> ChannelSendOutcome:
        """Store accepted_chunks and pass it as start_chunk on retry.

        Keep the text, channel, scope and byte budget unchanged. The count
        includes chunks accepted on earlier attempts.
        """
        # An oversized frame gets no confirmation and can trigger radio recovery.
        # Plan the split before admission so suppressed retries keep their count.
        chunks = None
        if not _skip_length_guard:
            budget = self.channel_body_budget(channel=channel, scope=scope)
            content_bytes = len(content.encode("utf-8"))
            if content_bytes > budget:
                chunks = self.split_text_into_numbered_utf8_chunks(content, budget)

        total = len(chunks) if chunks is not None else 1
        if not 0 <= start_chunk <= total:
            raise ValueError("start_chunk must be between zero and the total chunk count")
        progress = ChannelSendOutcome(start_chunk, total)
        if progress.ok or not self.bot.connected or not self.bot.meshcore:
            return progress

        if self.bot.is_radio_zombie:
            self.bot.logger.warning("send_channel_message suppressed — radio is in zombie state; power cycle required")
            return progress
        if self.bot.is_radio_offline:
            allowed, trial = self.bot._admit_measured_send()
            if not allowed:
                self.bot.logger.warning(
                    "send_channel_message suppressed — radio is offline (repeated send timeouts)"
                )
                return progress

            async def send_trial() -> bool:
                nonlocal progress
                progress = await self.send_channel_message_outcome(
                    channel, content, command_id=command_id,
                    skip_user_rate_limit=skip_user_rate_limit, rate_limit_key=rate_limit_key,
                    scope=scope, timestamp=timestamp, _skip_length_guard=_skip_length_guard,
                    skip_channel_rate_limit=skip_channel_rate_limit,
                    start_chunk=start_chunk,
                )
                return progress.ok

            await self.bot._send_as_offline_trial(trial, send_trial)
            return progress

        if chunks is not None:
            self.logger.warning(
                "Channel message to %s exceeds %d UTF-8 bytes (%d); "
                "auto-splitting into %d chunk(s)",
                channel,
                budget,
                content_bytes,
                len(chunks),
            )
            for link in self.links_split_across(content, chunks):
                self.logger.warning(
                    "Link too long for one %d-byte message and had to be cut, so it "
                    "will not be clickable: %s — shorten links before sending",
                    budget,
                    link,
                )
            return await self._send_channel_chunks_outcome(
                channel,
                chunks,
                start_chunk=start_chunk,
                command_id=command_id,
                skip_user_rate_limit=skip_user_rate_limit,
                rate_limit_key=rate_limit_key,
                scope=scope,
                timestamp=timestamp,
                skip_channel_rate_limit=skip_channel_rate_limit,
            )

        # Check all rate limits (including per-channel)
        can_send, reason = await self._check_rate_limits(
            skip_user_rate_limit=skip_user_rate_limit, rate_limit_key=rate_limit_key,
            channel=channel,
            skip_channel_rate_limit=skip_channel_rate_limit,
        )
        if not can_send:
            if reason:
                self.logger.warning(reason)
            return progress

        try:
            # Get channel number from channel name
            channel_num = self.bot.channel_manager.get_channel_number(channel)

            # Check if channel was found (None indicates channel name not found)
            if channel_num is None:
                self.logger.error(f"Channel '{channel}' not found. Cannot send message.")
                return progress

            self.logger.info(f"Sending channel message to {channel} (channel {channel_num}): {content}")

            command_id = self._record_transmission(content, channel, 'channel', command_id, channel_idx=channel_num)

            # Optional flood scope (region): set before send, restore after
            resolved, scope_to_use, scope_is_global = self._send_scope(scope=scope, channel=channel)
            override_cfg = self._outgoing_flood_scope_override()
            if scope_is_global:
                if override_cfg:
                    self.logger.warning(
                        "Outbound channel flood scope: global (no set_flood_scope); "
                        "outgoing_flood_scope_override=%r was not applied "
                        "(explicit scope=%r)",
                        override_cfg,
                        scope,
                    )
                else:
                    self.logger.debug("Outbound channel flood scope: global (no set_flood_scope)")
            else:
                scope_source = "explicit argument" if scope is not None else (
                    "outgoing_flood_scope_override"
                    if resolved is None and override_cfg
                    else "reply_scope or config"
                )
                self.logger.info(
                    "Outbound channel flood scope: %s (%s; set_flood_scope)",
                    scope_to_use,
                    scope_source,
                )
            scoped = not scope_is_global

            target = f"{channel} (channel {channel_num})"
            # Retry on no_event_received: max 2 extra attempts, 2s apart
            _max_retries = 2
            for _attempt in range(_max_retries + 1):
                # Hold the radio from set to restore so no other send goes out
                # under this message's scope.
                async with self.bot.radio_session() if scoped else contextlib.nullcontext():
                    # The set is inside the try as well: a raising set_flood_scope
                    # would otherwise leave the device pinned to this region, and
                    # every later send would go out under it.
                    try:
                        if scoped:
                            _scope_result = await self.bot.meshcore.commands.set_flood_scope(scope_to_use)
                            if _scope_result is None or getattr(_scope_result, "type", None) == EventType.ERROR:
                                if _attempt == 0:
                                    self.logger.warning(
                                        "set_flood_scope(%s) failed (result=%s); "
                                        "message will be sent with current firmware scope",
                                        scope_to_use, _scope_result,
                                    )
                                else:
                                    self.logger.warning(
                                        "set_flood_scope(%s) failed on retry re-apply (result=%s)",
                                        scope_to_use, _scope_result,
                                    )
                        result = await self.bot.meshcore.commands.send_chan_msg(
                            channel_num, content,
                            timestamp=int(timestamp.timestamp()) if timestamp else None,
                        )
                    finally:
                        if scoped:
                            _restore_result = await self.bot.meshcore.commands.set_flood_scope("*")
                            if _restore_result is None or getattr(_restore_result, "type", None) == EventType.ERROR:
                                self.logger.warning(
                                    "set_flood_scope('*') restore failed (result=%s)", _restore_result
                                )

                if self._is_no_event_received(result) and _attempt < _max_retries:
                    self.logger.warning(
                        f"Channel message to {target}: no_event_received "
                        f"(attempt {_attempt + 1}/{_max_retries + 1}), retrying in 2s"
                    )
                    await asyncio.sleep(2)
                    continue
                break

            # Handle result using unified handler
            success = self._handle_send_result(
                result, "Channel message", target, rate_limit_key=rate_limit_key
            )
            if success:
                ch_limiter = getattr(self.bot, 'channel_rate_limiter', None)
                if ch_limiter:
                    ch_limiter.record_send(channel)
            if success and getattr(self.bot, 'channel_sent_listeners', None):
                bot_name = self.bot.config.get('Bot', 'bot_name', fallback='Bot')
                payload = {'channel_idx': channel_num, 'text': f'{bot_name}: {content}'}
                synthetic_event = type('Event', (), {'payload': payload})()
                for cb in list(self.bot.channel_sent_listeners):
                    async def _run_listener(listener, event):
                        try:
                            await listener(event, None)
                        except Exception as e:
                            self.logger.warning(
                                "Channel sent listener error: %s", e, exc_info=True
                            )
                    asyncio.create_task(_run_listener(cb, synthetic_event))
            return ChannelSendOutcome(int(success), 1)

        except Exception as e:
            self.logger.error(f"Failed to send channel message: {e}")
            return progress

    async def send_channel_messages_chunked(
        self,
        channel: str,
        chunks: list[str],
        *,
        command_id: str | None = None,
        skip_user_rate_limit: bool = True,
        rate_limit_key: str | None = None,
        scope: str | None = None,
        timestamp: datetime | None = None,
        skip_channel_rate_limit: bool = False,
    ) -> bool:
        """Send multiple channel messages with rate-limit spacing between chunks.

        Uses bot_tx_rate_limiter and configured bot_tx_rate_limit_seconds so each
        chunk after the first is spaced correctly. For the first chunk, uses the
        provided skip_user_rate_limit, rate_limit_key and skip_channel_rate_limit;
        subsequent chunks always skip user and per-channel rate limits so
        continuation parts of an already-admitted multi-part send are not dropped
        by the channel cooldown recorded by chunk 1.

        Args:
            channel: Channel name to send to.
            chunks: List of message strings to send in order.
            command_id: Optional command_id for repeat tracking.
            skip_user_rate_limit: If True, skip user/global rate limit for first chunk (default True for services).
            rate_limit_key: Optional key for per-user rate limit on first chunk only.
            scope: Optional flood scope for send (see send_channel_message).
            timestamp: Optional timestamp applied to every chunk.
            skip_channel_rate_limit: If True, skip per-channel rate limit for first chunk too (default False).

        Returns:
            bool: True if all chunks were sent successfully, False on first failure.
        """
        outcome = await self._send_channel_chunks_outcome(
            channel, chunks, command_id=command_id,
            skip_user_rate_limit=skip_user_rate_limit, rate_limit_key=rate_limit_key,
            scope=scope, timestamp=timestamp, skip_channel_rate_limit=skip_channel_rate_limit,
        )
        return outcome.ok

    async def _send_channel_chunks_outcome(
        self,
        channel: str,
        chunks: list[str],
        *,
        command_id: str | None = None,
        skip_user_rate_limit: bool = True,
        rate_limit_key: str | None = None,
        scope: str | None = None,
        timestamp: datetime | None = None,
        skip_channel_rate_limit: bool = False,
        start_chunk: int = 0,
    ) -> ChannelSendOutcome:
        if not chunks:
            return ChannelSendOutcome(0, 0)
        sleep_time = self._chunk_spacing_seconds()
        for i in range(start_chunk, len(chunks)):
            if i > 0:
                await self.bot.bot_tx_rate_limiter.wait_for_tx()
                await asyncio.sleep(sleep_time)
            skip_first = skip_user_rate_limit if i == 0 else True
            key_first = rate_limit_key if i == 0 else None
            skip_channel_first = skip_channel_rate_limit if i == 0 else True
            success = await self.send_channel_message(
                channel,
                chunks[i],
                command_id=command_id,
                skip_user_rate_limit=skip_first,
                rate_limit_key=key_first,
                scope=scope,
                timestamp=timestamp,
                # Chunks are already sized to the budget; re-running the guard
                # here would only risk splitting them a second time.
                _skip_length_guard=True,
                skip_channel_rate_limit=skip_channel_first,
            )
            if not success:
                self.logger.warning(
                    "Chunked channel send failed at chunk %d of %d to %s", i + 1, len(chunks), channel
                )
                return ChannelSendOutcome(i, len(chunks))
        return ChannelSendOutcome(len(chunks), len(chunks))

    def _find_help_command(self, lookup_name: str) -> Any | None:
        """Resolve an exact command name or alias."""
        normalized_name = lookup_name.lower()
        command = self.commands.get(normalized_name) or self.commands.get(lookup_name)
        if command:
            return command

        if hasattr(self, 'plugin_loader') and hasattr(self.plugin_loader, 'keyword_mappings'):
            mapped_name = self.plugin_loader.keyword_mappings.get(normalized_name)
            if mapped_name:
                command = self.commands.get(mapped_name)
                if command:
                    return command

        for cmd_instance in self.commands.values():
            if (
                hasattr(cmd_instance, 'keywords')
                and normalized_name in [keyword.lower() for keyword in cmd_instance.keywords]
            ):
                return cmd_instance
        return None

    def get_help_for_command(self, command_name: str, message: MeshMessage | None = None) -> str:
        """Get help text for a specific command (LoRa-friendly compact format).

        Args:
            command_name: The name of the command to retrieve help for.
            message: Optional message object for context-aware help (e.g. translated).

        Returns:
            str: The help text for the command.
        """
        # Special handling for common help requests
        if command_name.lower() in ['commands', 'list', 'all']:
            # User is asking for a list of commands. A DM gets all of it (send_dm splits it
            # into as many messages as it needs); a channel gets the one-message list.
            return self.get_general_help(message, full=message is not None and message.is_dm)

        requested_name = command_name.strip()
        command = self._find_help_command(requested_name)
        if not command and requested_name:
            command = self._find_help_command(requested_name.split(maxsplit=1)[0])
        if command:
            help_text = help_text_for(command, message)
            if hasattr(self.bot, 'translator'):
                return self.bot.translator.translate('commands.help.specific', command=command_name, help_text=help_text)
            return f"Help {command_name}: {help_text}"

        # If still not found, return unknown command message with helpful suggestion
        # Use the help command's method to get popular commands (only primary names, no aliases)
        available_str = ""
        if 'help' in self.commands:
            help_command = self.commands['help']
            if hasattr(help_command, 'get_available_commands_list'):
                available_str = help_command.get_available_commands_list(message)

        # Fallback if help command doesn't have the method
        if not available_str:
            # Only show primary command names, not keywords
            primary_names = sorted([
                cmd.name if hasattr(cmd, 'name') else name
                for name, cmd in self.commands.items()
            ])
            available_str = ', '.join(primary_names)

        if hasattr(self.bot, 'translator'):
            return self.bot.translator.translate('commands.help.unknown', command=command_name, available=available_str)
        return f"Unknown: {command_name}. Available: {available_str}. Try 'help' for command list."

    # Prefix and suffix for general help (reserve space so suffix is never cut off)
    _HELP_PREFIX = "Bot Help: "
    _HELP_SUFFIX = " | More: 'help <command>'"

    def get_general_help(self, message: MeshMessage | None = None, *, full: bool = False) -> str:
        """Get general help text from config (LoRa-friendly compact format).

        When message is provided, only lists commands valid for the message's channel.
        Reserves space for the suffix so the message always ends with | More: 'help <command>'.
        With ``full`` the list is not shortened to one message.
        """
        # Prefer keywords config if user has customized help
        if 'help' in self.keywords:
            return self.keywords['help']
        # Fallback: build compact list from available commands (filtered by channel)
        if 'help' in self.commands:
            help_command = self.commands['help']
            if hasattr(help_command, 'get_available_commands_list'):
                max_list = None
                if message and not full and hasattr(help_command, 'get_max_message_length'):
                    max_total = help_command.get_max_message_length(message)
                    max_list = max_total - len(self._HELP_PREFIX) - len(self._HELP_SUFFIX)
                available_str = help_command.get_available_commands_list(message, max_length=max_list)
                return f"{self._HELP_PREFIX}{available_str}{self._HELP_SUFFIX}"
        # Last resort: simple list of command names (filtered by channel when message provided)
        help_cmd = self.commands.get('help')
        if help_cmd and hasattr(help_cmd, '_is_command_valid_for_channel') and message:
            primary_names = sorted([
                cmd.name if hasattr(cmd, 'name') else name
                for name, cmd in self.commands.items()
                if help_cmd._is_command_valid_for_channel(name, cmd, message)
            ])
        else:
            primary_names = sorted([
                cmd.name if hasattr(cmd, 'name') else name
                for name, cmd in self.commands.items()
            ])
        # Truncate list to reserve space for suffix when message (and thus max length) is known
        if message and help_cmd and hasattr(help_cmd, 'get_max_message_length'):
            max_total = help_cmd.get_max_message_length(message)
            max_list = max_total - len(self._HELP_PREFIX) - len(self._HELP_SUFFIX)
            if hasattr(help_cmd, '_format_commands_list_to_length'):
                list_str = help_cmd._format_commands_list_to_length(primary_names, max_list)
            else:
                list_str = ', '.join(primary_names)
        else:
            list_str = ', '.join(primary_names)
        return f"{self._HELP_PREFIX}{list_str}{self._HELP_SUFFIX}"

    async def send_response(
        self,
        message: MeshMessage,
        content: str,
        skip_user_rate_limit: bool = False,
        *,
        command_id: str | None = None,
    ) -> bool:
        """Unified method for sending responses to users.

        Automatically determines whether to send a DM or channel message based
        on the incoming message type.

        Args:
            message: The original message being responded to.
            content: The response content.
            skip_user_rate_limit: If True, skip the user rate limiter check (for automated responses).
            command_id: Optional id for repeat/transmission tracking (e.g. keyword or RandomLine flows).

        Returns:
            bool: True if response was sent successfully, False otherwise.
        """
        try:
            # Render-only invocation (see render_command_output): collect the text and
            # transmit nothing. Checked before _last_response so a background render
            # cannot overwrite the response captured for a real user's command.
            if getattr(message, 'capture_sink', None) is not None:
                message.capture_sink.append(content)
                return True

            # Store the response content for web viewer capture
            if hasattr(self, '_last_response'):
                self._last_response = content
            else:
                self._last_response = content

            rate_limit_key = self.get_rate_limit_key(message)
            if message.is_dm:
                return await self.send_dm(
                    message.sender_pubkey or message.sender_id or "",
                    content,
                    command_id,
                    skip_user_rate_limit=skip_user_rate_limit,
                    rate_limit_key=rate_limit_key,
                )
            else:
                return await self.send_channel_message(
                    message.channel or "",
                    content,
                    command_id,
                    skip_user_rate_limit=skip_user_rate_limit,
                    rate_limit_key=rate_limit_key,
                    scope=getattr(message, 'reply_scope', None),
                )
        except Exception as e:
            self.logger.error(f"Failed to send response: {e}")
            return False

    @staticmethod
    def split_text_into_chunks(text: str, max_len: int) -> list[str]:
        """Split *text* into a list of strings each at most *max_len* characters.

        Splitting prefers the last space within the limit so words are not broken;
        if no space is found the chunk is hard-split at *max_len*.

        Args:
            text: The text to split.
            max_len: Maximum length of each chunk (must be >= 1).

        Returns:
            List of non-empty chunk strings.  Returns ``[""]`` when *text* is empty.
        """
        if max_len < 1:
            max_len = 1
        if len(text) <= max_len:
            return [text]
        chunks: list[str] = []
        while text:
            if len(text) <= max_len:
                chunks.append(text)
                break
            # Try to split on the last space within the window
            split_at = text.rfind(' ', 0, max_len + 1)
            if split_at <= 0:
                split_at = max_len
            chunks.append(text[:split_at].rstrip())
            text = text[split_at:].lstrip()
        return chunks

    @staticmethod
    def _link_span_straddling(text: str, index: int) -> tuple[int, int] | None:
        """The ``(start, end)`` of a link in *text* that *index* falls inside.

        Returns ``None`` when *index* is at or outside every link's bounds, so a
        boundary that already sits between links is left alone.
        """
        for match in _LINK_PATTERN.finditer(text):
            if match.start() < index < match.end():
                return match.start(), match.end()
            if match.start() >= index:
                break  # matches are ordered; nothing later can straddle index
        return None

    @staticmethod
    def links_split_across(text: str, chunks: list[str]) -> list[str]:
        """Links from *text* that no single chunk carries whole.

        Only a link too long for a chunk of its own can end up here, and such a
        link arrives on the mesh unusable — worth a warning, since the remedy is
        operational (shorten links before they are sent) rather than a code fix.
        """
        return [
            match.group()
            for match in _LINK_PATTERN.finditer(text)
            if not any(match.group() in chunk for chunk in chunks)
        ]

    @staticmethod
    def split_text_into_utf8_chunks(text: str, max_bytes: int) -> list[str]:
        """Split *text* into chunks each at most *max_bytes* UTF-8 bytes.

        Prefers splitting on newlines, then spaces; never splits mid-codepoint,
        and never cuts a link that could travel whole in the next chunk.
        Returns ``[""]`` when *text* is empty.
        """
        if max_bytes < 1:
            max_bytes = 1
        if len(text.encode("utf-8")) <= max_bytes:
            return [text]

        chunks: list[str] = []
        remaining = text
        while remaining:
            if len(remaining.encode("utf-8")) <= max_bytes:
                chunks.append(remaining)
                break

            # Binary-search the largest prefix that fits in max_bytes
            low, high = 1, len(remaining)
            fit = 1
            while low <= high:
                mid = (low + high) // 2
                if len(remaining[:mid].encode("utf-8")) <= max_bytes:
                    fit = mid
                    low = mid + 1
                else:
                    high = mid - 1

            window = remaining[:fit]
            # Prefer newline, then space, within the fitting window
            split_at = window.rfind("\n")
            if split_at <= 0:
                split_at = window.rfind(" ")
            if split_at <= 0:
                split_at = fit

            # Never cut a link where a clean break was available. A whitespace
            # boundary can't land inside a link (links carry no whitespace), so this
            # only ever fires on the hard-split fallback above -- text with no break
            # opportunity before the link, such as CJK or a punctuation-joined
            # "...40mph|https://...". Retreating to where the link starts sends it
            # whole in the next chunk. A link too long for a chunk of its own is
            # still cut; nothing can be done about that within a fixed frame.
            link_span = CommandManager._link_span_straddling(remaining, split_at)
            if link_span is not None and link_span[0] > 0:
                split_at = link_span[0]

            chunk = remaining[:split_at].rstrip("\n ")
            if not chunk:
                # Hard split — still codepoint-safe via fit
                chunk = remaining[:fit]
                split_at = fit
            chunks.append(chunk)
            remaining = remaining[split_at:].lstrip("\n ")
        return chunks if chunks else [""]

    @staticmethod
    def part_suffix(index: int, total: int) -> str:
        """The ordering marker appended to part *index* of *total*, e.g. ``" (1/2)"``."""
        return f" ({index}/{total})"

    @classmethod
    def split_text_into_numbered_utf8_chunks(cls, text: str, max_bytes: int) -> list[str]:
        """Split *text* to *max_bytes* per part, tagging each part ``" (i/n)"``.

        Mesh messages can arrive out of order, and a reader has no other way to
        tell a continuation from a standalone post, so a multi-part split carries
        its ordering inline.

        The suffix comes out of the same byte budget as the body. Reserving room
        for it can itself force one more part, and crossing ten parts widens the
        suffix again, so the reservation is iterated until it covers the count it
        produced. Text that fits in a single part is returned unsuffixed.
        """
        if max_bytes < 1:
            max_bytes = 1
        if len(text.encode("utf-8")) <= max_bytes:
            return [text]

        chunks = cls.split_text_into_utf8_chunks(text, max_bytes)
        reserve = 0
        # The part count only grows as the reserve eats into the budget, and the
        # reserve only grows with that count's digits, so this settles in a pass or
        # two; the bound is here so a pathological budget cannot spin.
        for _ in range(8):
            # Widest suffix any part can carry: index <= total, so total/total wins.
            needed = len(cls.part_suffix(len(chunks), len(chunks)))
            if needed <= reserve:
                break
            reserve = needed
            chunks = cls.split_text_into_utf8_chunks(text, max(max_bytes - reserve, 1))

        total = len(chunks)
        if total == 1:
            return chunks
        return [f"{chunk}{cls.part_suffix(i, total)}" for i, chunk in enumerate(chunks, 1)]

    async def send_response_chunked(
        self, message: MeshMessage, chunks: list[str], *, skip_user_rate_limit_first: bool = True
    ) -> bool:
        """Send multiple response messages (channel or DM) with rate-limit spacing.

        For channel: delegates to send_channel_messages_chunked. For DM: loops
        with wait_for_tx + sleep between chunks and send_dm per chunk. First chunk
        may count against user rate limit depending on skip_user_rate_limit_first;
        subsequent chunks always skip user rate limit.

        Args:
            message: The original message being responded to.
            chunks: List of message strings to send in order.
            skip_user_rate_limit_first: If True, skip user rate limit for first chunk too (default).

        Returns:
            bool: True if all chunks were sent successfully, False on first failure.
        """
        if not chunks:
            return True

        # Render-only invocation: collect the chunks and transmit nothing. Without
        # this a chunked command would put its output on the air while being
        # "rendered" for a scheduled message.
        if getattr(message, 'capture_sink', None) is not None:
            message.capture_sink.extend(chunk for chunk in chunks if chunk)
            return True

        rate_limit_key = self.get_rate_limit_key(message)
        if message.is_dm:
            sleep_time = self._chunk_spacing_seconds()
            for i, chunk in enumerate(chunks):
                if i > 0:
                    await self.bot.bot_tx_rate_limiter.wait_for_tx()
                    await asyncio.sleep(sleep_time)
                skip = skip_user_rate_limit_first if i == 0 else True
                success = await self.send_dm(
                    message.sender_pubkey or message.sender_id or "",
                    chunk,
                    skip_user_rate_limit=skip,
                    rate_limit_key=rate_limit_key,
                )
                if not success:
                    self.logger.warning(
                        "Chunked DM send failed at chunk %d of %d to %s",
                        i + 1, len(chunks), message.sender_id,
                    )
                    return False
            return True
        return await self.send_channel_messages_chunked(
            message.channel or "",
            chunks,
            skip_user_rate_limit=skip_user_rate_limit_first,
            rate_limit_key=rate_limit_key,
            scope=getattr(message, 'reply_scope', None),
        )

    def resolve_command_by_trigger(self, trigger: str):
        """Find the command a trigger word would invoke, or None.

        Matches the command's registered name first, then its keywords, so
        ``wx`` and ``weather`` both resolve to the same command.
        """
        wanted = (trigger or "").strip().lower()
        if not wanted:
            return None
        for command_name, command in self.commands.items():
            if wanted == command_name.lower():
                return command
            keywords = getattr(command, 'keywords', None) or []
            if wanted in [str(k).lower() for k in keywords]:
                return command
        return None

    async def render_command_output(
        self,
        spec: str,
        *,
        channel: str | None = None,
        timeout: float = 30.0,
    ) -> str | None:
        """Run a command for its reply text without transmitting it.

        Used by ``{cmd:...}`` placeholders in scheduled messages, so an operator can
        broadcast the output of any command on a cron schedule instead of each service
        growing its own schedule parser.

        Args:
            spec: Full invocation as an operator would type it, e.g. ``wx Seattle``.
            channel: Channel the rendered text is destined for, so channel-scoped
                behavior in the command sees the right context.
            timeout: Seconds to wait before abandoning the render.

        Returns:
            The reply text, or None when the command is unknown, disabled, admin-only,
            not renderable, times out, or produces nothing.
        """
        spec = (spec or "").strip()
        if not spec:
            return None

        trigger = spec.split()[0]
        command = self.resolve_command_by_trigger(trigger)
        if command is None:
            self.logger.warning("Scheduled {cmd:...} placeholder: unknown command %r", trigger)
            return None

        command_name = getattr(command, 'name', trigger)
        # Opt-in, not a denylist. Capture only intercepts send_response and
        # send_response_chunked, so a command that transmits by other means (advert),
        # posts its own messages (announcements), or is DM-only (schedule) would spend
        # airtime or leak configuration if rendered. Anything not explicitly marked
        # render_safe is refused, so a new command is never renderable by accident.
        if not getattr(command, 'render_safe', False):
            self.logger.warning(
                "Scheduled {cmd:...} placeholder: %r is not marked render_safe, so it "
                "cannot be run for its text alone", command_name,
            )
            return None

        section = command._derive_config_section_name()
        if not command.get_config_value(section, 'enabled', fallback=True, value_type='bool'):
            self.logger.warning(
                "Scheduled {cmd:...} placeholder: %r is disabled in config", command_name
            )
            return None

        if command.requires_admin_access():
            self.logger.warning(
                "Scheduled {cmd:...} placeholder: refusing to run admin command %r",
                command_name,
            )
            return None

        # The command's own cooldown still governs it. A schedule is not a licence to
        # run something more often than the operator configured it to run.
        allowed, remaining = command.check_cooldown()
        if not allowed:
            self.logger.warning(
                "Scheduled {cmd:...} placeholder: %r is on cooldown for another %.0fs; skipped",
                command_name, remaining,
            )
            return None
        # Recorded before execution, matching execute_commands, so a slow or failing
        # render cannot be retried straight past the cooldown.
        command.record_execution()

        sink: list[str] = []
        synthetic = MeshMessage(
            content=spec,
            sender_id=None,
            channel=channel,
            is_dm=False,
            timestamp=int(time.time()),
            capture_sink=sink,
        )

        try:
            await asyncio.wait_for(command.execute(synthetic), timeout=timeout)
        except asyncio.TimeoutError:
            self.logger.warning(
                "Scheduled {cmd:...} placeholder: %r timed out after %ss", command_name, timeout
            )
            return None
        except Exception as e:
            self.logger.warning(
                "Scheduled {cmd:...} placeholder: %r failed: %s: %s",
                command_name, type(e).__name__, e,
            )
            return None

        if not sink:
            self.logger.warning(
                "Scheduled {cmd:...} placeholder: %r produced no output", command_name
            )
            return None
        return "\n".join(part for part in sink if part)

    async def execute_commands(self, message):
        """Execute command objects that handle their own responses.

        Identifies and executes commands that were not handled by simple keyword
        matching, managing permissions, internet checks, and error handling.

        Args:
            message: The message triggering the command execution.
        """
        if getattr(message, 'prefix_normalized', False):
            content = message.content.strip().lower()
        else:
            normalized = self.normalize_command_content(message.content)
            if normalized is None:
                return
            content = normalized.lower()
            message.content = normalized
            message.content_lower = content
            message.prefix_normalized = True

        # Check each command to see if it should execute
        for command_name, command in self.commands.items():
            # Skip commands not allowed in this channel (silent - no stats, no error)
            # This mirrors the check_keywords() path which calls can_execute() before matching.
            # Messages may reach execute_commands() via a per-command channel override (e.g.
            # greeter allowing Public) even when other commands aren't configured for that channel.
            if not command.is_channel_allowed(message):
                continue

            if command.should_execute(message):
                # Only execute commands that don't have a response format (they handle their own responses)
                response_format = command.get_response_format()
                if response_format is not None:
                    # This command was already handled by keyword matching
                    continue

                # Check if we should queue instead of reject (for global cooldowns near expiring)
                should_queue, remaining = self._should_queue_command(command, message)
                if should_queue and self._queue_command(command, message, remaining):
                    # Successfully queued - silently return (no message sent)
                    # Still record in stats as attempted
                    self.record_command_stat(message, command_name, False)
                    return
                    # Queue failed (user already has queued command) - fall through to normal rejection

                # Check if command can execute (cooldown, DM requirements, etc.)
                if not command.can_execute_now(message):
                    response_sent = False
                    # For DM-only commands in public channels, only show error if channel is allowed
                    # (i.e., channel is in monitor_channels or command's allowed_channels)
                    # This prevents prompting users in channels where the command shouldn't work at all
                    if command.requires_dm and not message.is_dm:
                        # Only prompt if channel is allowed (configured channels)
                        if command.is_channel_allowed(message):
                            error_msg = command.translate('errors.dm_only', command=command_name)
                            await self.send_response(message, error_msg)
                            response_sent = True
                        # Otherwise, silently ignore (channel not configured for this command)
                    elif command.requires_admin_access() and command.admin_access_denied(message):
                        error_msg = command.translate('errors.access_denied', command=command_name)
                        await self.send_response(message, error_msg)
                        response_sent = True
                    elif hasattr(command, 'get_remaining_cooldown') and callable(command.get_remaining_cooldown):
                        remaining = _call_with_optional_user_id(
                            command.get_remaining_cooldown, message.sender_id
                        )
                        if remaining > 0:
                            error_msg = command.translate('errors.cooldown', command=command_name, seconds=remaining)
                            await self.send_response(message, error_msg)
                            response_sent = True

                    # Soft rejection (e.g. enabled=false): do not claim the keyword.
                    # Matches check_keywords(), which continues so another command's
                    # alias can handle the same trigger (e.g. test aliases=path with
                    # Path_Command disabled).
                    if not response_sent:
                        self.logger.debug(
                            f"Command '{command_name}' matched but cannot execute; trying next"
                        )
                        continue

                    # Record command execution in stats database (hard rejection with user feedback)
                    self.record_command_stat(message, command_name, response_sent)

                    return

                self.logger.info(f"Command '{command_name}' matched, executing")

                # Check network connectivity for commands that require internet
                if command.requires_internet:
                    has_internet = await self._check_internet_cached_async()
                    if not has_internet:
                        self.logger.warning(f"Command '{command_name}' requires internet but network is unavailable")
                        # Try to get translated error message, fallback to default
                        error_msg = command.translate('errors.no_internet', command=command_name)
                        # If translation returns the key itself (translation not found), use fallback
                        if error_msg == 'errors.no_internet':
                            error_msg = f"{command_name} unavailable: No internet connection available"
                        await self.send_response(message, error_msg)

                        # Record command execution in stats database (error response was sent)
                        self.record_command_stat(message, command_name, True)
                        return

                try:
                    # Record execution time for cooldown tracking
                    if hasattr(command, '_record_execution') and callable(command._record_execution):
                        _call_with_optional_user_id(command._record_execution, message.sender_id)

                    # Execute the command
                    success = await command.execute(message)

                    # Small delay to ensure send_response has completed
                    await asyncio.sleep(0.1)

                    # Determine if a response was sent by checking response tracking
                    response_sent = False
                    response = None
                    if hasattr(command, 'last_response') and command.last_response:
                        response = command.last_response
                        response_sent = True
                    elif hasattr(self, '_last_response') and self._last_response:
                        response = self._last_response
                        response_sent = True

                    # Record command execution in stats database
                    self.record_command_stat(message, command_name, response_sent)

                    # Capture command data for web viewer
                    if viewer := self._viewer_bridge():
                        try:
                            # Use the response we found, or default
                            if response is None:
                                response = "Command executed"

                            # Generate command_id for repeat tracking
                            command_id = f"{command_name}_{message.sender_id}_{int(time.time())}"

                            # Try to find matching transmission by content and timestamp
                            if (hasattr(self.bot, 'transmission_tracker') and
                                self.bot.transmission_tracker and
                                response):
                                # Search for recent transmission with matching content
                                current_time = time.time()
                                matched = False
                                for timestamp_key in range(int(current_time - 10), int(current_time + 1)):
                                    if timestamp_key in self.bot.transmission_tracker.pending_transmissions:
                                        for record in self.bot.transmission_tracker.pending_transmissions[timestamp_key]:
                                            # Match by exact content and recent timestamp to avoid false positives
                                            # Using substring matching (e.g., "ok" in "outlook") would cause incorrect correlations
                                            if record.content == response and \
                                               abs(record.timestamp - current_time) < 10:
                                                record.command_id = command_id
                                                self.logger.debug(f"Linked command {command_id} to transmission: {record.message_type} to {record.target}")
                                                matched = True
                                                break
                                        if matched:
                                            break

                                # Also check confirmed transmissions
                                if not matched:
                                    for _packet_hash, record in self.bot.transmission_tracker.confirmed_transmissions.items():
                                        # Match by exact content and recent timestamp to avoid false positives
                                        if record.content == response and \
                                           abs(record.timestamp - current_time) < 10:
                                            record.command_id = command_id
                                            self.logger.debug(f"Linked command {command_id} to confirmed transmission: {record.message_type} to {record.target}")
                                            break

                            viewer.capture_command(
                                message, command_name, response, success if success is not None else True, command_id
                            )
                        except Exception as e:
                            self.logger.debug(f"Failed to capture command data for web viewer: {e}")

                except Exception as e:
                    # exception() carries the traceback into the log; the reply below stays
                    # str(e) so no filesystem path or extra airtime goes out over the mesh.
                    self.logger.exception(f"Error executing command '{command_name}': {e}")
                    # Send error message to user
                    error_msg = command.translate('errors.execution_error', command=command_name, error=str(e))
                    await self.send_response(message, error_msg)

                    # Record command execution in stats database (error response was sent)
                    self.record_command_stat(message, command_name, True)  # Error message counts as response

                    # Capture failed command for web viewer
                    if viewer := self._viewer_bridge():
                        try:
                            command_id = f"{command_name}_{message.sender_id}_{int(time.time())}"
                            viewer.capture_command(
                                message, command_name, f"Error: {e}", False, command_id
                            )
                        except Exception as capture_error:
                            self.logger.debug(f"Failed to capture failed command data: {capture_error}")
                return

    def _check_internet_cached(self) -> bool:
        """Check internet connectivity with caching to avoid checking on every command.

        Uses synchronous check for keyword matching. Note: This is a synchronous
        method, but the cache itself is thread-safe.

        Returns:
            bool: True if internet is available, False otherwise.
        """
        current_time = time.time()

        # Check if we have a valid cached result (no lock needed for read-only check)
        if self._internet_cache.is_valid(self._internet_cache_duration):
            return self._internet_cache.has_internet

        # Cache expired or doesn't exist - perform actual check
        from .utils import check_internet_connectivity
        has_internet = check_internet_connectivity()

        # Update cache (synchronous update, but cache structure is thread-safe)
        self._internet_cache.has_internet = has_internet
        self._internet_cache.timestamp = current_time

        return has_internet

    async def _check_internet_cached_async(self) -> bool:
        """Check internet connectivity with caching to avoid checking on every command.

        Uses async check for command execution. Thread-safe with asyncio.Lock
        to prevent race conditions.

        Returns:
            bool: True if internet is available, False otherwise.
        """
        # Use lock to prevent race conditions when checking/updating cache
        async with self._internet_cache._get_lock():
            current_time = time.time()

            # Check if we have a valid cached result
            if self._internet_cache.is_valid(self._internet_cache_duration):
                return self._internet_cache.has_internet

            # Cache expired or doesn't exist - perform actual check
            has_internet = await check_internet_connectivity_async()

            # Update cache
            self._internet_cache.has_internet = has_internet
            self._internet_cache.timestamp = current_time

            return has_internet

    def get_plugin_by_keyword(self, keyword: str) -> BaseCommand | None:
        """Get a plugin by keyword"""
        return self.plugin_loader.get_plugin_by_keyword(keyword)

    def get_plugin_by_name(self, name: str) -> BaseCommand | None:
        """Get a plugin by name"""
        return self.plugin_loader.get_plugin_by_name(name)

    def reload_plugin(self, plugin_name: str) -> bool:
        """Reload a specific plugin"""
        return self.plugin_loader.reload_plugin(plugin_name)

    def get_plugin_metadata(self, plugin_name: str | None = None) -> dict[str, Any]:
        """Get plugin metadata"""
        return self.plugin_loader.get_plugin_metadata(plugin_name)

    def get_available_commands_list(self) -> str:
        """Get a formatted list of available commands"""
        commands_list = ""

        # Group commands by category
        basic_commands = ['test', 'ping', 'help', 'cmd']
        custom_syntax = ['t_phrase']  # Use the actual command key
        special_commands = ['advert']
        weather_commands = ['wx', 'aqi']
        solar_commands = ['sun', 'moon', 'solar', 'hfcond', 'satpass']
        sports_commands = ['sports']

        commands_list += "**Basic Commands:**\n"
        for cmd in basic_commands:
            if cmd in self.commands:
                help_text = self.commands[cmd].get_help_text()
                commands_list += f"• `{cmd}` - {help_text}\n"

        commands_list += "\n**Custom Syntax:**\n"
        for cmd in custom_syntax:
            if cmd in self.commands:
                help_text = self.commands[cmd].get_help_text()
                # Add user-friendly aliases
                if cmd == 't_phrase':
                    commands_list += f"• `t phrase` - {help_text}\n"
                else:
                    commands_list += f"• `{cmd}` - {help_text}\n"

        commands_list += "\n**Special Commands:**\n"
        for cmd in special_commands:
            if cmd in self.commands:
                help_text = self.commands[cmd].get_help_text()
                commands_list += f"• `{cmd}` - {help_text}\n"

        commands_list += "\n**Weather Commands:**\n"
        for cmd in weather_commands:
            if cmd in self.commands:
                help_text = self.commands[cmd].get_help_text()
                commands_list += f"• `{cmd}` - {help_text}\n"

        commands_list += "\n**Solar Commands:**\n"
        for cmd in solar_commands:
            if cmd in self.commands:
                help_text = self.commands[cmd].get_help_text()
                commands_list += f"• `{cmd}` - {help_text}\n"

        commands_list += "\n**Sports Commands:**\n"
        for cmd in sports_commands:
            if cmd in self.commands:
                help_text = self.commands[cmd].get_help_text()
                commands_list += f"• `{cmd}` - {help_text}\n"

        return commands_list

