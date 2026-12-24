#!/usr/bin/env python3
"""
Base command class for all MeshCore Bot commands
Provides common functionality and interface for command implementations
"""

import inspect
import re
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from typing import Any, Optional

from ..command_prefix import (
    DECORATIVE_PREFIX_CHARS,
    find_matching_prefix,
    load_command_prefix_settings,
    normalize_command_content,
)
from ..config_schema import LEGACY_ENABLED_ALIASES
from ..models import (
    CHANNEL_REGIONAL_FLOOD_SCOPE_BODY_OVERHEAD,
    DM_BODY_LIMIT,
    MeshMessage,
    channel_body_limit,
    self_info_name,
)
from ..security_utils import validate_pubkey_format
from ..utils import (
    format_elapsed_display,
    get_config_timezone,
    get_packet_hash_placeholder,
    message_hop_count,
)

# Task-local override for the active translator.  When set (via
# ``BaseCommand.respond_in_sender_language``), ``translate`` / ``translate_get_value``
# render against this translator instead of the bot default.  A ContextVar keeps
# the override isolated to the current asyncio task, so concurrent commands can
# each answer in a different language without interfering with one another.
_response_translator: ContextVar[Optional[Any]] = ContextVar(
    "meshcore_response_translator", default=None
)


# get_config_value value types: the typed getters, plus 'str' and 'list'
_CONFIG_TYPED_GETTERS = {'bool': 'getboolean', 'int': 'getint', 'float': 'getfloat'}
_CONFIG_VALUE_TYPES = frozenset({'str', 'list', *_CONFIG_TYPED_GETTERS})


def _defined_by_bundled_class(command: Any, method: Any) -> bool:
    """Whether ``method`` is a plain bound method from a class defined under ``modules.``.

    Looks for the function itself in the ``__dict__`` of a bundled class in
    the command's MRO (so a local class that reuses a bundled function still
    counts), rather than trusting the function's own ``__module__``, which
    ``functools.wraps`` copies.
    """
    func = getattr(method, "__func__", None)
    if func is None or getattr(method, "__self__", None) is not command:
        return False
    for klass in type(command).__mro__:
        module = klass.__dict__.get("__module__")
        if (
            klass.__dict__.get("get_help_text") is func
            and isinstance(module, str)
            and module.startswith("modules.")
        ):
            return True
    return False


def _accepts_message(method: Any, message: Any) -> bool:
    """Whether ``method(message)`` binds, per its own signature (False when that can't be read).

    ``follow_wrapped=False``: a functools.wraps-decorated override reports the
    wrapped function's signature otherwise, not its own.
    """
    try:
        inspect.signature(method, follow_wrapped=False).bind(message)
    except (TypeError, ValueError):
        return False
    return True


def help_text_for(command: Any, message: Any) -> str:
    """``command.get_help_text(message)``, retrying without the message for local plugins.

    Every bundled command's get_help_text takes the message, so when the
    method comes from a class under ``modules.`` and its signature accepts the
    message, it is called once and an error from its body propagates. Anything
    else keeps the old contract, where a TypeError from the message call is
    retried without the message: local plugins and overrides, operator-installed
    commands inside modules/commands written as ``get_help_text(self)``, and
    any other callable.
    """
    get_help_text = command.get_help_text
    if _defined_by_bundled_class(command, get_help_text) and _accepts_message(get_help_text, message):
        return get_help_text(message)
    try:
        return get_help_text(message)
    except TypeError:
        # Read the attribute again, as the old inline retry did.
        return command.get_help_text()


class BaseCommand(ABC):
    """Base class for all bot commands - Plugin Interface.

    This class defines the interface that all commands must implement. It provides
    common functionality for configuration loading, localization, permission checking,
    rate limiting, and message response handling.
    """

    # Plugin metadata - to be overridden by subclasses
    name: str = ""
    keywords: list[str] = []  # All trigger words for this command (including name and aliases)
    description: str = ""
    requires_dm: bool = False
    requires_internet: bool = False  # Set to True if command needs internet access
    cooldown_seconds: int = 0

    # Whether this command may be run by CommandManager.render_command_output for a
    # {cmd:...} placeholder in a scheduled message. Opt-in, because rendering is only
    # airtime-free for commands whose entire output goes through send_response /
    # send_response_chunked. A command that transmits directly (advert), posts its own
    # messages (announcements), changes device or bot state, or is restricted to DMs
    # (schedule leaks configuration if broadcast) must stay False. A denylist cannot be
    # safe here: a new command defaults to not renderable rather than to transmitting.
    render_safe: bool = False
    category: str = "general"

    # Name of the instance attribute holding this command's own enable switch
    # (usually read from ``[<Section>] enabled`` in ``__init__``). can_execute
    # refuses while it is false, before any other check. None: no switch, or the
    # command checks it itself.
    enabled_attr: Optional[str] = None

    # Commands that are always admin-only, whatever [Admin_ACL] admin_commands
    # lists. requires_admin_access() is still the method callers ask.
    admin_only: bool = False

    # The [Keywords] option whose value, when set, is this command's response
    # format (quotes stripped). None: get_response_format() returns None unless
    # the command overrides it.
    keywords_format_key: Optional[str] = None

    # Whether can_execute honors skip_channel_check. Commands whose own override
    # used to drop the argument (it called super().can_execute(message)) set this
    # to False so they keep enforcing their channel list even when a delegating
    # caller asks to skip it. Fixing that is a behavior change, kept separate.
    honors_skip_channel_check: bool = True

    # Documentation fields - to be overridden by subclasses for website generation
    short_description: str = ""  # Brief description for website (without usage syntax)
    usage: str = ""  # Usage syntax, e.g., "wx <zipcode|city> [tomorrow|7d|hourly|alerts]"
    examples: list[str] = []  # Example commands, e.g., ["wx 98101", "wx seattle tomorrow"]
    parameters: list[dict[str, str]] = []  # Parameter definitions, e.g., [{"name": "location", "description": "US zip code or city name"}]

    # Optional machine-readable description of this command's configurable
    # settings, used by the web viewer to render typed widgets and validate
    # input.  See modules/settings_schema.py for the field format.  Plugins that
    # leave this empty get a generic enable-toggle + raw key/value editor.
    settings_schema: list[dict[str, Any]] = []

    def __init__(self, bot: Any) -> None:
        self.bot = bot
        self.logger = bot.logger
        self._last_execution_time: float = 0.0
        # The admin ACL verdict from the last can_execute() call and the message
        # it was for, so the command manager can choose its rejection reply
        # without running (and logging) the check a second time.
        self._last_admin_verdict: tuple[MeshMessage, bool] | None = None

        # Per-user cooldown tracking (for commands that need per-user rate limiting)
        self._user_cooldowns: dict[str, float] = {}

        # Load allowed channels from config (standardized channel override)
        self.allowed_channels = self._load_allowed_channels()

        # Cache command prefix settings before aliases (alias normalization uses prefixes)
        self._command_prefixes, self._require_command_prefix = load_command_prefix_settings(
            self.bot.config
        )
        self._command_prefix = (
            self._command_prefixes[0] if self._command_prefixes else ''
        )

        # Load aliases from this command's config section and extend keywords
        self._load_aliases_from_config()

        # Load translated keywords after initialization
        self._load_translated_keywords()

    @property
    def response_translator(self) -> Any:
        """The translator for the reply being built, or the bot default.

        ``respond_in_sender_language`` binds a per-message translator for the
        duration of one reply, so helpers that format part of a response need
        this rather than ``bot.translator`` — otherwise one line of a reply
        comes back in the sender's language and the next in the bot's default.

        Returns:
            Any: Translator object, or None when the bot has none.
        """
        return _response_translator.get() or getattr(self.bot, 'translator', None)

    def translate(self, key: str, **kwargs: Any) -> str:
        """Translate a key using the bot's translator.

        Args:
            key: Dot-separated key path (e.g., 'commands.wx.usage').
            **kwargs: Formatting parameters for string.format().

        Returns:
            str: Translated string, or key if translation not found.
        """
        translator = self.response_translator
        if translator is not None:
            return translator.translate(key, **kwargs)
        # Fallback if translator not available
        return key

    def translate_get_value(self, key: str) -> Any:
        """Get a raw value from translations (can be string, list, dict, etc.).

        Args:
            key: Dot-separated key path (e.g., 'commands.hacker.sudo_errors').

        Returns:
            Any: The value at the key path, or None if not found.
        """
        translator = self.response_translator
        if translator is not None:
            return translator.get_value(key)
        return None

    def translated_or(self, key: str, fallback: Any, kind: type = list) -> Any:
        """The translation at ``key`` when it is a non-empty ``kind``, else ``fallback``.

        For list/dict-valued catalog entries (greetings, facts) whose command
        also carries built-in defaults for catalogs that leave the key out or
        empty.
        """
        value = self.translate_get_value(key)
        if value and isinstance(value, kind):
            return value
        return fallback

    def detect_response_language(self, message: MeshMessage) -> Optional[str]:
        """Detect the language to answer ``message`` in, or None to keep default.

        Gated by ``[Localization] auto_detect_language`` (off by default).  Only
        languages with a translation file on disk are considered, and None is
        returned when detection matches the bot's current default (no switch
        needed) or when the feature is disabled / unavailable.

        Args:
            message: The incoming message to classify.

        Returns:
            A language code to switch to, or None to use the default translator.
        """
        try:
            if not self.bot.config.getboolean(
                'Localization', 'auto_detect_language', fallback=False
            ):
                return None
        except (ValueError, AttributeError):
            return None

        if not getattr(message, 'content', None):
            return None

        get_translator = getattr(self.bot, 'get_translator', None)
        available = getattr(self.bot, 'available_languages', None)
        if get_translator is None or available is None:
            return None  # bot without caching support (e.g. dummy translator)

        current = str(
            getattr(self.bot.translator, 'base_language', None)
            or getattr(self.bot.translator, 'language', 'en')
            or 'en'
        )
        try:
            from ..lang_detector import detect_language
            text = self._strip_mentions(message.content)
            detected = detect_language(
                text, supported=available(), fallback=current
            )
        except Exception as e:  # pragma: no cover - detection must never break a reply
            self.logger.debug(f"Language detection failed: {e}")
            return None

        return detected if detected != current else None

    @contextmanager
    def respond_in_sender_language(self, message: MeshMessage) -> Iterator[None]:
        """Context manager that renders ``translate`` calls in the sender's language.

        Detects the message language and, if it differs from the default and has
        translations available, binds a task-local translator for the duration of
        the block.  Build the full response string inside the ``with`` block;
        network I/O (``send_response``) can happen after it.

        Example:
            with self.respond_in_sender_language(message):
                response = self.translate('commands.hello.response_format')
            return await self.send_response(message, response)
        """
        lang = self.detect_response_language(message)
        token = None
        if lang:
            translator = self.bot.get_translator(lang)
            if translator is not None:
                token = _response_translator.set(translator)
        try:
            yield
        finally:
            if token is not None:
                _response_translator.reset(token)

    def get_config_value(self, section: str, key: str, fallback: Any = None, value_type: str = 'str') -> Any:
        """Get config value with backward compatibility for section name changes.

        For command configs, checks both old format (e.g., 'Hacker') and new format (e.g., 'Hacker_Command').
        This allows smooth migration from old config format to new standardized format.

        Args:
            section: Config section name (new format preferred).
            key: Config key name.
            fallback: Default value if not found.
            value_type: Type of value ('str', 'bool', 'int', 'float', 'list').

        Returns:
            Any: Config value of appropriate type, or fallback if not found.
        """
        # Map of old section names to new standardized names
        section_migration = {
            'Hacker': 'Hacker_Command',
            'Sports': 'Sports_Command',
            'Stats': 'Stats_Command',
            'Weather': 'Wx_Command',  # wx command reads from [Wx_Command]; [Weather] is legacy
        }
        # Legacy [Jokes] -> [Joke_Command] / [DadJoke_Command]: (requested_section, key) -> legacy section
        legacy_section_fallback = {
            ('Joke_Command', 'joke_enabled'): 'Jokes',
            ('Joke_Command', 'seasonal_jokes'): 'Jokes',
            ('Joke_Command', 'long_jokes'): 'Jokes',
            ('DadJoke_Command', 'dadjoke_enabled'): 'Jokes',
            ('DadJoke_Command', 'long_jokes'): 'Jokes',
        }

        # Determine old and new section names
        new_section = section
        old_section = None
        for old, new in section_migration.items():
            if new == section:
                old_section = old
                break

        # Try new section first, then old section for backward compatibility, then legacy (e.g. Jokes)
        sections_to_try = [new_section]
        if old_section:
            sections_to_try.append(old_section)
        legacy_sec = legacy_section_fallback.get((section, key))
        if legacy_sec and legacy_sec not in sections_to_try:
            sections_to_try.append(legacy_sec)

        for sec in sections_to_try:
            if self.bot.config.has_section(sec):
                try:
                    if not self.bot.config.has_option(sec, key):
                        continue

                    if value_type not in _CONFIG_VALUE_TYPES:
                        self.logger.warning(f"Unknown value_type '{value_type}' for {sec}.{key}, returning as string")
                    value = self._read_typed_option(sec, key, value_type, fallback)

                    # Log migration notice on first use of old/legacy section
                    if sec == old_section:
                        self.logger.info(f"Config migration: Using old section '[{old_section}]' for '{key}'. "
                                       f"Please update to '[{new_section}]' in config.ini")
                    elif legacy_sec and sec == legacy_sec:
                        self.logger.info(f"Config migration: Using old section '[{legacy_sec}]' for '{key}'. "
                                       f"Please update to '[{new_section}]' in config.ini")
                    return value
                except (ValueError, TypeError) as e:
                    self.logger.debug(f"Config conversion error for {sec}.{key}: {e}")
                    continue
                except Exception as e:
                    self.logger.debug(f"Error reading config {sec}.{key}: {e}")
                    continue

        # Try legacy enabled aliases (e.g. [Jokes] joke_enabled when requesting
        # Joke_Command enabled); shared map in modules/config_schema.py.
        aliases = LEGACY_ENABLED_ALIASES.get(section, ()) if key == 'enabled' else ()
        if aliases:
            for legacy_sec, legacy_key in aliases:
                if self.bot.config.has_section(legacy_sec) and self.bot.config.has_option(legacy_sec, legacy_key):
                    try:
                        return self._read_typed_option(legacy_sec, legacy_key, value_type, fallback)
                    except (ValueError, TypeError) as e:
                        self.logger.debug(f"Config conversion error for {legacy_sec}.{legacy_key}: {e}")

        return fallback

    @abstractmethod
    async def execute(self, message: MeshMessage) -> bool:
        """Execute the command with the given message.

        Args:
            message: The message that triggered the command.

        Returns:
            bool: True if execution was successful, False otherwise.
        """
        pass

    def _read_typed_option(self, section: str, key: str, value_type: str, fallback: Any) -> Any:
        """Read one existing option as ``bool``/``int``/``float``, a comma ``list``, or a string."""
        getter = _CONFIG_TYPED_GETTERS.get(value_type)
        if getter is not None:
            return getattr(self.bot.config, getter)(section, key, fallback=fallback)
        raw_value = self.bot.config.get(section, key)
        if value_type == 'list':
            return [item.strip() for item in raw_value.split(',') if item.strip()]
        return raw_value

    def _is_command_listed(self, cmd_name: str, cmd_instance: Any, message: Optional[MeshMessage]) -> bool:
        """Whether another command belongs in a help/cmd listing: invocable, enabled, allowed in this channel."""
        # Commands without keywords (e.g. greeter) run on their own; nobody can send them.
        if not getattr(cmd_instance, 'keywords', None):
            return False
        # Opt-in commands (settings_enabled_default = False) are off when the key is absent.
        if not cmd_instance.get_config_value(
            cmd_instance._derive_config_section_name(),
            'enabled',
            fallback=getattr(cmd_instance, 'settings_enabled_default', True),
            value_type='bool',
        ):
            return False
        return self._is_command_valid_for_channel(cmd_name, cmd_instance, message)

    def _format_commands_list_to_length(self, command_names: list, max_length: Optional[int] = None) -> str:
        """Comma-separated names; past ``max_length``, as many as fit together with a " (N more)" count."""
        full = ', '.join(command_names)
        if not max_length or max_length <= 0 or len(full) <= max_length:
            return full
        for kept in range(len(command_names) - 1, 0, -1):
            text = f"{', '.join(command_names[:kept])} ({len(command_names) - kept} more)"
            if len(text) <= max_length:
                return text
        return ''

    def _is_command_valid_for_channel(self, cmd_name: str, cmd_instance: Any, message: Optional[MeshMessage]) -> bool:
        """Whether another command may be offered in ``message``'s channel (for help/cmd listings)."""
        if message is None:
            return True
        if hasattr(cmd_instance, 'is_channel_allowed') and callable(cmd_instance.is_channel_allowed):
            if not cmd_instance.is_channel_allowed(message):
                return False
        if hasattr(self.bot.command_manager, '_is_channel_trigger_allowed'):
            if not self.bot.command_manager._is_channel_trigger_allowed(cmd_name, message):
                return False
        return True

    def get_help_text(self, message: MeshMessage | None = None) -> str:
        """Get help text for this command.

        Returns:
            str: The help text (description) for this command.
        """
        return self.description or "No help available for this command."

    def get_usage_info(self) -> dict[str, Any]:
        """Get structured usage information including sub-commands and options.

        Uses class attributes as defaults, with translation overrides for i18n support.

        Returns:
            Dict with keys:
                - 'description': Main command description (for help text)
                - 'short_description': Brief description for website (without usage syntax)
                - 'usage': Usage syntax string (e.g., "wx <zipcode|city> [option]")
                - 'subcommands': List of dicts with 'name' and 'description'
                - 'examples': List of example strings
                - 'parameters': List of dicts with 'name' and 'description'
        """
        # Start with class attribute defaults
        usage_info = {
            'description': self.description or "No description available",
            'short_description': self.short_description or "",
            'usage': self.usage or "",
            'subcommands': [],
            'examples': list(self.examples) if self.examples else [],
            'parameters': list(self.parameters) if self.parameters else []
        }

        # Try to get structured data from translations (i18n overrides)
        if hasattr(self.bot, 'translator'):
            try:
                # Get subcommands from translations
                subcommands_key = f"commands.{self.name}.subcommands"
                subcommands_data = self.translate_get_value(subcommands_key)
                if subcommands_data and isinstance(subcommands_data, list):
                    usage_info['subcommands'] = subcommands_data

                # Get examples from translations (override class attribute)
                examples_key = f"commands.{self.name}.examples"
                examples_data = self.translate_get_value(examples_key)
                if examples_data and isinstance(examples_data, list):
                    usage_info['examples'] = examples_data

                # Get usage from translations (override class attribute)
                usage_key = f"commands.{self.name}.usage_syntax"
                usage_data = self.translate_get_value(usage_key)
                if usage_data and isinstance(usage_data, str):
                    usage_info['usage'] = usage_data

                # Get parameters from translations (override class attribute)
                params_key = f"commands.{self.name}.parameters"
                params_data = self.translate_get_value(params_key)
                if params_data and isinstance(params_data, list):
                    usage_info['parameters'] = params_data
            except Exception as e:
                self.logger.debug(f"Could not load usage info from translations for {self.name}: {e}")

        return usage_info

    def _derive_config_section_name(self) -> str:
        """Derive config section name from command name.

        Handles camelCase names like "dadjoke" -> "DadJoke_Command"
        Regular names like "sports" -> "Sports_Command"

        Returns:
            str: The derived config section name.
        """
        # Special handling for camelCase names
        camel_case_map = {
            'dadjoke': 'DadJoke',
            'webviewer': 'WebViewer',
        }

        if self.name in camel_case_map:
            base_name = camel_case_map[self.name]
        else:
            # Use title() for regular names
            base_name = self.name.title()

        return f"{base_name}_Command"

    def get_queue_threshold_seconds(self) -> float:
        """Get threshold for queuing commands during global cooldown.

        Returns:
            float: Seconds remaining on cooldown below which commands should be queued.
        """
        section = self._derive_config_section_name()
        threshold = self.get_config_value(section, 'cooldown_queue_threshold_seconds',
                                         fallback=None, value_type='float')
        if threshold is None:
            # Fall back to global config
            threshold = self.bot.config.getfloat('Bot', 'cooldown_queue_threshold_seconds',
                                                fallback=5.0)
        return max(0.0, min(threshold, self.cooldown_seconds))

    def _load_allowed_channels(self) -> Optional[list[str]]:
        """Load allowed channels from config.

        Config format: [CommandName_Command]
        channels = channel1,channel2,channel3

        Returns:
            Optional[List[str]]:
                - None: Use global monitor_channels (default behavior)
                - Empty list []: Command disabled for all channels (only DMs)
                - List of channels: Command only works in these channels
        """
        # Derive section name from command name
        # Convert "sports" -> "Sports_Command", "greeter" -> "Greeter_Command", etc.
        # Handle camelCase names like "dadjoke" -> "DadJoke_Command"
        section_name = self._derive_config_section_name()

        # Try to get channels config
        channels_str = self.get_config_value(section_name, 'channels', fallback=None, value_type='str')

        if channels_str is None:
            return None  # Use global monitor_channels

        if channels_str.strip() == '':
            return []  # Disabled for all channels (DM only)

        # Parse comma-separated list
        channels = [ch.strip() for ch in channels_str.split(',') if ch.strip()]
        return channels if channels else None

    def _normalize_alias_from_config(self, alias: str) -> str:
        """Normalize a config ``aliases`` token to the stem used after message parsing.

        Config should list stems only; this also strips a duplicated
        ``[Bot] command_prefix`` or leading punctuation from legacy configs so
        values align with ``matches_keyword``.

        Args:
            alias: One alias token, already lowercased (may still contain separators).

        Returns:
            Normalized trigger stem, or empty string if nothing remains.
        """
        if not alias:
            return ''
        prefixes = self._command_prefixes

        # Legacy / mistaken leading punctuation (prefer stem-only in config)
        decorative = DECORATIVE_PREFIX_CHARS

        for _ in range(32):
            if not alias:
                break
            matched = find_matching_prefix(alias, prefixes) if prefixes else None
            if matched:
                alias = alias[len(matched):].strip()
                continue
            if not prefixes and alias and alias[0] in decorative:
                alias = alias[1:].strip()
                continue
            if prefixes and alias and alias[0] in decorative:
                alias = alias[1:].strip()
                continue
            break

        return alias.strip()

    def _load_aliases_from_config(self) -> None:
        """Load aliases from this command's own config section and extend keywords.

        Config format::

            [Wx_Command]
            aliases = weather, w

        Each alias is appended to ``self.keywords`` if not already present.
        """
        section_name = self._derive_config_section_name()
        aliases_str = self.get_config_value(section_name, 'aliases', fallback=None, value_type='str')
        if not aliases_str:
            return
        for alias in aliases_str.split(','):
            alias = self._normalize_alias_from_config(alias.strip().lower())
            if not alias:
                continue

            if alias and alias not in [k.lower() for k in self.keywords]:
                self.keywords = list(self.keywords)  # ensure instance-level list
                self.keywords.append(alias)
                self.logger.debug(f"Alias '{alias}' registered for command '{self.name}'")

    def is_channel_allowed(self, message: MeshMessage) -> bool:
        """Check if this command is allowed in the message's channel.

        Args:
            message: The message to check.

        Returns:
            bool:
                - True if DM and command allows DMs (unless requires_dm is False, but that's separate)
                - True if channel is in allowed_channels (or None for global)
                - False otherwise
        """
        # DMs are always allowed (unless requires_dm is False, but that's checked separately)
        if message.is_dm:
            return True

        if not message.channel:
            return False

        # Normalize channel name for comparison (case-insensitive, preserve # prefix)
        message_channel_normalized = message.channel.lower().strip()

        # If no channel override, use global monitor_channels
        if self.allowed_channels is None:
            monitor_normalized = {ch.lower().strip() for ch in self.bot.command_manager.monitor_channels}
            return message_channel_normalized in monitor_normalized

        # If empty list, command is disabled for channels (DM only)
        if self.allowed_channels == []:
            return False

        # Normalize allowed channels for comparison (case-insensitive, preserve # prefix)
        allowed_normalized = {ch.lower().strip() for ch in self.allowed_channels}

        # Check if channel matches allowed list
        return message_channel_normalized in allowed_normalized

    def can_execute(self, message: MeshMessage, skip_channel_check: bool = False) -> bool:
        """Check if this command can be executed with the given message.

        Checks channel permissions, DM requirements, cooldowns, and admin access.

        Args:
            message: The message to check execution for.
            skip_channel_check: If True, skip channel check (used when a parent
                command has already enforced its own channel override, e.g. wx delegating to gwx).

        Returns:
            bool: True if the command can be executed, False otherwise.
        """
        # The command's own enable switch, when it names one
        if self.enabled_attr is not None and not getattr(self, self.enabled_attr):
            return False

        if not self.honors_skip_channel_check:
            skip_channel_check = False

        # Check channel access (standardized channel override)
        if not skip_channel_check and not self.is_channel_allowed(message):
            return False

        # Check if command requires DM and message is not DM
        if self.requires_dm and not message.is_dm:
            return False

        # Check cooldown (per-user if message has sender_id, otherwise global)
        if self.cooldown_seconds > 0:
            can_execute, _ = self.check_cooldown(message.sender_id if message.sender_id else None)
            if not can_execute:
                return False

        # Check admin ACL if this command requires admin access
        if self.requires_admin_access():
            allowed = self._check_admin_access(message)
            self._last_admin_verdict = (message, allowed)
            return allowed
        return True

    def admin_access_denied(self, message: MeshMessage) -> bool:
        """Whether the admin ACL rejects this message's sender.

        Reuses the verdict can_execute() reached for the same message, so a
        denial is logged once. Falls back to a fresh check when can_execute()
        stopped earlier (cooldown, disabled) or a subclass skipped it.
        """
        verdict = getattr(self, "_last_admin_verdict", None)
        if verdict is not None and verdict[0] is message:
            return not verdict[1]
        return not self._check_admin_access(message)

    def get_metadata(self) -> dict[str, Any]:
        """Get plugin metadata for discovery and registration.

        Returns:
            Dict[str, Any]: A dictionary containing metadata about the command.
        """
        return {
            'name': self.name,
            'keywords': self.keywords,
            'description': self.description,
            'requires_dm': self.requires_dm,
            'requires_internet': self.requires_internet,
            'cooldown_seconds': self.cooldown_seconds,
            'category': self.category,
            'class_name': self.__class__.__name__,
            'module_name': self.__class__.__module__,
            'settings_schema': self.settings_schema,
            'has_schema': bool(self.settings_schema),
        }

    async def send_response(
        self,
        message: MeshMessage,
        content: str,
        skip_user_rate_limit: bool = False,
        *,
        command_id: str | None = None,
    ) -> bool:
        """Unified method for sending responses to users.

        Args:
            message: The message to respond to.
            content: The response content.
            skip_user_rate_limit: If True, skip the user rate limiter check (for automated responses).
            command_id: Optional id for repeat/transmission tracking.

        Returns:
            bool: True if the response was sent successfully, False otherwise.
        """
        try:
            # Use the command manager's send_response method to ensure response capture
            return await self.bot.command_manager.send_response(
                message,
                content,
                skip_user_rate_limit=skip_user_rate_limit,
                command_id=command_id,
            )
        except Exception as e:
            self.logger.error(f"Failed to send response: {e}")
            return False

    async def send_response_chunked(
        self, message: MeshMessage, chunks: list[str], *, skip_user_rate_limit_first: bool = True
    ) -> bool:
        """Send multiple response messages (channel or DM) with rate-limit spacing.

        Args:
            message: The message to respond to.
            chunks: List of message strings to send in order.
            skip_user_rate_limit_first: If True, skip user rate limit for first chunk too (default).

        Returns:
            bool: True if all chunks were sent successfully, False on first failure.
        """
        try:
            return await self.bot.command_manager.send_response_chunked(
                message, chunks, skip_user_rate_limit_first=skip_user_rate_limit_first
            )
        except Exception as e:
            self.logger.error(f"Failed to send chunked response: {e}")
            return False

    def get_max_message_length(self, message: MeshMessage) -> int:
        """Calculate the maximum payload size for the message body in UTF-8 bytes.

        Channel messages are formatted as "<username>: <message>", so the body budget is:
        CHANNEL_FRAME_TEXT_LIMIT - utf8_byte_len(username) - 2 (for ": "); see
        ``models.channel_body_limit``.
        Regional (non-global) flood scope subtracts CHANNEL_REGIONAL_FLOOD_SCOPE_BODY_OVERHEAD bytes.

        DM (contact) messages have no username prefix; max safe payload is 158 bytes.

        Args:
            message: The MeshMessage to calculate max length for.

        Returns:
            int: Maximum message body length in UTF-8 bytes.
        """
        if message.is_dm:
            return DM_BODY_LIMIT

        # For channel messages, calculate based on bot username length
        # Try to get device username from meshcore first (actual radio username)
        username = None
        if hasattr(self.bot, 'meshcore') and self.bot.meshcore:
            try:
                username = self_info_name(
                    getattr(self.bot.meshcore, 'self_info', None), ('name', 'user_name'), by_presence=True
                )
            except Exception as e:
                self.logger.debug(f"Could not get username from meshcore.self_info: {e}")

        # Fall back to bot_name from config if device username not available
        if not username:
            username = self.bot.config.get('Bot', 'bot_name', fallback='Bot')

        max_length = channel_body_limit(username)
        if not MeshMessage.is_global_flood_scope(message.effective_outgoing_flood_scope(self.bot)):
            max_length -= CHANNEL_REGIONAL_FLOOD_SCOPE_BODY_OVERHEAD
        return max_length

    def check_cooldown(self, user_id: Optional[str] = None) -> tuple[bool, float]:
        """Check if user is on cooldown.

        Args:
            user_id: User ID to check cooldown for. If None, checks global cooldown.

        Returns:
            Tuple[bool, float]: A tuple containing:
                - can_execute: True if command can be executed, False otherwise.
                - remaining_seconds: Float representing seconds remaining on cooldown.
        """
        if self.cooldown_seconds <= 0:
            return True, 0.0

        import time

        if user_id:
            # Per-user cooldown
            last_exec = self._user_cooldowns.get(user_id, 0)
            elapsed = time.time() - last_exec
            remaining = self.cooldown_seconds - elapsed

            if remaining > 0:
                return False, remaining
            return True, 0.0
        else:
            # Global cooldown (backward compatibility)
            elapsed = time.time() - self._last_execution_time
            remaining = self.cooldown_seconds - elapsed

            if remaining > 0:
                return False, remaining
            return True, 0.0

    def record_execution(self, user_id: Optional[str] = None) -> None:
        """Record command execution for cooldown tracking.

        Args:
            user_id: User ID to record execution for. If None, records global execution.
        """
        import time
        current_time = time.time()

        if user_id:
            # Per-user cooldown
            self._user_cooldowns[user_id] = current_time

            # Clean up old entries periodically to prevent memory growth
            if len(self._user_cooldowns) > 1000:
                cutoff = current_time - (self.cooldown_seconds * 2)
                self._user_cooldowns = {
                    k: v for k, v in self._user_cooldowns.items()
                    if v > cutoff
                }
        else:
            # Global cooldown (backward compatibility)
            self._last_execution_time = current_time

    def _record_execution(self, user_id: Optional[str] = None) -> None:
        """Record the execution time for cooldown tracking (backward compatibility).

        Args:
            user_id: User ID to record execution for. If None, records global execution.
        """
        self.record_execution(user_id)

    def get_remaining_cooldown(self, user_id: Optional[str] = None) -> int:
        """Get remaining cooldown time in seconds.

        Args:
            user_id: User ID to check cooldown for. If None, checks global cooldown.

        Returns:
            int: Remaining cooldown time in seconds (as integer).
        """
        _, remaining = self.check_cooldown(user_id)
        return max(0, int(remaining))

    def _load_translated_keywords(self) -> None:
        """Load translated keywords from translation files"""
        if not hasattr(self.bot, 'translator'):
            self.logger.debug(f"Translator not available for {self.name}, skipping keyword loading")
            return

        try:
            # Get translated keywords for this command
            key = f"keywords.{self.name}"
            translated_keywords = self.bot.translator.get_value(key)

            if translated_keywords and isinstance(translated_keywords, list):
                # Merge translated keywords with original keywords (avoid duplicates)
                original_count = len(self.keywords)
                all_keywords = list(self.keywords)  # Start with original
                for translated_keyword in translated_keywords:
                    if translated_keyword not in all_keywords:
                        all_keywords.append(translated_keyword)
                self.keywords = all_keywords
                added_count = len(self.keywords) - original_count
                if added_count > 0:
                    self.logger.debug(f"Loaded {added_count} translated keyword(s) for {self.name}: {self.keywords}")
            else:
                self.logger.debug(f"No translated keywords found for {self.name} (key: {key})")
        except Exception as e:
            # Log the error for debugging
            self.logger.debug(f"Could not load translated keywords for {self.name}: {e}")

    def _get_bot_name(self) -> str:
        """Get bot name from device or config.

        Returns:
            str: The name of the bot/device.
        """
        # Try to get name from device first (actual radio username)
        if hasattr(self.bot, 'meshcore') and self.bot.meshcore:
            try:
                device_name = self_info_name(
                    getattr(self.bot.meshcore, 'self_info', None), ('name', 'adv_name'), by_presence=True
                )
                if device_name:
                    return device_name
            except Exception as e:
                self.logger.debug(f"Could not get name from device: {e}")

        # Fallback to config
        bot_name = self.bot.config.get('Bot', 'bot_name', fallback='Bot')
        return bot_name

    def _extract_mentions(self, text: str) -> list[str]:
        """Extract all @[username] mentions from message content.

        Args:
            text: The message text to process.

        Returns:
            List[str]: List of mentioned usernames (without @[] brackets).
        """
        # Pattern to match @[username] - username can contain spaces, emojis, special chars
        pattern = r'@\[([^\]]+)\]'
        mentions = re.findall(pattern, text)
        return mentions

    def _is_bot_mentioned(self, text: str) -> bool:
        """Check if the bot is mentioned in the message.

        Args:
            text: The message text to check.

        Returns:
            bool: True if the bot is mentioned, False otherwise.
        """
        mentions = self._extract_mentions(text)
        if not mentions:
            return False

        bot_name = self._get_bot_name()
        bot_name_lower = bot_name.lower()

        # Check if any mention matches the bot name (case-insensitive)
        return any(mention.lower() == bot_name_lower for mention in mentions)

    def _check_mentions_ok(self, text: str) -> bool:
        """Check if mentions are valid (bot is mentioned if any mentions exist).

        Args:
            text: The message text to check.

        Returns:
            bool: True if mentions are OK (no mentions, or bot is mentioned), False otherwise.
        """
        mentions = self._extract_mentions(text)
        if not mentions:
            # No mentions - always OK
            return True

        # If there are mentions, bot must be mentioned
        return self._is_bot_mentioned(text)

    def _strip_mentions(self, text: str) -> str:
        """Strip @[username] mentions from message content.

        Args:
            text: The message text to process.

        Returns:
            str: The text with mentions removed.
        """
        # Pattern to match @[username] - username can contain spaces, emojis, special chars
        # Match @[ followed by any characters until ]
        pattern = r'@\[([^\]]+)\]'
        # Remove all mentions and clean up extra whitespace
        cleaned = re.sub(pattern, '', text)
        # Clean up multiple spaces and strip
        cleaned = re.sub(r'\s+', ' ', cleaned).strip()
        return cleaned

    def cleanup_message_for_matching(self, message: MeshMessage) -> str:
        """Clean up message text before keyword checking.

        Strips the command prefix and, when respond_to_mentions is not 'false',
        validates mention rules and strips all @[...] mentions. Also updates
        message.content and message.content_lower with the cleaned text so that
        downstream processing (the execute step) sees the same clean content.
        Does not touch message.original_content (the on-air body for display).

        Args:
            message: The incoming message.

        Returns:
            str: Cleaned, lowercased content ready for keyword comparison,
                 or empty string if the message should be ignored (wrong prefix,
                 or mentions present but bot not among them).
        """
        content = message.content.strip()

        # When CommandManager.check_keywords has already stripped the configured prefix
        # (and legacy "!") from this message, skip prefix handling entirely: the content
        # is canonical and re-stripping/re-rejecting it here would break matching for
        # every command after the first in the check_keywords scan.
        if not getattr(message, 'prefix_normalized', False):
            normalized = normalize_command_content(
                content,
                self._command_prefixes,
                require_prefix=self._require_command_prefix,
            )
            if normalized is None:
                return ""
            content = normalized

        mention_mode = self.bot.config.get('Bot', 'respond_to_mentions', fallback='also').strip().lower()
        if mention_mode != 'false':
            if not self._check_mentions_ok(content):
                return ""
            content = self._strip_mentions(content)

        message.content = content
        message.content_lower = content.lower()
        return message.content_lower

    def _cleaned_content_matches(
        self, message: MeshMessage, matcher: Callable[[str], bool]
    ) -> bool:
        """Apply mention/prefix cleanup for matching; restore content on a miss.

        ``matcher`` receives the cleaned lowercased body. On True, ``message.content``
        stays cleaned for execute. On False (or cleanup reject), the previous
        content is restored so a keyword scan does not rewrite overheard traffic
        (#267).
        """
        prior_content = message.content
        prior_lower = message.content_lower
        content_lower = self.cleanup_message_for_matching(message)
        if not content_lower or not matcher(content_lower):
            message.content = prior_content
            message.content_lower = prior_lower
            return False
        return True

    def split_trigger_and_args(self, content: str) -> tuple[Optional[str], str]:
        """Split message content into ``(matched_keyword, args)``.

        Matches against ``self.keywords`` (built-in stems plus config ``aliases``),
        preferring the longest keyword so multi-word triggers win. The configured
        command prefix is stripped for execute paths that still see raw
        command-style text.

        Args:
            content: Raw or partially cleaned message text.

        Returns:
            ``(keyword, args)`` when a keyword matches as the first token(s);
            ``(None, content)`` (after prefix stripping) otherwise.
        """
        text = content.strip()
        # Strip the configured prefix; bare "!" only in legacy no-prefix mode, so a
        # bot configured with command_prefix = / does not silently accept "!test".
        matched = find_matching_prefix(text, self._command_prefixes)
        if matched is not None:
            text = text[len(matched):].strip()
        elif not self._command_prefixes and text.startswith('!'):
            text = text[1:].strip()
        if not text or not self.keywords:
            return None, text

        # Longest first (word count, then length) so "dad joke" wins over a shorter
        # stem. Compare word by word rather than slicing the lowered copy by keyword
        # length: str.lower() can change length for non-ASCII aliases, which would
        # misalign the offset and cut the args in the wrong place.
        for keyword in sorted(self.keywords, key=lambda k: (len(k.split()), len(k)), reverse=True):
            kw_words = keyword.lower().split()
            if not kw_words:
                continue
            parts = text.split(maxsplit=len(kw_words))
            if len(parts) < len(kw_words):
                continue
            if [part.lower() for part in parts[:len(kw_words)]] != kw_words:
                continue
            args = parts[len(kw_words)].strip() if len(parts) > len(kw_words) else ""
            return keyword.lower(), args
        return None, text

    def matches_keyword(self, message: MeshMessage) -> bool:
        """Check if this command matches the message content based on keywords.

        Handles @[username] mentions: only responds if the bot is mentioned (if any mentions exist).
        If other users are mentioned but not the bot, returns False.

        Handles command prefix: if a prefix is configured, the message must start with it.

        Args:
            message: The message to check.

        Returns:
            bool: True if message matches a keyword and bot is mentioned (if any mentions exist), False otherwise.
        """
        if not self.keywords:
            return False

        def _matches(content_lower: str) -> bool:
            for keyword in self.keywords:
                keyword_lower = keyword.lower()
                if keyword_lower == content_lower:
                    return True
                if content_lower.startswith(keyword_lower) and (
                    len(content_lower) == len(keyword_lower)
                    or content_lower[len(keyword_lower)] == ' '
                ):
                    return True
            return False

        return self._cleaned_content_matches(message, _matches)

    def matches_custom_syntax(self, message: MeshMessage) -> bool:
        """Check if this command matches custom syntax patterns.

        Handles @[username] mentions: only responds if the bot is mentioned (if any mentions exist).
        Subclasses should call super().matches_custom_syntax() first if they override this method.

        Args:
            message: The message to check.

        Returns:
            bool: True if custom syntax matches and bot is mentioned (if any mentions exist), False otherwise.
        """
        content = message.content.strip()

        # Check if mentions are valid (bot must be mentioned if any mentions exist)
        if not self._check_mentions_ok(content):
            return False

        # Subclasses should override this method for custom syntax matching
        # This base implementation just checks mentions
        return False

    def should_execute(self, message: MeshMessage) -> bool:
        """Check if this command should execute for the given message"""
        # First check if keyword matches
        if not (self.matches_keyword(message) or self.matches_custom_syntax(message)):
            return False

        # For DM-only commands, only consider them if:
        # 1. Message is a DM, OR
        # 2. Channel is in allowed_channels (or monitor_channels if no override)
        # This prevents DM-only commands from being processed in public channels
        if self.requires_dm and not message.is_dm:
            # Check if channel is allowed for this command
            if not self.is_channel_allowed(message):
                # Channel not allowed - don't even consider this command
                return False

        return True

    def can_execute_now(self, message: MeshMessage) -> bool:
        """Check if this command can execute right now (permissions, cooldown, etc.)"""
        return self.can_execute(message)

    def _get_required_path_bytes_setting(self, section: str) -> int:
        """Return normalized path-byte requirement for a command section.

        Supported values:
        - 0/1: allow all
        - 2: require >= 2 bytes
        - 3: require exactly 3 bytes
        """
        required = self.get_config_value(
            section,
            'require_path_bytes_greater_or_equal_to',
            fallback=0,
            value_type='int',
        )
        if required in (0, 1, 2, 3):
            return required
        self.logger.warning(
            f"Invalid {section}.require_path_bytes_greater_or_equal_to={required}; defaulting to 0"
        )
        return 0

    def _path_bytes_match_requirement(self, path_byte_length: int, required_path_bytes: int) -> bool:
        """Check whether path byte length satisfies configured requirement."""
        if required_path_bytes in (0, 1):
            return True
        if required_path_bytes == 2:
            return path_byte_length >= 2
        if required_path_bytes == 3:
            return path_byte_length == 3
        return True

    def _get_message_path_byte_length(self, message: MeshMessage) -> int:
        """Best-effort extraction of message path byte length from routing/path data."""
        routing_info = getattr(message, 'routing_info', None)
        if routing_info:
            raw_path_byte_length = routing_info.get('path_byte_length')
            if isinstance(raw_path_byte_length, int) and raw_path_byte_length >= 0:
                return raw_path_byte_length

            bytes_per_hop = routing_info.get('bytes_per_hop')
            path_length = routing_info.get('path_length')
            if (
                isinstance(bytes_per_hop, int)
                and bytes_per_hop >= 0
                and isinstance(path_length, int)
                and path_length >= 0
            ):
                return bytes_per_hop * path_length

            path_nodes = routing_info.get('path_nodes') or []
            if path_nodes:
                total = 0
                for node in path_nodes:
                    node_str = str(node).strip()
                    if not node_str:
                        continue
                    total += len(node_str) // 2
                return total

        path_string = (getattr(message, 'path', None) or '').strip()
        if not path_string:
            return 0
        if " via ROUTE_TYPE_" in path_string:
            path_string = path_string.split(" via ROUTE_TYPE_")[0]
        if "Direct" in path_string or "0 hops" in path_string:
            return 0
        path_string = re.sub(r'\s*\([^)]*hops?[^)]*\)', '', path_string, flags=re.IGNORECASE).strip()
        if not path_string:
            return 0
        if ',' in path_string:
            tokens = [t.strip() for t in path_string.split(',') if t.strip()]
            if tokens:
                return sum(len(t) // 2 for t in tokens)
        return len(path_string) // 2

    def _get_required_path_bytes_failure_response(self, section: str) -> Optional[str]:
        """Get optional response text used when path-byte requirement fails."""
        failure_response = self.get_config_value(
            section,
            'require_path_bytes_failure_response',
            fallback='',
            value_type='str',
        )
        if not failure_response:
            return None
        cleaned = self._strip_quotes_from_config(failure_response).strip()
        return cleaned or None

    async def enforce_path_byte_requirement(self, message: MeshMessage, section: str) -> bool:
        """Apply path-byte requirement; optionally send configured failure response."""
        required = self._get_required_path_bytes_setting(section)
        path_byte_length = self._get_message_path_byte_length(message)
        if self._path_bytes_match_requirement(path_byte_length, required):
            return True

        failure_response = self._get_required_path_bytes_failure_response(section)
        if failure_response:
            await self.send_response(message, failure_response)
        return False

    def get_path_display_string(self, message: MeshMessage) -> str:
        """Get path string for display (test/ack placeholders). Prefers message.routing_info for multi-byte and direct."""
        routing_info = getattr(message, 'routing_info', None)
        if routing_info is not None:
            path_length = routing_info.get('path_length', 0)
            if path_length == 0:
                return "Direct"
            path_nodes = routing_info.get('path_nodes', [])
            if path_nodes:
                path_str = ','.join(str(n).lower() for n in path_nodes)
                return f"{path_str} ({len(path_nodes)} hops)"
        if not message.path:
            return "Unknown"
        path_string = message.path
        if " via ROUTE_TYPE_" in path_string:
            path_string = path_string.split(" via ROUTE_TYPE_")[0]
        return path_string.strip() or "Unknown"

    def build_enhanced_connection_info(self, message: MeshMessage) -> str:
        """Build enhanced connection info with SNR, RSSI, and parsed route information.
        Uses message.routing_info when present (multi-byte path, direct) for path part.
        """
        path_part = self.get_path_display_string(message)
        snr_info = f"SNR: {message.snr or 'Unknown'} dB"
        rssi_info = f"RSSI: {message.rssi or 'Unknown'} dBm"
        connection_info = f"{path_part} | {snr_info} | {rssi_info}"
        return connection_info

    def format_timestamp(self, message: MeshMessage) -> str:
        """Format current bot time for display (not sender's timestamp to avoid clock issues)"""
        try:
            tz, _ = get_config_timezone(self.bot.config, self.logger)
            dt = datetime.now(tz)
            return dt.strftime("%H:%M:%S")
        except Exception:
            return "Unknown"

    def format_elapsed(self, message: MeshMessage) -> str:
        """Format message elapsed for display. Uses 'Sync Device Clock' when device clock is invalid."""
        translator = getattr(self.bot, 'translator', None)
        return format_elapsed_display(message.timestamp, translator)

    def get_hops_display_values(self, message: MeshMessage) -> tuple[str, str]:
        """Return hop count placeholders as numeric and pluralized strings."""
        hops_val = message_hop_count(message)
        if hops_val is None:
            return "?", "?"

        hops_str = str(hops_val)
        hops_label = "1 hop" if hops_val == 1 else f"{hops_val} hops"
        return hops_str, hops_label

    def get_standard_placeholder_fields(self, message: MeshMessage) -> dict[str, Any]:
        """Standard response placeholders shared by every command template.

        Subclasses that render templates through
        :func:`~modules.response_template.format_piped_template` start from this
        mapping and add their own fields, so the common names stay identical
        across commands.
        """
        hops, hops_label = self.get_hops_display_values(message)
        return {
            'sender': message.sender_id or "Unknown",
            'connection_info': self.build_enhanced_connection_info(message),
            'path': self.get_path_display_string(message),
            'hops': hops,
            'hops_label': hops_label,
            'timestamp': self.format_timestamp(message),
            'snr': message.snr or "Unknown",
            'rssi': message.rssi or "Unknown",
            'packet_hash': get_packet_hash_placeholder(message),
        }

    def format_response(self, message: MeshMessage, response_format: str,
                        extra: Optional[dict[str, Any]] = None) -> str:
        """Format a response string with message data.

        Args:
            message: The message the placeholders describe.
            response_format: Template string using ``{placeholder}`` names.
            extra: Additional command-specific placeholders. Values here are
                merged over the standard set, so a command can expose fields
                only it can compute (e.g. the path command's ``{distance}``).
        """
        try:
            fields = self.get_standard_placeholder_fields(message)
            if extra:
                fields.update(extra)

            return response_format.format(**fields)
        except (KeyError, ValueError) as e:
            self.logger.warning(f"Error formatting response: {e}")
            return response_format

    def get_response_format(self) -> Optional[str]:
        """Get the response format for this command from config.

        Reads ``[Keywords] <keywords_format_key>`` when the class names one;
        override for any other source.
        """
        if self.keywords_format_key is None:
            return None
        if self.bot.config.has_section('Keywords'):
            format_str = self.bot.config.get('Keywords', self.keywords_format_key, fallback=None)
            return self._strip_quotes_from_config(format_str) if format_str else None
        return None

    def requires_admin_access(self) -> bool:
        """Check if this command requires admin access"""
        if self.admin_only:
            return True
        if not hasattr(self.bot, 'config') or not self.bot.config.has_section('Admin_ACL'):
            return False

        try:
            # Get list of admin commands from config
            admin_commands = self.bot.config.get('Admin_ACL', 'admin_commands', fallback='')
            if not admin_commands:
                return False

            # Check if this command name is in the admin commands list
            admin_command_list = [cmd.strip() for cmd in admin_commands.split(',') if cmd.strip()]
            return self.name in admin_command_list
        except Exception as e:
            self.logger.warning(f"Error checking admin access requirement: {e}")
            return False

    def _pubkey_in_acl(self, message: MeshMessage, acl: Any, kind: str, denied: str) -> bool:
        """Whether the sender's validated public key is in ``acl`` (lowercase keys).

        Never falls back to sender_id. ``kind`` names the access in the log
        lines ("admin", "announcements"); ``denied`` starts the not-in-ACL line.
        """
        # Get sender's public key - NEVER fall back to sender_id
        sender_pubkey = getattr(message, 'sender_pubkey', None)
        if not sender_pubkey:
            self.logger.warning(
                f"No sender public key available for {message.sender_id} - "
                f"{kind} access denied (missing pubkey)"
            )
            return False

        # Validate sender pubkey format
        if not validate_pubkey_format(sender_pubkey, expected_length=64):
            self.logger.warning(
                f"Invalid sender pubkey format from {message.sender_id}: "
                f"{sender_pubkey[:16]}... - {kind} access denied"
            )
            return False

        # Normalize and compare
        sender_pubkey_normalized = sender_pubkey.lower()
        has_access = sender_pubkey_normalized in acl

        if not has_access:
            self.logger.warning(
                f"{denied} for {message.sender_id} "
                f"(pubkey: {sender_pubkey[:16]}...) - not in {kind} ACL"
            )
        else:
            self.logger.info(
                f"{kind.capitalize()} access granted for {message.sender_id} "
                f"(pubkey: {sender_pubkey[:16]}...)"
            )

        return has_access

    def _check_admin_access(self, message: MeshMessage) -> bool:
        """
        Check if the message sender has admin access (security-hardened)

        Security features:
        - Strict pubkey format validation (64-char hex)
        - No fallback to sender_id (prevents spoofing)
        - Whitespace/empty config detection
        - Normalized comparison (lowercase)
        - Uses centralized validate_pubkey_format() function
        """
        if not hasattr(self.bot, 'config') or not self.bot.config.has_section('Admin_ACL'):
            return False

        try:
            # Get admin pubkeys from config
            admin_pubkeys = self.bot.config.get('Admin_ACL', 'admin_pubkeys', fallback='')

            # Check for empty or whitespace-only configuration
            if not admin_pubkeys.strip():
                self.logger.warning("No admin pubkeys configured or empty/whitespace config")
                return False

            # Parse and VALIDATE admin pubkeys
            admin_pubkey_list = []
            for key in admin_pubkeys.split(','):
                key = key.strip()
                if not key:
                    continue

                # Validate hex format (64 chars for ed25519 public keys)
                if not validate_pubkey_format(key, expected_length=64):
                    self.logger.error(f"Invalid admin pubkey format in config: {key[:16]}...")
                    continue  # Skip invalid keys but continue checking others

                admin_pubkey_list.append(key.lower())  # Normalize to lowercase

            if not admin_pubkey_list:
                self.logger.error("No valid admin pubkeys found in config after validation")
                return False

            return self._pubkey_in_acl(message, admin_pubkey_list, "admin", "Access denied")

        except Exception as e:
            self.logger.error(f"Error checking admin access: {e}")
            return False  # Fail securely

    def _strip_quotes_from_config(self, value: str) -> str:
        """Strip quotes from config values if present"""
        if value and value.startswith('"') and value.endswith('"'):
            return value[1:-1]
        return value

    async def handle_keyword_match(self, message: MeshMessage) -> bool:
        """Handle keyword matching and response generation"""
        response_format = self.get_response_format()
        if response_format:
            response = self.format_response(message, response_format)
            return await self.send_response(message, response)
        else:
            # No response format configured - don't respond
            # This prevents recursion and allows disabling commands by commenting them out in config
            return False
