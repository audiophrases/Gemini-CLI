"""Gemini autopilot: relay messages typed into the Gemini chat, and Neon's replies heard, through the extension.

Without it the user carries every message by hand: gemini-cli copies a prompt, the user pastes it into
Gemini, then copies Neon's JSON back. With the Win-Gemini Bridge extension (0.2 or later) connected,
gemini-cli types its messages into the chat itself (bridge method ``neon.send``) and the extension reports
each finished reply of a relay conversation (``neon_reply`` events). The clipboard stays the fallback
whenever the extension or a Gemini tab is missing.
"""

from __future__ import annotations

import hashlib
import re
import time
from dataclasses import dataclass
from typing import Any

from .bridge import BridgeError, BrowserBridge

NEON_FEATURE = "neon"
DEFAULT_MAX_AUTO_TURNS = 30
SEND_TIMEOUT_SEC = 120.0
DUPLICATE_WINDOW_SEC = 120.0
_PARSER_FENCE_LANGS = {"json", "jsonc", "neon-tool", "tool"}


@dataclass(slots=True)
class SendReceipt:
    """Where a message went: the Gemini tab and the chat inside it."""

    tab_id: int | None
    title: str
    chat_path: str
    submitted: bool


def reply_to_relay_text(data: dict[str, Any]) -> str:
    """Rebuild Neon's reply from a ``neon_reply`` event as text the relay parser understands.

    The extension sends the rendered text plus the raw contents of each code block; the code blocks are
    fenced again so the parser sees the JSON exactly as Gemini's Copy button would give it.
    """
    blocks: list[str] = []
    for block in data.get("code_blocks") or []:
        if not isinstance(block, dict):
            continue
        code = str(block.get("code") or "").strip()
        if not code:
            continue
        lang = str(block.get("lang") or "").strip().lower()
        blocks.append(f"```{lang if lang in _PARSER_FENCE_LANGS else ''}\n{code}\n```")
    text = str(data.get("text") or "").strip()
    return "\n\n".join([*blocks, text]) if blocks else text


class GeminiAutopilot:
    """Sends relay messages through the extension and remembers which Gemini chat the relay lives in."""

    def __init__(
        self,
        bridge: BrowserBridge | None,
        *,
        enabled: bool = True,
        max_auto_turns: int = DEFAULT_MAX_AUTO_TURNS,
    ) -> None:
        self.bridge = bridge
        self.enabled = enabled
        self.max_auto_turns = max_auto_turns
        self.auto_turns = 0  # messages sent in a row without the user stepping in
        self.tab_id: int | None = None
        self.tab_title = ""
        self.chat_path: str | None = None
        self.started_at = time.time()
        self._recent_batches: dict[str, tuple[str, float]] = {}

    @property
    def available(self) -> bool:
        """The connected extension can drive the Gemini chat."""
        return self.bridge is not None and self.bridge.is_connected and self.bridge.supports(NEON_FEATURE)

    @property
    def active(self) -> bool:
        return self.enabled and self.available

    @property
    def extension_too_old(self) -> bool:
        return self.bridge is not None and self.bridge.is_connected and not self.bridge.supports(NEON_FEATURE)

    def send(
        self,
        text: str,
        *,
        new_chat: bool = False,
        submit: bool = True,
        timeout: float = SEND_TIMEOUT_SEC,
    ) -> SendReceipt:
        """Type ``text`` into the relay chat (or a new chat) and press send, unless ``submit`` is False.

        Raises BridgeError when the extension cannot do it; the caller falls back to the clipboard.
        """
        if self.bridge is None:
            raise BridgeError("The Chrome bridge is off.")
        params: dict[str, Any] = {"text": text, "submit": submit, "timeout_ms": int(timeout * 1000)}
        if new_chat:
            params["new_chat"] = True
        elif self.tab_id is not None:
            params["tab_id"] = self.tab_id
            if self.chat_path:
                params["chat_path"] = self.chat_path
        # The extension waits for Gemini to finish any answer in progress before typing, within `timeout`.
        result = self.bridge.request("neon.send", params, timeout=timeout + 45)
        result = result if isinstance(result, dict) else {}
        tab = result.get("tab") if isinstance(result.get("tab"), dict) else {}
        receipt = SendReceipt(
            tab_id=tab.get("id") if isinstance(tab.get("id"), int) else None,
            title=str(tab.get("title") or ""),
            chat_path=str(result.get("chat_path") or ""),
            submitted=bool(result.get("submitted", submit)),
        )
        if receipt.submitted and receipt.tab_id is not None:
            self.tab_id, self.tab_title, self.chat_path = receipt.tab_id, receipt.title, receipt.chat_path or None
        return receipt

    def note_reply(self, data: dict[str, Any]) -> None:
        """Follow the chat a reply came from, so the answer to it goes back to the same conversation."""
        tab = data.get("tab") if isinstance(data.get("tab"), dict) else {}
        if isinstance(tab.get("id"), int):
            self.tab_id = tab["id"]
            self.tab_title = str(tab.get("title") or "")
            self.chat_path = str(data.get("chat_path") or "") or None

    def is_stale(self, data: dict[str, Any]) -> bool:
        """A reply that finished before this gemini-cli started belongs to an earlier session."""
        finished_ms = data.get("finished_at")
        return isinstance(finished_ms, (int, float)) and finished_ms / 1000 < self.started_at - 1

    def seen_from_other_source(self, raw_json: str | None, source: str) -> bool:
        """True if this tool-call JSON was just handled from the other source.

        With the autopilot on, a user who also clicks Copy in Gemini delivers the same JSON twice: once from
        the Gemini tab and once from the clipboard. Repeats from the same source still run, because Neon may
        legitimately retry an identical call.
        """
        if not raw_json:
            return False
        key = hashlib.sha1(re.sub(r"\s+", "", raw_json).encode("utf-8")).hexdigest()
        now = time.monotonic()
        self._recent_batches = {
            k: v for k, v in self._recent_batches.items() if now - v[1] < DUPLICATE_WINDOW_SEC
        }
        previous = self._recent_batches.get(key)
        if previous is not None and previous[0] != source:
            return True
        self._recent_batches[key] = (source, now)
        return False
