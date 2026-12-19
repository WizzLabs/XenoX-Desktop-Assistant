"""Default policy for model-issued live tool calls, including dynamic plugins."""
import json
from core import confirm

# No model-supplied parameter can opt into executing generated programs.
DISABLED = frozenset({"code_helper"})
LOW_RISK = frozenset({"system_status", "recall_memory", "save_memory", "web_search"})


async def authorize(name, args):
    if name in DISABLED:
        return "disabled"
    if name == "desktop_control" and args.get("action") not in ("list", "stats"):
        return "disabled"
    if name == "file_processor" and str(args.get("action", "")).strip().lower() in ("run", "extract"):
        return "disabled"
    if name in LOW_RISK:
        return "approved"
    if name == "computer_settings":
        action = str(args.get("action", "")).strip().lower().replace("-", "_").replace(" ", "_")
        if not action or action in {"restart", "shutdown", "toggle_wifi"}:
            return "disabled"
    if name in {"undo", "manage_monitor"} and args.get("action") == "list":
        return "approved"
    preview = json.dumps(args, ensure_ascii=True, indent=2, sort_keys=True)
    if len(preview) > 16384:
        return "preview_too_large"
    return await confirm.ask("Allow " + name + "?", preview)


class FailedResult(str):
    """Handler rejected work or observed a failed postcondition."""


class VerifiedResult(str):
    """Evidence from a handler that checked its own postcondition."""


def outcome(result):
    """Legacy handlers return prose. Never promote arbitrary text to verified."""
    if not isinstance(result, str):
        return "unverified"
    if isinstance(result, FailedResult):
        return "failed"
    if isinstance(result, VerifiedResult):
        return "verified"
    if result.startswith(("Could not ", "Access denied:", "Permission denied:",
                          "Unknown tool:", "Tool '", "Verification failed:", "Error:")):
        return "failed"
    return "unverified"
