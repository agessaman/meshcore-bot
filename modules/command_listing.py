"""Command discovery for help and cmd, independent of execution-time checks."""

from collections.abc import Callable
from typing import TYPE_CHECKING

from .models import MeshMessage
from .utils import truncate_to_bytes

if TYPE_CHECKING:
    from .command_manager import CommandManager
    from .commands.base_command import BaseCommand


def is_command_available(
    manager: "CommandManager", name: str, command: "BaseCommand", message: MeshMessage | None
) -> bool:
    """Check the plugin switch and message scope without running cooldown or ACL checks."""
    # Automatic plugins such as greeter have no user-facing trigger.
    if not getattr(command, "keywords", ()):
        return False
    enabled = getattr(command, "is_enabled", None)
    if callable(enabled) and not enabled():
        return False
    if message is None:
        return True
    if getattr(command, "requires_dm", False) is True and not message.is_dm:
        return False
    allowed = getattr(command, "is_channel_allowed", None)
    if callable(allowed) and not allowed(message):
        return False
    if hasattr(manager, "_is_channel_trigger_allowed"):
        return bool(manager._is_channel_trigger_allowed(name, message))
    return True


def available_commands(manager: "CommandManager", message: MeshMessage | None = None) -> dict[str, "BaseCommand"]:
    """Return visible plugins keyed by their registered names."""
    return {
        name: command for name, command in manager.commands.items()
        if is_command_available(manager, name, command, message)
    }


def standalone_keywords(manager: "CommandManager", message: MeshMessage | None = None) -> dict[str, str]:
    """Plain [Keywords] replies that can trigger in this scope, shared by dispatch and cmd."""
    if not manager.keywords:
        return {}
    if message is not None:
        if message.is_dm:
            if not manager.bot.config.getboolean("Channels", "respond_to_dms", fallback=True):
                return {}
        elif message.channel not in manager.monitor_channels:
            return {}

    # Even a disabled plugin reserves its aliases. A response template for
    # that plugin must never become a new standalone trigger.
    reserved = {
        keyword.lower() for command in manager.commands.values()
        for keyword in getattr(command, "keywords", ())
    }
    return {
        name: template for name, template in manager.keywords.items()
        if name.lower() not in reserved
        and (message is None or manager._is_channel_trigger_allowed(name, message))
    }


def find_help_command(manager: "CommandManager", requested: str, message: MeshMessage | None) -> "BaseCommand | None":
    """Resolve the full name or alias first, then try the base of a subcommand."""
    commands = available_commands(manager, message)
    mappings = getattr(getattr(manager, "plugin_loader", None), "keyword_mappings", {})
    requested = requested.strip()
    candidates = [requested]
    parts = requested.split(maxsplit=1)
    if len(parts) == 2:
        candidates.append(parts[0])
    for name in candidates:
        key = name.lower()
        command = commands.get(key) or commands.get(name) or commands.get(mappings.get(key, ""))
        if command:
            return command
        # Local aliases may not be in the loader's map, or the mapped plugin may be disabled.
        for command in commands.values():
            if any(keyword.lower() == key for keyword in getattr(command, "keywords", ())):
                return command
    return None


def format_command_list(names: list[str], max_length: int | None = None) -> str:
    """Fit whole names and, when truncated, a count inside a UTF-8 byte budget."""
    full = ", ".join(names)
    if max_length is None or len(full.encode("utf-8")) <= max_length:
        return full

    # Keep the longest prefix that leaves space for the number omitted. For
    # very small budgets, show the names that fit even if no count will fit.
    used = 0
    fit = 0
    with_count = 0
    for index, name in enumerate(names, start=1):
        used += len(name.encode("utf-8")) + (2 if index > 1 else 0)
        if used > max_length:
            break
        fit = index
        if used + len(f" ({len(names) - index} more)") <= max_length:
            with_count = index
    if with_count:
        return ", ".join(names[:with_count]) + f" ({len(names) - with_count} more)"
    return ", ".join(names[:fit])


def format_help_reply(
    render: Callable[[str], str], command_list: Callable[[int | None], str], max_bytes: int | None
) -> str:
    """Reserve space for the translated text around a list of whole command names."""
    if max_bytes is None:
        return render(command_list(None))

    wrapper = render("")
    remaining = max_bytes - len(wrapper.encode("utf-8"))
    if remaining > 0:
        names = command_list(remaining)
        reply = render(names)
        if names and len(reply.encode("utf-8")) <= max_bytes:
            return reply

    # A long request or a small channel budget can leave no room for a single
    # name. Drop the surrounding text instead of sending extra radio packets.
    return command_list(max_bytes) or truncate_to_bytes(wrapper, max_bytes)
