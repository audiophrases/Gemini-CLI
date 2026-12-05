"""Tests for safety assessment, risk policies, and dangerous command detection."""

from pathlib import Path

from win_gemini_cli.models import ApprovalMode, ExecutionContext, ToolCall
from win_gemini_cli.safety import assess_tool_call
from win_gemini_cli.tools import get_tool_map


def _ctx(tmp_path: Path) -> ExecutionContext:
    return ExecutionContext(
        cwd=tmp_path,
        captures_dir=tmp_path / ".relay_captures",
        session_dir=tmp_path / ".relay_logs",
    )


def test_auto_mode_asks_only_for_calls_with_a_warning(tmp_path: Path):
    ctx = _ctx(tmp_path)
    tools = get_tool_map()

    def asks(tool: str, **args) -> bool:
        return assess_tool_call(ToolCall(id="1", tool=tool, args=args), tools[tool], ApprovalMode.AUTO, set(), ctx).requires_prompt

    assert not asks("fs_write", path="notes.txt", content="x")
    assert not asks("win_powershell", command="Get-ChildItem")
    assert asks("win_powershell", command="Remove-Item build -Recurse")
    assert asks("fs_manage", action="delete", source="notes.txt", permanent=True)
    assert asks("win_kill_process", pid=1234, force=True)


def test_tiered_auto_approves_read_and_prompts_write(tmp_path: Path):
    tools = get_tool_map()
    ctx = _ctx(tmp_path)

    read_call = ToolCall(id="1", tool="fs_list", args={"path": str(tmp_path)})
    read_assess = assess_tool_call(read_call, tools["fs_list"], ApprovalMode.TIERED, set(), ctx)
    assert not read_assess.requires_prompt
    assert not read_assess.high_danger

    write_call = ToolCall(id="2", tool="fs_write", args={"path": str(tmp_path / "a.txt"), "content": "hi"})
    write_assess = assess_tool_call(write_call, tools["fs_write"], ApprovalMode.TIERED, set(), ctx)
    assert write_assess.requires_prompt
    assert write_assess.allow_session_trust
    assert write_assess.preview == "hi"


def test_ask_all_prompts_even_on_read(tmp_path: Path):
    tools = get_tool_map()
    ctx = _ctx(tmp_path)
    read_call = ToolCall(id="1", tool="fs_list", args={"path": str(tmp_path)})
    assess = assess_tool_call(read_call, tools["fs_list"], ApprovalMode.ASK_ALL, set(), ctx)
    assert assess.requires_prompt


def test_dangerous_shell_and_permanent_delete_flagged(tmp_path: Path):
    tools = get_tool_map()
    ctx = _ctx(tmp_path)

    ps_call = ToolCall(
        id="1",
        tool="win_powershell",
        args={"command": "Remove-Item C:/temp -Recurse -Force"},
    )
    ps_assess = assess_tool_call(ps_call, tools["win_powershell"], ApprovalMode.AUTO_SAFE, {"win_powershell"}, ctx)
    assert ps_assess.requires_prompt
    assert ps_assess.high_danger
    assert not ps_assess.allow_session_trust
    assert ps_assess.reasons

    del_call = ToolCall(
        id="2",
        tool="fs_manage",
        args={"action": "delete", "source": str(tmp_path / "x.txt"), "permanent": True},
    )
    del_assess = assess_tool_call(del_call, tools["fs_manage"], ApprovalMode.TIERED, {"fs_manage"}, ctx)
    assert del_assess.requires_prompt
    assert del_assess.high_danger
    assert not del_assess.allow_session_trust
