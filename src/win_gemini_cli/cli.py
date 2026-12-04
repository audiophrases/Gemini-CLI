"""Interactive Windows Terminal UI and clipboard relay loop for Gemini Neon."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from rich import box
from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from . import __version__, clipboard
from .bridge import (
    DEFAULT_BRIDGE_PORT,
    DEFAULT_EXTENSION_ID,
    BrowserBridge,
    extension_origin,
)
from .models import ApprovalMode, ExecutionContext, RiskLevel, ToolCall, ToolSpec
from .protocol import (
    PROTOCOL_VERSION,
    build_bootstrap_prompt,
    format_parse_error,
    format_tool_results,
    parse_relay_message,
)
from .runner import RelayRunner
from .safety import SafetyAssessment
from .tools import get_all_tools
from .tools.browser import format_picked_element_message

if sys.platform == "win32":
    import msvcrt
else:
    msvcrt = None  # type: ignore[assignment]

console = Console()

_RISK_STYLES = {
    RiskLevel.READ: "bold green",
    RiskLevel.WRITE: "bold yellow",
    RiskLevel.DESKTOP: "bold cyan",
    RiskLevel.EXEC: "bold red",
}


def _configure_stdio_utf8() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _flush_keyboard_buffer() -> None:
    """Drain queued console keystrokes before displaying a safety confirmation prompt."""
    if msvcrt is None:
        return
    while msvcrt.kbhit():
        ch = msvcrt.getwch()
        if ch in ("\x00", "\xe0") and msvcrt.kbhit():
            msvcrt.getwch()


def _print_banner(
    ctx: ExecutionContext,
    mode: ApprovalMode,
    tool_count: int,
    auto_watch: bool,
    bridge: BrowserBridge | None,
) -> None:
    body = Text()
    body.append("Win-Gemini Clipboard Relay ", style="bold bright_cyan")
    body.append(f"v{__version__}", style="dim")
    body.append(f"  |  Protocol: {PROTOCOL_VERSION}\n", style="dim")
    body.append("Workspace (cwd): ", style="bold")
    body.append(f"{ctx.cwd.as_posix()}\n", style="bright_white")
    body.append("Approval mode: ", style="bold")
    body.append(f"{mode.value}", style="yellow")
    body.append("  |  Tools loaded: ", style="bold")
    body.append(f"{tool_count}", style="green")
    body.append("  |  Watch: ", style="bold")
    body.append("AUTO" if auto_watch else "MANUAL", style="bright_green" if auto_watch else "yellow")
    body.append("\nChrome bridge: ", style="bold")
    if bridge is not None:
        body.append(bridge.url, style="bright_white")
        body.append("  (waiting for the Win-Gemini Bridge extension)", style="dim")
    else:
        body.append("off", style="yellow")
    console.print(Panel(body, border_style="cyan", box=box.ROUNDED))


def _print_tools_table() -> None:
    table = Table(title="Windows OS Agentic Tools", box=box.SIMPLE_HEAVY, show_lines=False)
    table.add_column("Tool", style="bold cyan", no_wrap=True)
    table.add_column("Risk", no_wrap=True)
    table.add_column("Description")
    for spec in get_all_tools():
        style = _RISK_STYLES[spec.risk]
        table.add_row(spec.name, f"[{style}]{spec.risk.value.upper()}[/{style}]", spec.description)
    console.print(table)


def _print_shortcuts(auto_watch: bool) -> None:
    if auto_watch:
        console.print(
            "[dim]Shortcuts:[/dim] "
            r"[bold]\[t][/bold] new task  "
            r"[bold]\[p][/bold] process clipboard now  "
            r"[bold]\[m][/bold] paste manually  "
            r"[bold]\[b][/bold] copy bootstrap  "
            r"[bold]\[r][/bold] re-copy last  "
            r"[bold]\[i][/bold] copy screenshot  "
            r"[bold]\[e][/bold] copy picked element  "
            r"[bold]\[a][/bold] approval mode  "
            r"[bold]\[c][/bold] change cwd  "
            r"[bold]\[s][/bold] tools/stats  "
            r"[bold]\[h][/bold] help  "
            r"[bold]\[q][/bold] quit"
        )
    else:
        console.print(
            "[dim]Manual mode commands:[/dim] "
            "[bold]p[/bold] process clipboard, "
            "[bold]m[/bold] paste text, "
            "[bold]t[/bold] new task, "
            "[bold]b[/bold] bootstrap, "
            "[bold]r[/bold] re-copy, "
            "[bold]i[/bold] image, "
            "[bold]e[/bold] picked element, "
            "[bold]a[/bold] mode, "
            "[bold]c[/bold] cwd, "
            "[bold]s[/bold] stats, "
            "[bold]q[/bold] quit"
        )


def _print_picked_element(picked: dict) -> None:
    tab = picked.get("tab") or {}
    el = picked.get("element") or {}
    body = Text()
    body.append(f"<{el.get('tag', '?')}> ", style="bold cyan")
    body.append(f"{el.get('selector', '')}\n", style="bright_white")
    if el.get("text"):
        snippet = el["text"] if len(el["text"]) <= 160 else el["text"][:160] + "…"
        body.append(f"Text: {snippet}\n", style="white")
    body.append(f"Page: {tab.get('title') or ''} ", style="dim")
    body.append(f"{tab.get('url') or ''}\n", style="dim")
    body.append(r"Press [e] to copy it for Neon.", style="bold green")
    console.print(Panel(body, title="Element picked in Chrome", border_style="cyan", box=box.ROUNDED))


def _print_bridge_events(bridge: BrowserBridge | None) -> None:
    """Surface connection changes and picks queued by the browser bridge thread."""
    if bridge is None:
        return
    for event in bridge.poll_events():
        data = event.data
        if event.kind == "connected":
            console.print(
                f"[green]✓ Chrome extension connected[/green] [dim](Win-Gemini Bridge v{escape(str(data.get('extension_version')))})[/dim]"
            )
        elif event.kind == "disconnected":
            console.print("[yellow]Chrome extension disconnected.[/yellow]")
        elif event.kind == "element_picked":
            _print_picked_element(data)
        elif event.kind == "origin_rejected":
            origin = str(data.get("origin", "(none)"))
            console.print(f"[red]Browser bridge refused a connection from origin {escape(origin)}.[/red]")
            if origin.startswith("chrome-extension://"):
                console.print(
                    "[dim]If that is your Win-Gemini Bridge extension with a modified manifest key, restart with "
                    f"--bridge-allow-origin {escape(origin)}[/dim]"
                )
        elif event.kind == "busy_rejected":
            console.print(
                "[yellow]Another Chrome profile tried to connect to the browser bridge; "
                "only the first connected profile is served.[/yellow]"
            )
        elif event.kind == "protocol_mismatch":
            console.print(
                f"[red]Chrome extension speaks {escape(repr(data.get('protocol')))}, which this gemini-cli does not support. "
                "Reload the extension from this repo's chrome-extension/ folder.[/red]"
            )


def _prompt_confirmation(
    call: ToolCall,
    spec: ToolSpec,
    assessment: SafetyAssessment,
    index: int,
    total: int,
) -> str:
    """Display tool risk card and ask the user whether to approve execution."""
    _flush_keyboard_buffer()
    style = _RISK_STYLES[spec.risk]
    args_str = json.dumps(call.args, indent=2, ensure_ascii=False)

    content = Text()
    content.append(f"Call {index}/{total}: ", style="dim")
    content.append(f"{call.tool}", style="bold white")
    content.append("  [")
    content.append(spec.risk.value.upper(), style=style)
    content.append("]\n")
    if assessment.reasons:
        content.append("Warnings:\n", style="bold red")
        for r in assessment.reasons:
            content.append(f"  - {r}\n", style="red")
    content.append("Arguments:\n", style="bold")
    content.append(args_str, style="bright_white")
    if assessment.preview:
        content.append("\n\nPreview / Diff:\n", style="bold yellow")
        content.append(assessment.preview, style="white")

    border = "bold red" if assessment.high_danger else "yellow"
    title = "HIGH-RISK APPROVAL REQUIRED" if assessment.high_danger else "Tool Approval Required"
    console.print(Panel(content, title=title, border_style=border, box=box.ROUNDED))

    options = ["[y]es", "[n]o"]
    if assessment.allow_session_trust:
        options.append("[a]lways this tool")
    if total > 1 and index < total and not assessment.high_danger:
        options.append("[d]o rest of batch")
    prompt_str = f"Approve? ({', '.join(options)}) [y/N]: "

    try:
        raw = input(prompt_str).strip().lower()
    except (EOFError, KeyboardInterrupt):
        return "no"

    if raw in {"y", "yes"}:
        return "yes"
    if raw in {"a", "always"} and assessment.allow_session_trust:
        return "always"
    if raw in {"d", "batch", "all"} and total > 1 and not assessment.high_danger:
        return "batch"
    return "no"


def _handle_inbound_text(
    text: str,
    runner: RelayRunner,
    relay_state: clipboard.ClipboardRelayState,
    force: bool = False,
) -> None:
    parsed = parse_relay_message(text)
    if parsed.kind == "ignored":
        if force:
            console.print("[yellow]Clipboard text does not contain a Win-Gemini tool_calls JSON block.[/yellow]")
        else:
            console.print("[dim]Clipboard updated (plain text, no tool_calls JSON — still watching).[/dim]")
        return

    relay_state.mark_processed(text)

    if parsed.kind == "parse_error":
        err = parsed.error or "Unknown JSON parse error"
        console.print(Panel(err, title="Neon JSON Parse Error", border_style="red"))
        correction = format_parse_error(err)
        relay_state.publish_outbound(correction)
        console.print("[yellow]Copied self-correction block to clipboard — paste into Neon with Ctrl+V.[/yellow]")
        return

    if parsed.kind == "final_answer":
        ans = parsed.final_answer or ""
        console.print(Panel(ans, title="Gemini Neon Final Answer", border_style="green"))
        return

    # parsed.kind == "tool_calls"
    if parsed.thought:
        console.print(f"[bold cyan]Neon thought:[/bold cyan] {parsed.thought}")
    for warn in parsed.warnings:
        console.print(f"[yellow]Parser note:[/yellow] {warn}")

    # Log auto-approved calls cleanly
    for c in parsed.tool_calls:
        spec = runner.tool_map.get(c.tool)
        if spec and spec.risk == RiskLevel.READ and runner.mode != ApprovalMode.ASK_ALL:
            console.print(f"  [green]▶ auto-run[/green] [bold]{c.tool}[/bold] {json.dumps(c.args, ensure_ascii=False)}")
            if c.tool == "browser_pick":
                console.print("    [cyan]Waiting for you to click an element in Chrome (Esc in the page cancels)…[/cyan]")

    outcomes = runner.execute_batch(parsed.tool_calls, confirm_fn=_prompt_confirmation, thought=parsed.thought)

    summary_table = Table(box=box.SIMPLE, show_header=True)
    summary_table.add_column("ID", style="dim")
    summary_table.add_column("Tool", style="bold")
    summary_table.add_column("Status")
    summary_table.add_column("Time", justify="right")
    for out in outcomes:
        st_color = {"ok": "green", "error": "red", "denied": "yellow"}[out.status]
        summary_table.add_row(
            out.call.id,
            out.call.tool,
            f"[{st_color}]{out.status.upper()}[/{st_color}]",
            f"{out.duration_ms}ms",
        )
    console.print(summary_table)

    result_block = format_tool_results(outcomes, runner.ctx)
    try:
        relay_state.publish_outbound(result_block)
        console.print(
            rf"[bold green]✓ Copied \[WINDOWS TOOL RESULT] ({len(result_block)} chars) to clipboard — "
            "switch to Chrome (Neon) and press Ctrl+V![/bold green]"
        )
    except clipboard.ClipboardError as exc:
        console.print(f"[red]Clipboard write failed: {exc}[/red]")
        console.print(Panel(result_block, title="Copy Manually", border_style="yellow"))

    if any(out.artifacts for out in outcomes):
        console.print(
            r"[cyan]Screenshot saved! Press [bold]\[i][/bold] to copy the PNG image to clipboard for Neon, "
            r"then [bold]\[r][/bold] to put the text tool result back on clipboard.[/cyan]"
        )


def _format_followup_task(task: str, ctx: ExecutionContext) -> str:
    return (
        f"[USER TASK | {PROTOCOL_VERSION}]\n"
        f"cwd: `{ctx.cwd.as_posix()}`\n\n"
        f"{task.strip()}\n\n"
        f'Remember: emit a fenced `json` block (`"protocol": "{PROTOCOL_VERSION}"`, `"tool_calls": [...]`) '
        "using forward slashes `C:/...` to inspect or act on Windows."
    )


def _read_multiline_from_stdin() -> str:
    console.print("[cyan]Paste Neon's response below. Type [bold]END[/bold] on its own line when finished:[/cyan]")
    lines: list[str] = []
    while True:
        try:
            line = input()
        except EOFError:
            break
        if line.strip() == "END":
            break
        lines.append(line)
    return "\n".join(lines)


def _cycle_mode(current: ApprovalMode) -> ApprovalMode:
    order = [ApprovalMode.TIERED, ApprovalMode.ASK_ALL, ApprovalMode.AUTO_SAFE]
    idx = (order.index(current) + 1) % len(order)
    return order[idx]


def _handle_command_action(
    key: str,
    runner: RelayRunner,
    relay_state: clipboard.ClipboardRelayState,
    auto_watch: bool,
) -> bool:
    """Handle one interactive shortcut command. Returns False to quit."""
    if key == "q":
        return False

    if key in {"h", "?"}:
        _print_shortcuts(auto_watch)
        console.print(f"[dim]Audit log: {runner.log_path.as_posix()}[/dim]")
        return True

    if key == "s":
        _print_tools_table()
        console.print(
            f"[bold]Session Stats:[/bold] turns={runner.total_turns}, calls={runner.total_calls}, "
            f"denied={runner.total_denied}, errors={runner.total_errors}, "
            f"trusted_tools={sorted(runner.session_trusted_tools) or 'none'}"
        )
        bridge = runner.ctx.bridge
        if bridge is None:
            console.print("[bold]Chrome bridge:[/bold] off")
        elif bridge.is_connected:
            info = bridge.client_info or {}
            console.print(
                f"[bold]Chrome bridge:[/bold] {bridge.url} [green]connected[/green] "
                f"(extension v{escape(str(info.get('extension_version')))})"
            )
        else:
            console.print(f"[bold]Chrome bridge:[/bold] {bridge.url} [yellow]waiting for extension[/yellow]")
        console.print(f"[dim]Log file: {runner.log_path.as_posix()}[/dim]")
        return True

    if key == "t":
        _flush_keyboard_buffer()
        task = input("Task / follow-up for Neon (blank to cancel): ").strip()
        if task:
            payload = _format_followup_task(task, runner.ctx)
            relay_state.publish_outbound(payload)
            console.print("[green]✓ Copied task prompt to clipboard — paste into Neon with Ctrl+V![/green]")
        return True

    if key == "b":
        _flush_keyboard_buffer()
        task = input("Optional initial task for bootstrap (Enter to skip): ").strip()
        prompt = build_bootstrap_prompt(get_all_tools(), runner.ctx, task=task or None)
        relay_state.publish_outbound(prompt)
        console.print("[green]✓ Copied full Bootstrap Prompt to clipboard — paste into a new Neon chat![/green]")
        return True

    if key == "r":
        if not relay_state.last_outbound_text:
            console.print("[yellow]Nothing outbound has been copied yet in this session.[/yellow]")
        else:
            relay_state.publish_outbound(relay_state.last_outbound_text)
            console.print("[green]✓ Re-copied last outbound message to clipboard.[/green]")
        return True

    if key == "i":
        if not runner.last_artifacts:
            console.print("[yellow]No screenshot captured yet in this session.[/yellow]")
            return True
        img_path = Path(runner.last_artifacts[-1])
        if not img_path.exists():
            console.print(f"[red]Artifact missing: {img_path}[/red]")
            return True
        clipboard.set_image_file(img_path)
        relay_state.sync_sequence()
        console.print(
            f"[green]✓ Copied screenshot image ({img_path.name}) to clipboard! "
            r"Paste into Neon with Ctrl+V, then press \[r] to restore text result.[/green]"
        )
        return True

    if key == "e":
        bridge = runner.ctx.bridge
        picked = bridge.last_picked if bridge is not None else None
        if not picked:
            console.print(
                "[yellow]No element picked yet. In Chrome, click the Win-Gemini Bridge icon → Pick an element "
                "(or press Alt+Shift+P).[/yellow]"
            )
            return True
        relay_state.publish_outbound(format_picked_element_message(picked))
        console.print("[green]✓ Copied picked element details to clipboard — paste into Neon with Ctrl+V![/green]")
        return True

    if key == "p":
        try:
            text = clipboard.get_text()
        except clipboard.ClipboardError as exc:
            console.print(f"[red]Clipboard error: {exc}[/red]")
            return True
        if not text:
            console.print("[yellow]Clipboard has no text right now.[/yellow]")
            return True
        _handle_inbound_text(text, runner, relay_state, force=True)
        return True

    if key == "m":
        _flush_keyboard_buffer()
        pasted = _read_multiline_from_stdin()
        if pasted.strip():
            _handle_inbound_text(pasted, runner, relay_state, force=True)
        return True

    if key == "a":
        runner.mode = _cycle_mode(runner.mode)
        console.print(f"[yellow]Approval mode changed to: {runner.mode.value}[/yellow]")
        return True

    if key == "c":
        _flush_keyboard_buffer()
        new_dir = input(f"New working directory (current: {runner.ctx.cwd}): ").strip().strip('"')
        if new_dir:
            p = Path(new_dir).expanduser().resolve()
            if p.is_dir():
                runner.ctx.cwd = p
                console.print(f"[green]✓ Changed active cwd to: {p.as_posix()}[/green]")
            else:
                console.print(f"[red]Directory not found: {p}[/red]")
        return True

    return True


def get_app_data_dir() -> Path:
    """Return user-scoped runtime directory outside target git repos."""
    override = os.environ.get("WIN_GEMINI_DATA_DIR")
    if override and override.strip():
        return Path(override).expanduser().resolve()
    local_app = os.environ.get("LOCALAPPDATA")
    if local_app and local_app.strip():
        return Path(local_app) / "win-gemini-cli"
    return Path.home() / ".win-gemini-cli"


def _find_install_source_dir(explicit: str | None = None) -> Path | None:
    if explicit:
        p = Path(explicit).expanduser().resolve()
        return p if (p / "install.bat").is_file() else None
    marker = get_app_data_dir() / "source_dir.txt"
    if marker.is_file():
        saved = Path(marker.read_text(encoding="utf-8").strip()).expanduser()
        if (saved / "install.bat").is_file():
            return saved
    repo_guess = Path(__file__).resolve().parents[2]
    if (repo_guess / "install.bat").is_file():
        return repo_guess
    return None


def _is_running_from_uv_tool_env() -> bool:
    norm = os.path.normcase(os.path.abspath(sys.prefix))
    return f"{os.sep}uv{os.sep}tools{os.sep}win-gemini-cli" in norm


def _run_self_update(source_arg: str | None) -> int:
    source_dir = _find_install_source_dir(source_arg)
    if source_dir is None:
        console.print(
            "[red]Could not locate install.bat source directory.[/red] "
            "Run [bold]install.bat --update[/bold] from the cloned folder or pass [bold]--source <path>[/bold]."
        )
        return 1
    installer = source_dir / "install.bat"
    console.print(f"[cyan]Running update from:[/cyan] {source_dir.as_posix()}")

    if not _is_running_from_uv_tool_env():
        proc = subprocess.run(["cmd.exe", "/c", str(installer), "--update", "--no-pause"])
        return proc.returncode

    # On Windows, running gemini-cli.exe locks uv\tools\win-gemini-cli\Scripts.
    # Pull git changes inline first, then hand off reinstall to a detached console after exit.
    if (source_dir / ".git").exists():
        pull = subprocess.run(["git", "-C", str(source_dir), "pull", "--ff-only"])
        if pull.returncode != 0:
            console.print("[red]git pull --ff-only failed. Resolve local changes first.[/red]")
            return pull.returncode

    cmd_body = f'timeout /t 1 /nobreak >nul & call "{installer}" --upgrade --no-pause || pause'
    subprocess.Popen(
        ["cmd.exe", "/c", "start", "Gemini-CLI Update", "cmd.exe", "/c", cmd_body],
        creationflags=getattr(subprocess, "DETACHED_PROCESS", 0),
    )
    console.print(
        "[green]Launched updater window so Windows unlocks gemini-cli.exe while refreshing the install.[/green]"
    )
    return 0


def run_interactive_relay(args: argparse.Namespace) -> int:
    if args.update:
        return _run_self_update(args.source)

    start_cwd = Path(args.cwd).expanduser().resolve()
    if not start_cwd.is_dir():
        console.print(f"[red]Invalid --cwd directory: {start_cwd}[/red]")
        return 2

    data_dir = get_app_data_dir()
    ctx = ExecutionContext(
        cwd=start_cwd,
        captures_dir=data_dir / "captures",
        session_dir=data_dir / "logs",
    )
    mode = ApprovalMode(args.mode)
    tools = get_all_tools()
    auto_watch = (not args.manual) and (msvcrt is not None) and sys.stdin.isatty()

    if args.print_tools:
        _print_tools_table()
        return 0

    if args.print_prompt:
        print(build_bootstrap_prompt(tools, ctx, task=args.task))
        return 0

    ctx.bridge = _start_bridge(args)
    try:
        return _run_relay_session(args, ctx, mode, tools, auto_watch)
    finally:
        # The bridge's connection threads are non-daemon: always stop it or the process cannot exit.
        if ctx.bridge is not None:
            ctx.bridge.stop()


def _start_bridge(args: argparse.Namespace) -> BrowserBridge | None:
    if args.no_bridge:
        return None
    origins = {extension_origin(DEFAULT_EXTENSION_ID), *args.bridge_allow_origin}
    bridge = BrowserBridge(port=args.bridge_port, allowed_origins=origins)
    try:
        bridge.start()
    except OSError as exc:
        console.print(
            f"[yellow]Chrome bridge off: cannot listen on 127.0.0.1:{args.bridge_port} "
            f"({exc.strerror or exc}). Is another gemini-cli already running? "
            "Use --bridge-port to pick another port (and set the same port in the extension popup).[/yellow]"
        )
        return None
    return bridge


def _run_relay_session(
    args: argparse.Namespace,
    ctx: ExecutionContext,
    mode: ApprovalMode,
    tools: list[ToolSpec],
    auto_watch: bool,
) -> int:
    _print_banner(ctx, mode, len(tools), auto_watch, ctx.bridge)

    runner = RelayRunner(ctx=ctx, mode=mode)
    relay_state = clipboard.ClipboardRelayState()

    initial_task = args.task
    if initial_task is None and not args.no_clipboard_init and sys.stdin.isatty():
        console.print(
            "[bold]Step 1:[/bold] Enter your first task for Gemini Neon "
            "(or press [bold]Enter[/bold] to copy just the system prompt):"
        )
        try:
            initial_task = input("> ").strip() or None
        except (EOFError, KeyboardInterrupt):
            return 0

    if not args.no_clipboard_init:
        bootstrap = build_bootstrap_prompt(tools, ctx, task=initial_task)
        try:
            relay_state.publish_outbound(bootstrap)
            console.print(
                f"[bold green]✓ Bootstrap prompt ({len(bootstrap)} chars) copied to Windows clipboard![/bold green]\n"
                "[bold]Step 2:[/bold] Switch to [cyan]Chrome -> gemini.google.com (Neon)[/cyan] and press [bold]Ctrl+V[/bold].\n"
                "[bold]Step 3:[/bold] When Neon replies with a JSON tool call, click [bold]Copy[/bold] in Chrome."
            )
        except clipboard.ClipboardError as exc:
            console.print(f"[red]Failed copying bootstrap prompt: {exc}[/red]")

    _print_shortcuts(auto_watch)
    if auto_watch:
        console.print(r"[dim]Listening to Windows clipboard changes (Ctrl+C or \[q] to quit)...[/dim]")
        try:
            while True:
                _print_bridge_events(ctx.bridge)
                new_text = relay_state.poll_new_text()
                if new_text is not None:
                    _handle_inbound_text(new_text, runner, relay_state, force=False)
                if msvcrt is not None and msvcrt.kbhit():
                    ch = msvcrt.getwch()
                    if ch in ("\x00", "\xe0"):
                        if msvcrt.kbhit():
                            msvcrt.getwch()
                        continue
                    if not _handle_command_action(ch.lower(), runner, relay_state, auto_watch):
                        break
                time.sleep(0.15)
        except KeyboardInterrupt:
            pass
    else:
        try:
            while True:
                _print_bridge_events(ctx.bridge)
                cmd = input("relay [p/m/t/b/r/i/e/a/c/s/h/q]> ").strip().lower()
                if not cmd:
                    continue
                if not _handle_command_action(cmd[0], runner, relay_state, auto_watch=False):
                    break
        except (EOFError, KeyboardInterrupt):
            pass

    console.print("\n[dim]Relay session closed.[/dim]")
    return 0


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="gemini-cli",
        description="Zero-API-Key Windows OS agentic clipboard relay CLI for Gemini Neon (gemini.google.com).",
    )
    parser.add_argument("-t", "--task", default=None, help="Initial task to embed into the Neon bootstrap prompt.")
    parser.add_argument("--cwd", default=str(Path.cwd()), help="Initial working directory for Windows tools.")
    parser.add_argument(
        "--mode",
        choices=[m.value for m in ApprovalMode],
        default=ApprovalMode.TIERED.value,
        help="Tool approval policy: tiered (default), ask-all, or auto-safe.",
    )
    parser.add_argument("--manual", action="store_true", help="Disable clipboard auto-watch and prompt manually.")
    parser.add_argument(
        "--no-clipboard-init",
        action="store_true",
        help="Do not automatically overwrite the clipboard with the bootstrap prompt on startup.",
    )
    parser.add_argument(
        "--bridge-port",
        type=int,
        default=int(os.environ.get("WIN_GEMINI_BRIDGE_PORT") or DEFAULT_BRIDGE_PORT),
        help=f"Localhost port for the Chrome extension bridge (default {DEFAULT_BRIDGE_PORT}, env WIN_GEMINI_BRIDGE_PORT).",
    )
    parser.add_argument("--no-bridge", action="store_true", help="Do not start the Chrome extension bridge.")
    parser.add_argument(
        "--bridge-allow-origin",
        action="append",
        default=[],
        metavar="ORIGIN",
        help="Extra WebSocket origin allowed to connect, e.g. chrome-extension://<id> for a re-keyed extension.",
    )
    parser.add_argument("--print-tools", action="store_true", help="Print available Windows tools and exit.")
    parser.add_argument("--print-prompt", action="store_true", help="Print the Turn-0 bootstrap prompt and exit.")
    parser.add_argument("--update", action="store_true", help="Pull/reinstall latest gemini-cli via install.bat.")
    parser.add_argument("--source", default=None, help="Optional source directory for --update.")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser


def main(argv: list[str] | None = None) -> int:
    _configure_stdio_utf8()
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    return run_interactive_relay(args)


if __name__ == "__main__":
    raise SystemExit(main())
