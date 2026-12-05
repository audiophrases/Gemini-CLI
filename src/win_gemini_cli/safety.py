"""Safety assessment, dangerous command/path detection, and interactive approval policy."""

from __future__ import annotations

import re
from dataclasses import dataclass

from .models import ApprovalMode, ExecutionContext, RiskLevel, ToolCall, ToolSpec
from .tools.common import resolve_windows_path
from .tools.filesystem import build_write_edit_preview
from .tools.git_tools import build_git_preview, get_current_branch

_DANGEROUS_COMMAND_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\b(format-volume|diskpart|bcdedit|cipher\s+/w)\b", re.IGNORECASE), "Disk/boot destructive system utility"),
    (re.compile(r"\b(stop-computer|restart-computer|shutdown(\.exe)?\s+/[sr])\b", re.IGNORECASE), "System shutdown/restart command"),
    (re.compile(r"\b(remove-item|rm|del|erase|rd|rmdir)\b.*(-recurse|-force|/s\b|/q\b)", re.IGNORECASE), "Recursive or forced deletion command"),
    (re.compile(r"\breg(\.exe)?\s+(delete|add)\b", re.IGNORECASE), "Windows Registry modification"),
    (re.compile(r"\b(set-executionpolicy|net\s+user|net\s+localgroup|takeown|icacls)\b", re.IGNORECASE), "Security/permissions/account modification"),
    (re.compile(r"\b(invoke-expression|iex)\b", re.IGNORECASE), "Dynamic PowerShell code evaluation (IEX)"),
    (re.compile(r"(c:\\windows|c:/windows|system32)", re.IGNORECASE), "Targets Windows system directory"),
]


@dataclass(slots=True)
class SafetyAssessment:
    """Risk evaluation for a single tool call."""

    requires_prompt: bool
    high_danger: bool
    allow_session_trust: bool
    reasons: list[str]
    preview: str | None = None


def assess_tool_call(
    call: ToolCall,
    spec: ToolSpec | None,
    mode: ApprovalMode,
    session_trusted_tools: set[str],
    ctx: ExecutionContext,
) -> SafetyAssessment:
    """Determine risk level, danger warnings, preview, and whether user approval is needed."""
    if spec is None:
        return SafetyAssessment(
            requires_prompt=False,
            high_danger=False,
            allow_session_trust=False,
            reasons=[f"Unknown tool '{call.tool}'"],
        )

    reasons: list[str] = []
    high_danger = False

    if spec.risk == RiskLevel.EXEC:
        cmd_text = str(call.args.get("command", ""))
        for pat, desc in _DANGEROUS_COMMAND_PATTERNS:
            if pat.search(cmd_text):
                high_danger = True
                reasons.append(desc)
        if call.tool == "win_kill_process" and call.args.get("force"):
            reasons.append("Force-terminates process without graceful shutdown")
        if call.tool == "git_push":
            if call.args.get("force_with_lease") is True:
                high_danger = True
                reasons.append("Uses --force-with-lease (rewrites remote branch history)")
            try:
                repo_dir = resolve_windows_path(
                    call.args.get("repo_path") if isinstance(call.args.get("repo_path"), str) else None,
                    ctx.cwd,
                    default=ctx.cwd,
                )
            except ValueError:
                repo_dir = ctx.cwd
            branch_name = str(call.args.get("branch") or get_current_branch(repo_dir) or "").lower()
            if branch_name in {"main", "master"}:
                reasons.append(f"Pushes directly to protected/primary branch '{branch_name}'")

    if call.tool == "fs_manage":
        action = str(call.args.get("action", "")).lower()
        src = str(call.args.get("source", ""))
        if action == "delete" and call.args.get("permanent") is True:
            high_danger = True
            reasons.append("Permanent deletion (bypasses Recycle Bin)")
        if re.search(r"(^[a-z]:[/\\]?$|windows[/\\]system32)", src, re.IGNORECASE):
            high_danger = True
            reasons.append("Targets drive root or Windows system path")

    if call.tool in {"fs_write", "fs_edit"}:
        target = str(call.args.get("path", ""))
        if re.search(r"(windows[/\\]system32|program files)", target, re.IGNORECASE):
            high_danger = True
            reasons.append("Writes inside protected Windows/Program Files location")

    preview = build_write_edit_preview(call.tool, call.args, ctx) or build_git_preview(call.tool, call.args, ctx)

    # Determine whether we prompt the user
    if high_danger:
        requires_prompt = True
    elif mode == ApprovalMode.ASK_ALL:
        requires_prompt = True
    elif mode == ApprovalMode.AUTO:
        # Any warning (a push to main, a forced kill, ...) still asks; everything else runs.
        requires_prompt = bool(reasons)
    elif mode == ApprovalMode.TIERED:
        if spec.risk == RiskLevel.READ:
            requires_prompt = False
        elif call.tool in session_trusted_tools:
            requires_prompt = False
        else:
            requires_prompt = True
    else:  # AUTO_SAFE
        if spec.risk == RiskLevel.READ or call.tool == "win_screenshot":
            requires_prompt = False
        elif call.tool in session_trusted_tools:
            requires_prompt = False
        else:
            requires_prompt = True

    allow_session_trust = (not high_danger) and (spec.risk != RiskLevel.EXEC)
    return SafetyAssessment(
        requires_prompt=requires_prompt,
        high_danger=high_danger,
        allow_session_trust=allow_session_trust,
        reasons=reasons,
        preview=preview,
    )
