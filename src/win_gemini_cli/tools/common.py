"""Shared helpers for path resolution, argument validation, and secret masking."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from ..models import ToolExecutionOutput

_SECRET_KEY_RE = re.compile(
    r"(KEY|SECRET|TOKEN|PASSWORD|PASSWD|PWD|CREDENTIAL|AUTH|BEARER|COOKIE|PRIVATE)",
    re.IGNORECASE,
)


def mask_if_secret(name: str, value: str) -> str:
    """Mask environment or registry values whose names indicate credentials or secrets."""
    if _SECRET_KEY_RE.search(name):
        return "<REDACTED>"
    return value


def resolve_windows_path(raw: str | None, cwd: Path, default: Path | None = None) -> Path:
    """Expand Windows env vars and ~, detect accidental control chars, and resolve against cwd."""
    if raw is None or not str(raw).strip():
        if default is not None:
            return default.resolve()
        raise ValueError("Path argument is required and cannot be empty.")

    text = str(raw).strip().strip('"')
    # Check for control characters (\n, \t, \r, \b, \f) often caused by unescaped backslashes in JSON.
    for ch in text:
        if ord(ch) < 32:
            raise ValueError(
                f"Path contains a control character (ord {ord(ch)}): {text!r}. "
                "Use forward slashes (C:/Users/...) or doubled backslashes (C:\\\\Users\\\\...) in JSON."
            )

    expanded = os.path.expanduser(os.path.expandvars(text))
    candidate = Path(expanded)
    if not candidate.is_absolute():
        candidate = cwd / candidate
    return candidate.resolve(strict=False)


def get_str(args: dict[str, Any], key: str, default: str | None = None, required: bool = False) -> str | None:
    """Extract and validate a string argument."""
    val = args.get(key, default)
    if val is None:
        if required:
            raise ValueError(f"Missing required string argument '{key}'.")
        return None
    if not isinstance(val, str):
        raise ValueError(f"Argument '{key}' must be a string, got {type(val).__name__}.")
    if required and not val.strip():
        raise ValueError(f"Argument '{key}' cannot be empty.")
    return val


def get_int(
    args: dict[str, Any],
    key: str,
    default: int,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int:
    """Extract and clamp/validate an integer argument."""
    val = args.get(key, default)
    if isinstance(val, bool) or not isinstance(val, int):
        try:
            val = int(val)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Argument '{key}' must be an integer.") from exc
    if minimum is not None and val < minimum:
        return minimum
    if maximum is not None and val > maximum:
        return maximum
    return val


def get_bool(args: dict[str, Any], key: str, default: bool = False) -> bool:
    """Extract a boolean argument."""
    val = args.get(key, default)
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        low = val.strip().lower()
        if low in {"true", "1", "yes"}:
            return True
        if low in {"false", "0", "no"}:
            return False
    raise ValueError(f"Argument '{key}' must be a boolean.")


def fail(message: str) -> ToolExecutionOutput:
    """Convenience constructor for failed tool execution outputs."""
    return ToolExecutionOutput(ok=False, output=f"ERROR: {message}", error=message)
