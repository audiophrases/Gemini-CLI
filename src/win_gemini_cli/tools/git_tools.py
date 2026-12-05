"""Git inspection, commit, and push tools for Windows repositories."""

from __future__ import annotations

import os
import shutil
import subprocess
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryFile
from typing import Any

from ..models import ExecutionContext, RiskLevel, ToolExecutionOutput, ToolSpec
from .common import fail, get_bool, get_int, get_str, resolve_windows_path


def _run_git(args: list[str], cwd: Path, timeout_sec: int = 30, *, output_limit: int | None = None) -> tuple[int, str, str]:
    git_exe = shutil.which("git")
    if not git_exe:
        raise FileNotFoundError("Git executable ('git') was not found on PATH.")
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    # A history diff can span the whole repository. Spool it and read just the preview.
    output = nullcontext(None) if output_limit is None else TemporaryFile("w+", encoding="utf-8", errors="replace")
    with output as spool:
        proc = subprocess.run(
            [git_exe, *args], cwd=str(cwd), env=env, stdin=subprocess.DEVNULL,
            stdout=spool if spool is not None else subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace", timeout=timeout_sec,
        )
        if spool is not None:
            spool.seek(0)
            return proc.returncode, spool.read(output_limit + 1), proc.stderr
        return proc.returncode, proc.stdout, proc.stderr


def _resolve_repo_dir(args: dict[str, Any], ctx: ExecutionContext) -> Path:
    repo = resolve_windows_path(get_str(args, "repo_path"), ctx.cwd, default=ctx.cwd)
    if not repo.exists() or not repo.is_dir():
        raise ValueError(f"Repository path does not exist: {repo}")
    return repo


def get_current_branch(repo_dir: Path) -> str | None:
    """Return the active Git branch name (including unborn branches), or None if detached."""
    try:
        rc, out, _ = _run_git(["symbolic-ref", "--short", "HEAD"], repo_dir, timeout_sec=10)
        if rc == 0 and out.strip():
            return out.strip()
        rc, out, _ = _run_git(["rev-parse", "--abbrev-ref", "HEAD"], repo_dir, timeout_sec=10)
        if rc == 0:
            name = out.strip()
            return None if not name or name == "HEAD" else name
    except Exception:
        return None
    return None


def build_git_preview(call_tool: str, args: dict[str, Any], ctx: ExecutionContext) -> str | None:
    """Return a concise pre-approval status/branch preview for git_commit and git_push."""
    try:
        repo = _resolve_repo_dir(args, ctx)
        if call_tool == "git_commit":
            rc, out, _ = _run_git(["status", "-sb"], repo, timeout_sec=10)
            msg = get_str(args, "message") or ""
            preview_lines = [f"Commit message: {msg}"]
            if rc == 0 and out.strip():
                preview_lines.append(out.strip()[:1200])
            return "\n".join(preview_lines)
        if call_tool == "git_push":
            branch = get_str(args, "branch") or get_current_branch(repo) or "(current)"
            remote = get_str(args, "remote", "origin") or "origin"
            rc, out, _ = _run_git(["log", "--oneline", "-n", "3"], repo, timeout_sec=10)
            lines = [f"Target: {remote} / {branch}"]
            if rc == 0 and out.strip():
                lines.append("Latest commits:\n" + out.strip())
            return "\n".join(lines)
    except Exception:
        return None
    return None


def handle_git_status(args: dict[str, Any], ctx: ExecutionContext) -> ToolExecutionOutput:
    try:
        repo = _resolve_repo_dir(args, ctx)
        rc, out, err = _run_git(["status", "-sb"], repo, timeout_sec=15)
    except (ValueError, FileNotFoundError, subprocess.TimeoutExpired) as exc:
        return fail(str(exc))

    if rc != 0:
        return fail((err or out).strip() or f"git status exited with code {rc}")
    return ToolExecutionOutput(ok=True, output=f"Repo: {repo.as_posix()}\n{out.strip()}")


def handle_git_diff(args: dict[str, Any], ctx: ExecutionContext) -> ToolExecutionOutput:
    try:
        repo = _resolve_repo_dir(args, ctx)
        staged = get_bool(args, "staged", False)
        path_filter = get_str(args, "path")
        max_lines = get_int(args, "max_lines", 350, minimum=10, maximum=2000)
    except ValueError as exc:
        return fail(str(exc))

    cmd = ["diff"]
    if staged:
        cmd.append("--cached")
    if path_filter:
        cmd.extend(["--", path_filter])

    try:
        rc, out, err = _run_git(cmd, repo, timeout_sec=20)
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        return fail(str(exc))

    if rc != 0:
        return fail((err or out).strip() or f"git diff exited with code {rc}")
    if not out.strip():
        scope = "staged" if staged else "unstaged"
        return ToolExecutionOutput(ok=True, output=f"No {scope} changes in {repo.as_posix()}.")

    lines = out.splitlines()
    if len(lines) > max_lines:
        shown = "\n".join(lines[:max_lines])
        return ToolExecutionOutput(
            ok=True,
            output=f"{shown}\n\n[truncated diff: showed {max_lines} of {len(lines)} lines]",
        )
    return ToolExecutionOutput(ok=True, output=out.rstrip())


def handle_git_log(args: dict[str, Any], ctx: ExecutionContext) -> ToolExecutionOutput:
    try:
        repo = _resolve_repo_dir(args, ctx)
        limit = get_int(args, "limit", 10, minimum=1, maximum=50)
    except ValueError as exc:
        return fail(str(exc))

    try:
        rc, out, err = _run_git(["log", f"-n{limit}", "--oneline", "--decorate"], repo, timeout_sec=15)
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        return fail(str(exc))

    if rc != 0:
        return fail((err or out).strip() or f"git log exited with code {rc}")
    return ToolExecutionOutput(ok=True, output=out.strip() or "(no commits)")


def handle_git_commit(args: dict[str, Any], ctx: ExecutionContext) -> ToolExecutionOutput:
    try:
        repo = _resolve_repo_dir(args, ctx)
        message = get_str(args, "message", required=True) or ""
        stage_all = get_bool(args, "all", False)
    except ValueError as exc:
        return fail(str(exc))

    raw_paths = args.get("paths")
    paths: list[str] = []
    if raw_paths is not None:
        if not isinstance(raw_paths, list) or not all(isinstance(p, str) and p.strip() for p in raw_paths):
            return fail("Argument 'paths' must be a list of non-empty path strings.")
        paths = [p.strip() for p in raw_paths]

    try:
        if stage_all:
            rc, out, err = _run_git(["add", "-A"], repo, timeout_sec=20)
            if rc != 0:
                return fail((err or out).strip() or "git add -A failed.")
        elif paths:
            rc, out, err = _run_git(["add", "--", *paths], repo, timeout_sec=20)
            if rc != 0:
                return fail((err or out).strip() or "git add failed.")

        rc, out, err = _run_git(["commit", "-m", message.strip()], repo, timeout_sec=30)
        combined = (out + "\n" + err).strip()
        if rc != 0:
            return fail(combined or f"git commit exited with code {rc}")
        return ToolExecutionOutput(ok=True, output=combined)
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        return fail(str(exc))


def handle_git_push(args: dict[str, Any], ctx: ExecutionContext) -> ToolExecutionOutput:
    try:
        repo = _resolve_repo_dir(args, ctx)
        remote = get_str(args, "remote", "origin") or "origin"
        branch = get_str(args, "branch")
        set_upstream = get_bool(args, "set_upstream", False)
        force_with_lease = get_bool(args, "force_with_lease", False)
    except ValueError as exc:
        return fail(str(exc))

    target_branch = branch or get_current_branch(repo)
    if not target_branch:
        return fail("Could not determine current branch (HEAD may be detached). Pass 'branch' explicitly.")

    cmd = ["push"]
    if set_upstream:
        cmd.append("-u")
    if force_with_lease:
        cmd.append("--force-with-lease")
    cmd.extend([remote, target_branch])

    try:
        rc, out, err = _run_git(cmd, repo, timeout_sec=60)
        combined = (out + "\n" + err).strip()
        if rc != 0:
            return fail(combined or f"git push exited with code {rc}")
        return ToolExecutionOutput(ok=True, output=combined or f"Pushed {target_branch} to {remote}.")
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        return fail(str(exc))


GIT_TOOLS: list[ToolSpec] = [
    ToolSpec(
        name="git_status",
        risk=RiskLevel.READ,
        description="Show branch, tracking status and changed files.",
        parameters={"repo_path": "path=cwd"},
        handler=handle_git_status,
    ),
    ToolSpec(
        name="git_diff",
        risk=RiskLevel.READ,
        description="Show unstaged or staged changes.",
        parameters={
            "repo_path": "path=cwd",
            "staged": "bool=false",
            "path": "optional relative path",
            "max_lines": "int=350",
        },
        handler=handle_git_diff,
    ),
    ToolSpec(
        name="git_log",
        risk=RiskLevel.READ,
        description="List recent commits.",
        parameters={
            "repo_path": "path=cwd",
            "limit": "int=10 (1-50)",
        },
        handler=handle_git_log,
    ),
    ToolSpec(
        name="git_commit",
        risk=RiskLevel.WRITE,
        description="Commit staged changes. Use paths or all to stage first.",
        parameters={
            "message": "string",
            "paths": "optional list[string]",
            "all": "bool=false",
            "repo_path": "path=cwd",
        },
        handler=handle_git_commit,
    ),
    ToolSpec(
        name="git_push",
        risk=RiskLevel.EXEC,
        description="Push a branch to a remote.",
        parameters={
            "remote": "string='origin'",
            "branch": "string=current branch",
            "set_upstream": "bool=false",
            "force_with_lease": "bool=false",
            "repo_path": "path=cwd",
        },
        handler=handle_git_push,
    ),
]
