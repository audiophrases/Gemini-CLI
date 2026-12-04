"""Tests for Windows OS tools, secret redaction, and RelayRunner orchestration."""

import json
import os
from pathlib import Path

from win_gemini_cli.models import ApprovalMode, ExecutionContext, ToolCall
from win_gemini_cli.runner import RelayRunner
from win_gemini_cli.tools.desktop import handle_win_windows_list
from win_gemini_cli.tools.shell import handle_win_cmd, handle_win_powershell
from win_gemini_cli.tools.system import (
    handle_win_network,
    handle_win_processes,
    handle_win_registry_read,
    handle_win_services,
    handle_win_system_info,
)


def _ctx(tmp_path: Path) -> ExecutionContext:
    return ExecutionContext(
        cwd=tmp_path,
        captures_dir=tmp_path / ".relay_captures",
        session_dir=tmp_path / ".relay_logs",
    )


def test_powershell_and_cmd_execution(tmp_path: Path):
    ctx = _ctx(tmp_path)
    ps = handle_win_powershell({"command": "Write-Output 'hello-ps-utf8-€'"}, ctx)
    assert ps.ok
    assert "hello-ps-utf8-€" in ps.output

    cmd = handle_win_cmd({"command": "echo hello-cmd"}, ctx)
    assert cmd.ok
    assert "hello-cmd" in cmd.output


def test_system_info_masks_secrets(tmp_path: Path, monkeypatch):
    ctx = _ctx(tmp_path)
    monkeypatch.setenv("MY_DUMMY_API_KEY", "super-secret-value-123")
    info = handle_win_system_info({"include_env": True}, ctx)
    assert info.ok
    assert "MY_DUMMY_API_KEY=<REDACTED>" in info.output
    assert "super-secret-value-123" not in info.output


def test_windows_read_tools_smoke(tmp_path: Path):
    ctx = _ctx(tmp_path)

    procs = handle_win_processes({"limit": 5}, ctx)
    assert procs.ok
    assert "Processes (" in procs.output

    svcs = handle_win_services({"limit": 5}, ctx)
    assert svcs.ok
    assert "Services (" in svcs.output

    net = handle_win_network({"mode": "ports"}, ctx)
    assert net.ok
    assert "Listening TCP Ports" in net.output

    reg = handle_win_registry_read(
        {"hive": "HKLM", "subkey": r"SOFTWARE\Microsoft\Windows NT\CurrentVersion", "value_name": "ProductName"},
        ctx,
    )
    assert reg.ok
    assert "Windows" in reg.output

    wins = handle_win_windows_list({}, ctx)
    assert wins.ok


def test_relay_runner_batch_and_audit_log(tmp_path: Path):
    ctx = _ctx(tmp_path)
    (tmp_path / "sample.txt").write_text("hello world", encoding="utf-8")
    runner = RelayRunner(ctx=ctx, mode=ApprovalMode.TIERED)

    calls = [
        ToolCall(id="c1", tool="fs_read", args={"path": "sample.txt"}),
        ToolCall(id="c2", tool="fs_write", args={"path": "blocked.txt", "content": "nope"}),
        ToolCall(id="c3", tool="nonexistent_tool", args={}),
    ]

    outcomes = runner.execute_batch(calls, confirm_fn=lambda *_args: "no", thought="Testing batch")
    assert outcomes[0].status == "ok"
    assert "hello world" in outcomes[0].output
    assert outcomes[1].status == "denied"
    assert not (tmp_path / "blocked.txt").exists()
    assert outcomes[2].status == "error"

    lines = runner.log_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 3
    assert json.loads(lines[0])["status"] == "ok"
    assert json.loads(lines[1])["status"] == "denied"
