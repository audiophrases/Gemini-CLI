"""Chrome DOM inspection tools, served by the Win-Gemini Bridge extension over the localhost bridge."""

from __future__ import annotations

import json
from typing import Any

from ..bridge import BridgeError, BrowserBridge
from ..models import ExecutionContext, RiskLevel, ToolExecutionOutput, ToolSpec
from ..protocol import BROWSER_ELEMENT_HEADER
from .common import fail, get_bool, get_int, get_str

_TAB_ID_HELP = (
    "int tab id from browser_tabs (default: the active tab of the last-focused Chrome window, "
    "which is usually this Gemini chat, so pass tab_id to inspect another page)"
)


# ---------------------------------------------------------------------------- formatting


def _q(text: Any) -> str:
    """Quote a value compactly for single-line display."""
    return json.dumps(str(text), ensure_ascii=False)


def format_tab(tab: dict[str, Any] | None) -> str:
    if not tab:
        return "Tab: (unknown)"
    return f"Tab [{tab.get('id')}] {_q(tab.get('title') or '')} {tab.get('url') or ''}".rstrip()


def _format_box(el: dict[str, Any]) -> str:
    rect = el.get("rect") or {}
    flags = ["visible" if el.get("visible") else "hidden"]
    if el.get("visible") and not el.get("in_viewport"):
        flags.append("scrolled out of view")
    return (
        f"{', '.join(flags)} @ ({rect.get('x', '?')},{rect.get('y', '?')}) "
        f"{rect.get('width', '?')}x{rect.get('height', '?')}"
    )


def _format_role(el: dict[str, Any]) -> str | None:
    parts = []
    if el.get("role"):
        parts.append(f"role={el['role']}")
    if el.get("name"):
        parts.append(f"name={_q(el['name'])}")
    return " ".join(parts) or None


def format_element_summary(el: dict[str, Any]) -> str:
    lines = [f"[{el.get('index', '?')}] <{el.get('tag', '?')}> `{el.get('selector', '')}`  {_format_box(el)}"]
    role = _format_role(el)
    if role:
        lines.append(f"    {role}")
    if el.get("text"):
        lines.append(f"    text: {_q(el['text'])}")
    if el.get("value") is not None:
        lines.append(f"    value: {_q(el['value'])}")
    attrs = el.get("attrs") or {}
    if attrs:
        lines.append("    attrs: " + " ".join(f"{k}={_q(v)}" for k, v in attrs.items()))
    return "\n".join(lines)


def format_element_detail(el: dict[str, Any]) -> str:
    lines = [f"<{el.get('tag', '?')}>  selector: `{el.get('selector', '')}`"]
    if el.get("xpath"):
        lines.append(f"XPath: {el['xpath']}")
    if el.get("in_shadow_dom"):
        hosts = " > ".join(f"`{h}`" for h in el.get("shadow_hosts") or [])
        lines.append(f"Shadow DOM: inside {hosts} (selector is relative to the innermost shadow root)")
    lines.append(f"Box: {_format_box(el)}")
    role = _format_role(el)
    if role:
        lines.append(f"Accessibility: {role}")
    if el.get("text"):
        lines.append(f"Text: {_q(el['text'])}")
    if el.get("value") is not None:
        lines.append(f"Form value: {_q(el['value'])}")

    attributes = el.get("attributes") or {}
    lines.append(f"Attributes ({len(attributes)}):" if attributes else "Attributes: none")
    lines.extend(f"  {k}={_q(v)}" for k, v in attributes.items())

    styles = el.get("styles") or {}
    if styles:
        lines.append("Computed styles: " + "; ".join(f"{k}: {v}" for k, v in styles.items()))

    ancestors = el.get("ancestors") or []
    if ancestors:
        lines.append("Ancestors: " + " > ".join(ancestors))
    children = el.get("children") or {}
    count = children.get("count", 0)
    if count:
        shown = ", ".join(children.get("first") or [])
        more = f" (+{count - len(children.get('first') or [])} more)" if count > len(children.get("first") or []) else ""
        lines.append(f"Children ({count}): {shown}{more}")
    else:
        lines.append("Children: none")
    if el.get("note"):
        lines.append(f"Note: {el['note']}")

    html = el.get("outer_html")
    if html:
        suffix = " (truncated; raise max_html_chars or inspect a child)" if el.get("outer_html_truncated") else ""
        lines.append(f"Outer HTML{suffix}:")
        lines.append(html)
    return "\n".join(lines)


def format_picked_element_message(picked: dict[str, Any]) -> str:
    """Paste-ready block telling Neon which element the user picked in Chrome."""
    tab = picked.get("tab") or {}
    hint = f" with tab_id {tab['id']}" if tab.get("id") is not None else ""
    return (
        f"{BROWSER_ELEMENT_HEADER}\n"
        "I picked this element in Chrome. Use it as context for my request "
        f"(call browser_inspect / browser_query{hint} if you need more detail).\n\n"
        f"{format_tab(tab)}\n"
        f"{format_element_detail(picked.get('element') or {})}"
    )


# ---------------------------------------------------------------------------- handlers


def _require_bridge(ctx: ExecutionContext) -> BrowserBridge:
    if ctx.bridge is None:
        raise BridgeError(
            "The Chrome browser bridge is off in this gemini-cli session "
            "(it was started with --no-bridge, or its localhost port was already in use)."
        )
    return ctx.bridge


def _get_tab_id(args: dict[str, Any]) -> int | None:
    raw = args.get("tab_id")
    if raw is None or raw == "":
        return None
    if isinstance(raw, bool):
        raise ValueError("Argument 'tab_id' must be an integer tab id from browser_tabs.")
    try:
        return int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError("Argument 'tab_id' must be an integer tab id from browser_tabs.") from exc


def _call(ctx: ExecutionContext, method: str, params: dict[str, Any], timeout: float) -> Any:
    return _require_bridge(ctx).request(method, params, timeout=timeout)


def handle_browser_tabs(args: dict[str, Any], ctx: ExecutionContext) -> ToolExecutionOutput:
    try:
        url_filter = (get_str(args, "url_contains") or "").strip().lower()
        res = _call(ctx, "tabs.list", {}, timeout=10)
    except (ValueError, BridgeError) as exc:
        return fail(str(exc))

    tabs = res.get("tabs") or []
    default_id = res.get("default_tab_id")
    shown = [t for t in tabs if url_filter in str(t.get("url", "")).lower()] if url_filter else tabs
    header = f"{len(tabs)} Chrome tab(s)"
    if url_filter:
        header += f", {len(shown)} matching {_q(url_filter)}"
    lines = [f"{header}. * = default target of browser_* tools (active tab of the focused window)."]
    for t in shown:
        mark = "*" if t.get("id") == default_id else " "
        note = "" if t.get("scriptable", True) else "  (not inspectable by extensions)"
        lines.append(f"{mark} [{t.get('id')}] {_q(t.get('title') or '')} {t.get('url') or ''}{note}")
    return ToolExecutionOutput(ok=True, output="\n".join(lines), data=res)


def handle_browser_query(args: dict[str, Any], ctx: ExecutionContext) -> ToolExecutionOutput:
    try:
        params: dict[str, Any] = {
            "selector": get_str(args, "selector", required=True),
            "limit": get_int(args, "limit", 20, minimum=1, maximum=50),
            "visible_only": get_bool(args, "visible_only", False),
        }
        tab_id = _get_tab_id(args)
        if tab_id is not None:
            params["tab_id"] = tab_id
        res = _call(ctx, "dom.query", params, timeout=20)
    except (ValueError, BridgeError) as exc:
        return fail(str(exc))

    elements = res.get("elements") or []
    total = res.get("total", len(elements))
    matched = res.get("matched", total)
    summary = f"`{res.get('selector', params['selector'])}` matched {total} element(s)"
    if params["visible_only"]:
        summary += f", {matched} visible"
    if len(elements) < matched:
        summary += f"; showing first {len(elements)}"
    lines = [format_tab(res.get("tab")), summary + "."]
    lines.extend(format_element_summary(el) for el in elements)
    if elements:
        lines.append("Use browser_inspect with the same selector and an [index] for attributes, styles and HTML.")
    return ToolExecutionOutput(ok=True, output="\n".join(lines), data=res)


def handle_browser_inspect(args: dict[str, Any], ctx: ExecutionContext) -> ToolExecutionOutput:
    try:
        params: dict[str, Any] = {
            "selector": get_str(args, "selector", required=True),
            "index": get_int(args, "index", 0, minimum=0),
            "max_html_chars": get_int(args, "max_html_chars", 3000, minimum=200, maximum=20000),
        }
        styles = args.get("styles")
        if styles is not None:
            if not isinstance(styles, list) or not all(isinstance(s, str) for s in styles):
                raise ValueError("Argument 'styles' must be an array of CSS property names.")
            params["styles"] = styles[:40]
        tab_id = _get_tab_id(args)
        if tab_id is not None:
            params["tab_id"] = tab_id
        res = _call(ctx, "dom.inspect", params, timeout=20)
    except (ValueError, BridgeError) as exc:
        return fail(str(exc))

    head = f"Match {params['index'] + 1} of {res.get('total', '?')} for `{res.get('selector', params['selector'])}`"
    output = f"{format_tab(res.get('tab'))}\n{head}\n{format_element_detail(res.get('element') or {})}"
    return ToolExecutionOutput(ok=True, output=output, data=res)


def handle_browser_pick(args: dict[str, Any], ctx: ExecutionContext) -> ToolExecutionOutput:
    try:
        timeout_sec = get_int(args, "timeout_sec", 90, minimum=10, maximum=300)
        params: dict[str, Any] = {"timeout_ms": timeout_sec * 1000}
        tab_id = _get_tab_id(args)
        if tab_id is not None:
            params["tab_id"] = tab_id
        bridge = _require_bridge(ctx)
        # The extension enforces timeout_ms itself; the extra seconds let its answer arrive.
        res = bridge.request("dom.pick", params, timeout=timeout_sec + 5)
    except (ValueError, BridgeError) as exc:
        return fail(str(exc))

    bridge.last_picked = res
    output = (
        f"The user picked this element.\n{format_tab(res.get('tab'))}\n"
        f"{format_element_detail(res.get('element') or {})}"
    )
    return ToolExecutionOutput(ok=True, output=output, data=res)


BROWSER_TOOLS: list[ToolSpec] = [
    ToolSpec(
        name="browser_tabs",
        risk=RiskLevel.READ,
        description="List open Chrome tabs (id, title, URL) via the Win-Gemini Bridge extension. Call this first to get a tab_id.",
        parameters={"url_contains": "optional string filter on the URL"},
        handler=handle_browser_tabs,
    ),
    ToolSpec(
        name="browser_query",
        risk=RiskLevel.READ,
        description=(
            "Find elements in a Chrome tab by CSS selector. Returns each match's unique selector, text, "
            "key attributes, role/name, box and visibility. Password and hidden-field values are redacted."
        ),
        parameters={
            "selector": "CSS selector (required), e.g. 'button', 'form input', '[data-testid=submit]'",
            "tab_id": _TAB_ID_HELP,
            "limit": "int 1-50 (default 20)",
            "visible_only": "bool (default false)",
        },
        handler=handle_browser_query,
    ),
    ToolSpec(
        name="browser_inspect",
        risk=RiskLevel.READ,
        description=(
            "Inspect one element in a Chrome tab in depth: all attributes, computed styles, accessibility "
            "role/name, ancestors, children and sanitized outer HTML (scripts/secrets stripped)."
        ),
        parameters={
            "selector": "CSS selector (required)",
            "index": "int which match to inspect, 0-based (default 0)",
            "tab_id": _TAB_ID_HELP,
            "styles": "optional array of CSS property names (default: layout, color and font basics)",
            "max_html_chars": "int 200-20000 (default 3000)",
        },
        handler=handle_browser_inspect,
    ),
    ToolSpec(
        name="browser_pick",
        risk=RiskLevel.READ,
        description=(
            "Ask the user to click an element in Chrome (picker overlay; it follows them if they switch tabs) "
            "and return its full details. Use when the user says 'this button', 'that field', etc."
        ),
        parameters={
            "tab_id": "optional int: bring this tab to the front first",
            "timeout_sec": "int 10-300 (default 90)",
        },
        handler=handle_browser_pick,
    ),
]
