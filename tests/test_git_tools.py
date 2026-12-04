"""Tests for dedicated Git tools and Git safety assessments."""

import subprocess
from pathlib import Path

from win_gemini_cli.models import ApprovalMode, ExecutionContext, ToolCall
from win_gemini_cli.safety import assess_tool_call
from win_gemini_cli.tools import get_tool_map
from win_gemini_cli.tools.git_tools import (
    handle_git_commit,
    handle_git_diff,
    handle_git_log,
    handle_git_push,
    handle_git_status,
)


def _git(args: list[str], cwd: Path) -> None:
    subprocess.run(["git", *args], cwd=str(cwd), check=True, capture_output=True, text=True)


def _ctx(repo: Path, tmp_path: Path) -> ExecutionContext:
    return ExecutionContext(
        cwd=repo,
        captures_dir=tmp_path / "captures",
        session_dir=tmp_path / "logs",
    )


def test_git_status_diff_commit_log_and_push_to_bare_remote(tmp_path: Path):
    remote = tmp_path / "remote.git"
    repo = tmp_path / "work"
    remote.mkdir()
    repo.mkdir()

    _git(["init", "--bare"], remote)
    _git(["init", "-b", "main"], repo)
    _git(["config", "user.name", "Test User"], repo)
    _git(["config", "user.email", "test@example.com"], repo)
    _git(["remote", "add", "origin", str(remote)], repo)

    (repo / "app.py").write_text("print('v1')\n", encoding="utf-8")
    ctx = _ctx(repo, tmp_path)

    st = handle_git_status({}, ctx)
    assert st.ok
    assert "app.py" in st.output

    c1 = handle_git_commit({"message": "Initial commit", "paths": ["app.py"]}, ctx)
    assert c1.ok

    (repo / "app.py").write_text("print('v2')\n", encoding="utf-8")
    df = handle_git_diff({}, ctx)
    assert df.ok
    assert "+print('v2')" in df.output

    c2 = handle_git_commit({"message": "Update to v2", "all": True}, ctx)
    assert c2.ok

    lg = handle_git_log({"limit": 5}, ctx)
    assert lg.ok
    assert "Update to v2" in lg.output
    assert "Initial commit" in lg.output

    ps = handle_git_push({"remote": "origin", "branch": "main", "set_upstream": True}, ctx)
    assert ps.ok


def test_git_safety_preview_and_force_push_warning(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(["init", "-b", "main"], repo)
    _git(["config", "user.name", "Test User"], repo)
    _git(["config", "user.email", "test@example.com"], repo)
    (repo / "f.txt").write_text("hi\n", encoding="utf-8")

    tools = get_tool_map()
    ctx = _ctx(repo, tmp_path)

    commit_call = ToolCall(id="1", tool="git_commit", args={"message": "Add f.txt", "all": True})
    commit_assess = assess_tool_call(commit_call, tools["git_commit"], ApprovalMode.TIERED, set(), ctx)
    assert commit_assess.requires_prompt
    assert commit_assess.preview is not None
    assert "Add f.txt" in commit_assess.preview

    push_call = ToolCall(id="2", tool="git_push", args={"force_with_lease": True})
    push_assess = assess_tool_call(push_call, tools["git_push"], ApprovalMode.TIERED, set(), ctx)
    assert push_assess.requires_prompt
    assert push_assess.high_danger
    assert not push_assess.allow_session_trust
    assert any("force-with-lease" in r for r in push_assess.reasons)
    assert any("main" in r for r in push_assess.reasons)
