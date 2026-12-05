"""Conversation transcript shared by the relay session and the local web UI.

The relay's main thread records what happens in the conversation and delivers messages typed in the web UI;
the UI's request threads read the transcript and queue those messages. Delivery stays on the main thread, so a
message from the browser never races a tool result for the chat tab or the clipboard.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable
from typing import Any

MAX_ENTRIES = 200
MAX_TEXT = 20_000
MAX_QUEUED = 10


class ChatLog:
    def __init__(self, describe: Callable[[], dict[str, Any]] | None = None) -> None:
        self.describe = describe
        self._lock = threading.Lock()
        self._entries: list[dict[str, Any]] = []
        self._queued: deque[tuple[int, str, bool]] = deque()
        self._next_id = 1
        self._rev = 0

    def _add(self, role: str, text: str, fields: dict[str, Any]) -> int:
        self._rev += 1
        entry = {"id": self._next_id, "rev": self._rev, "role": role, "time": time.time(),
                 "text": text[:MAX_TEXT], "truncated": len(text) > MAX_TEXT, **fields}
        self._next_id += 1
        self._entries.append(entry)
        del self._entries[:-MAX_ENTRIES]
        return entry["id"]

    def add(self, role: str, text: str = "", **fields: Any) -> int:
        """Record a "user", "assistant", "tool" or "notice" entry and return its id."""
        with self._lock:
            return self._add(role, text, fields)

    def update(self, entry_id: int, **fields: Any) -> None:
        with self._lock:
            for entry in reversed(self._entries):
                if entry["id"] == entry_id:
                    self._rev += 1
                    entry.update(fields, rev=self._rev)
                    return

    def submit(self, text: str, *, new_chat: bool = False) -> int:
        """Queue a message typed in the web UI for the relay to deliver."""
        text = text.strip()
        if not text and not new_chat:
            raise ValueError("Type a message first.")
        if len(text) > MAX_TEXT:
            raise ValueError(f"Messages are limited to {MAX_TEXT:,} characters.")
        with self._lock:
            if len(self._queued) >= MAX_QUEUED:
                raise ValueError("Earlier messages are still waiting for the terminal. Try again once they are sent.")
            entry_id = self._add("user", text, {"state": "queued", "new_chat": new_chat})
            self._queued.append((entry_id, text, new_chat))
            return entry_id

    def take(self) -> list[tuple[int, str, bool]]:
        """Remove and return the queued messages as (entry id, text, new chat)."""
        with self._lock:
            items = list(self._queued)
            self._queued.clear()
            return items

    def snapshot(self, since: int = 0) -> dict[str, Any]:
        """Entries added or changed after revision ``since``, plus the current delivery status."""
        status = self.describe() if self.describe is not None else {}
        with self._lock:
            entries = [dict(e) for e in self._entries if e["rev"] > since]
            return {"rev": self._rev, "entries": entries, "status": status}
