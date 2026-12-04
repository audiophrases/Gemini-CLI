"""Public HTTP/HTTPS web fetch tool for docs and local dev server checks."""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import urlparse

import httpx
from bs4 import BeautifulSoup

from ..models import ExecutionContext, RiskLevel, ToolExecutionOutput, ToolSpec
from .common import fail, get_int, get_str


def handle_web_fetch(args: dict[str, Any], ctx: ExecutionContext) -> ToolExecutionOutput:
    try:
        url = get_str(args, "url", required=True) or ""
        timeout_sec = get_int(args, "timeout_sec", 15, minimum=1, maximum=60)
        max_chars = get_int(args, "max_chars", 9000, minimum=200, maximum=25000)
    except ValueError as exc:
        return fail(str(exc))

    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return fail("URL must start with http:// or https:// and include a valid host.")

    headers = {"User-Agent": "win-gemini-cli/0.1"}
    is_loopback = (parsed.hostname or "").lower() in {"localhost", "127.0.0.1", "::1"}
    try:
        with httpx.Client(
            follow_redirects=True,
            timeout=timeout_sec,
            headers=headers,
            trust_env=not is_loopback,
        ) as client:
            resp = client.get(url)
    except httpx.HTTPError as exc:
        return fail(f"HTTP request failed: {exc}")

    content_type = resp.headers.get("content-type", "").lower()
    raw_text = resp.text

    if "json" in content_type:
        try:
            body = json.dumps(resp.json(), indent=2, ensure_ascii=False)
        except ValueError:
            body = raw_text
    elif "html" in content_type or "<html" in raw_text[:400].lower():
        soup = BeautifulSoup(raw_text, "html.parser")
        for tag in soup(["script", "style", "noscript", "svg"]):
            tag.decompose()
        lines = [line.strip() for line in soup.get_text("\n").splitlines() if line.strip()]
        body = "\n".join(lines)
    else:
        body = raw_text

    if len(body) > max_chars:
        body = body[:max_chars] + f"\n\n[truncated at {max_chars} chars]"

    return ToolExecutionOutput(
        ok=resp.is_success,
        output=f"URL: {resp.url} | status: {resp.status_code} | content-type: {content_type}\n\n{body}",
        error=None if resp.is_success else f"HTTP {resp.status_code}",
    )


WEB_TOOLS: list[ToolSpec] = [
    ToolSpec(
        name="web_fetch",
        risk=RiskLevel.READ,
        description="Fetch an http(s) URL (including localhost endpoints) and extract readable text or JSON.",
        parameters={
            "url": "string http/https URL (required)",
            "timeout_sec": "int 1-60 (default 15)",
            "max_chars": "int max output chars (default 9000)",
        },
        handler=handle_web_fetch,
    ),
]
