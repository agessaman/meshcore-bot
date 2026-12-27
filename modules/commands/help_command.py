#!/usr/bin/env python3
"""
Help command for the MeshCore Bot
Provides help information for commands and general usage
"""

from collections import defaultdict
from typing import (
    Any,  # noqa: F401  importable from this module on dev
    Optional,
)

from ..command_listing import available_commands, find_help_command, format_command_list, format_help_reply
from ..models import MeshMessage
from .base_command import BaseCommand, help_text_for


class HelpCommand(BaseCommand):
    """Handles the help command.

    Provides assistance to users by listing available commands or displaying
    detailed help for specific commands. It dynamically aggregates command
    information from all loaded plugins.
    """

    # Plugin metadata
    name = "help"
    honors_skip_channel_check = False
    enabled_attr = "help_enabled"
    keywords = ['help']
    description = "Shows commands. Use 'help <command>' for details."
    category = "basic"

    # Documentation
    short_description = "Get help on available commands"
    usage = "help [command]"
    examples = ["help", "help wx"]
    parameters = [
        {"name": "command", "description": "Command name for detailed help (optional)"}
    ]

    def __init__(self, bot):
        """Initialize the help command.

        Args:
            bot: The bot instance.
        """
        super().__init__(bot)
        self.help_enabled = self.get_config_value('Help_Command', 'enabled', fallback=True, value_type='bool')

    def get_help_text(self, message: MeshMessage | None = None) -> str:
        """Get help text for the help command.

        Returns:
            str: The help text for this command.
        """
        return self.translate('commands.help.description')

    async def execute(self, message: MeshMessage) -> bool:
        """Execute the help command.

        Note: The help command logic is primarily handled by the CommandManager's
        keyword matching system. This method serves as a placeholder or fallback.

        Args:
            message: The message that triggered the command.

        Returns:
            bool: True (always, as actual processing happens elsewhere).
        """
        # The help command is now handled by keyword matching in the command manager
        # This is just a placeholder for future functionality
        self.logger.debug("Help command executed (handled by keyword matching)")
        return True

    def get_specific_help(self, command_name: str, message: MeshMessage | None = None) -> str:
        """Get help text for a specific command.

        Resolves aliases, finds the corresponding command plugin, and retrieves
        its help text.

        Args:
            command_name: The name or alias of the command.
            message: Optional message object for context-aware help.

        Returns:
            str: The formatted help text for the specific command.
        """
        command = find_help_command(self.bot.command_manager, command_name, message)
        if command:
            # Pass message context to get_help_text if the method supports it
            if hasattr(command, 'get_help_text') and callable(command.get_help_text):
                # Commands that don't accept the message get the no-argument call
                help_text = help_text_for(command, message)
            else:
                help_text = self.translate('commands.help.no_help')
            return self.translate('commands.help.specific', command=command_name, help_text=help_text)
        return format_help_reply(
            lambda names: self.translate('commands.help.unknown', command=command_name, available=names),
            lambda budget: self.get_available_commands_list(message, max_length=budget),
            self.get_max_message_length(message) if message is not None else None,
        )

    def get_general_help(self) -> str:
        """Get general help text.

        Compiles a list of available commands and usage examples.

        Returns:
            str: The general help message to display to users.
        """
        commands_list = self.get_available_commands_list()
        help_text = self.translate('commands.help.general', commands_list=commands_list)
        help_text += self.translate('commands.help.usage_examples')
        help_text += self.translate('commands.help.custom_syntax')
        return help_text

    # Reserved suffix appended by command_manager.get_general_help (must match there)
    HELP_LIST_SUFFIX = " | More: 'help <command>'"

    def get_available_commands_list(
        self, message: Optional[MeshMessage] = None, max_length: Optional[int] = None
    ) -> str:
        """Get a list of most popular commands in descending order.

        Queries usage statistics to order commands by popularity. Ensures each
        command is listed only once using its primary name. When message is
        provided, only returns commands valid for the message's channel (respects
        per-command channel overrides and channel_keywords). When max_length is
        set, truncates the list so the result fits (appends " (N more)" when needed).

        Args:
            message: Optional message for context filtering. When provided, only
                commands that can execute in this channel are included.
            max_length: Optional max length for the returned list (for LoRa).
                When set, list is truncated and may end with " (N more)".

        Returns:
            str: Comma-separated list of command names.
        """
        manager = self.bot.command_manager
        commands = available_commands(manager, message)
        # Stats affect order only. Sort the visible names, including unused ones,
        # so neither stale rows nor a failed query can add hidden commands.
        counts: dict[str, int] = defaultdict(int)
        try:
            mappings = dict(getattr(manager.plugin_loader, "keyword_mappings", {}))
            for name, command in commands.items():
                for keyword in getattr(command, "keywords", ()):
                    mappings.setdefault(keyword.lower(), name)
                mappings[name.lower()] = name

            with self.bot.db_manager.connection() as conn:
                cursor = conn.cursor()
                cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='command_stats'")
                if cursor.fetchone():
                    cursor.execute("SELECT command_name, COUNT(*) FROM command_stats GROUP BY command_name")
                    for trigger, count in cursor.fetchall():
                        primary = mappings.get(trigger.lower())
                        if primary in commands:
                            counts[primary] += count
        except Exception as exc:
            self.logger.debug(f"Error querying command stats: {exc}")
            counts.clear()

        names = sorted(commands, key=lambda name: (-counts[name], name))
        return self._format_commands_list_to_length(names, max_length)

    def _format_commands_list_to_length(
        self, command_names: list[str], max_length: Optional[int] = None
    ) -> str:
        """A nonpositive length historically requests the complete list."""
        return format_command_list(command_names, max_length if max_length and max_length > 0 else None)
