"""Windows system inspection, processes, services, network, installed apps, and registry tools."""

from __future__ import annotations

import ctypes
import json
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from ..models import ExecutionContext, RiskLevel, ToolExecutionOutput, ToolSpec
from .common import fail, get_bool, get_int, get_str, mask_if_secret
from .shell import execute_powershell


def _is_admin() -> bool:
    if sys.platform != "win32":
        return False
    try:
        return bool(ctypes.WinDLL("shell32").IsUserAnAdmin())
    except OSError:
        return False


def _run_ps_json(ps_script: str, cwd: Path, timeout_sec: int = 20) -> Any:
    rc, out, err, _ = execute_powershell(ps_script, cwd=cwd, timeout_sec=timeout_sec)
    if rc != 0:
        raise RuntimeError(err.strip() or f"PowerShell exited with code {rc}")
    text = out.strip()
    if not text:
        return []
    return json.loads(text)


def handle_win_system_info(args: dict[str, Any], ctx: ExecutionContext) -> ToolExecutionOutput:
    include_env = get_bool(args, "include_env", False)

    lines = [
        f"OS: {platform.platform()}",
        f"Machine/Arch: {platform.machine()} | Python: {platform.python_version()}",
        f"Hostname: {os.environ.get('COMPUTERNAME', platform.node())} | User: {os.environ.get('USERNAME', 'unknown')}",
        f"Admin elevated: {_is_admin()}",
        f"Active CWD: {ctx.cwd.as_posix()}",
    ]

    try:
        usage = shutil.disk_usage(ctx.cwd)
        lines.append(
            f"Drive ({ctx.cwd.drive or '/'}): {usage.free / (1024**3):.1f} GB free / {usage.total / (1024**3):.1f} GB total"
        )
    except OSError:
        pass

    ps_info = r"""
$os = Get-CimInstance Win32_OperatingSystem
$cpu = Get-CimInstance Win32_Processor | Select-Object -First 1
$bat = Get-CimInstance Win32_Battery -ErrorAction SilentlyContinue | Select-Object -First 1
$uptime = (Get-Date) - $os.LastBootUpTime
[PSCustomObject]@{
    Caption = $os.Caption
    Build = $os.BuildNumber
    TotalMemGB = [math]::Round($os.TotalVisibleMemorySize / 1MB, 2)
    FreeMemGB = [math]::Round($os.FreePhysicalMemory / 1MB, 2)
    CpuName = $cpu.Name
    LogicalCores = $cpu.NumberOfLogicalProcessors
    UptimeHours = [math]::Round($uptime.TotalHours, 1)
    BatteryPct = if ($bat) { $bat.EstimatedChargeRemaining } else { $null }
} | ConvertTo-Json -Compress
"""
    try:
        data = _run_ps_json(ps_info, ctx.cwd, timeout_sec=15)
        if isinstance(data, dict):
            lines.extend(
                [
                    f"Windows Edition: {data.get('Caption')} (Build {data.get('Build')})",
                    f"CPU: {data.get('CpuName')} ({data.get('LogicalCores')} logical cores)",
                    f"Memory: {data.get('FreeMemGB')} GB free / {data.get('TotalMemGB')} GB total",
                    f"Uptime: {data.get('UptimeHours')} hours",
                ]
            )
            if data.get("BatteryPct") is not None:
                lines.append(f"Battery: {data.get('BatteryPct')}%")
    except Exception as exc:
        lines.append(f"(Extended WMI/CIM info unavailable: {exc})")

    if include_env:
        lines.append("\nEnvironment Variables (secrets redacted):")
        for k in sorted(os.environ):
            lines.append(f"  {k}={mask_if_secret(k, os.environ[k])[:200]}")

    return ToolExecutionOutput(ok=True, output="\n".join(lines))


def handle_win_processes(args: dict[str, Any], ctx: ExecutionContext) -> ToolExecutionOutput:
    try:
        name_filter = get_str(args, "filter")
        sort_by = (get_str(args, "sort_by", "memory") or "memory").lower()
        limit = get_int(args, "limit", 35, minimum=1, maximum=200)
    except ValueError as exc:
        return fail(str(exc))

    sort_prop = {"memory": "WorkingSet64", "cpu": "CPU", "name": "ProcessName"}.get(sort_by)
    if not sort_prop:
        return fail("Argument 'sort_by' must be one of: memory, cpu, name.")

    descending = "$false" if sort_by == "name" else "$true"
    filter_clause = ""
    if name_filter:
        safe_filter = name_filter.replace("'", "''")
        filter_clause = f"| Where-Object {{ $_.ProcessName -like '*{safe_filter}*' -or $_.MainWindowTitle -like '*{safe_filter}*' }}"

    ps_script = f"""
@((Get-Process {filter_clause} | Sort-Object -Property {sort_prop} -Descending:{descending} | Select-Object -First {limit}) | ForEach-Object {{
    [PSCustomObject]@{{
        Id = $_.Id
        Name = $_.ProcessName
        MemMB = [math]::Round($_.WorkingSet64 / 1MB, 1)
        CpuSec = if ($null -ne $_.CPU) {{ [math]::Round($_.CPU, 1) }} else {{ 0 }}
        Title = $_.MainWindowTitle
    }}
}}) | ConvertTo-Json -Compress
"""
    try:
        items = _run_ps_json(ps_script, ctx.cwd)
    except Exception as exc:
        return fail(f"Failed querying processes: {exc}")

    if isinstance(items, dict):
        items = [items]
    rows = ["PID     MemMB    CPUs   Name                      WindowTitle"]
    for item in items:
        pid = str(item.get("Id", "")).ljust(6)
        mem = f"{item.get('MemMB', 0):>6.1f}"
        cpu = f"{item.get('CpuSec', 0):>7.1f}"
        name = str(item.get("Name", ""))[:24].ljust(24)
        title = str(item.get("Title", "") or "")[:50]
        rows.append(f"{pid}  {mem}  {cpu}  {name}  {title}".rstrip())

    return ToolExecutionOutput(ok=True, output=f"Processes ({len(items)} shown):\n" + "\n".join(rows))


def handle_win_kill_process(args: dict[str, Any], ctx: ExecutionContext) -> ToolExecutionOutput:
    pid = args.get("pid")
    name = get_str(args, "name")
    try:
        force = get_bool(args, "force", False)
        tree = get_bool(args, "tree", False)
    except ValueError as exc:
        return fail(str(exc))

    if pid is None and not name:
        return fail("Provide either 'pid' (integer) or 'name' (e.g. 'notepad.exe').")

    cmd = ["taskkill"]
    if pid is not None:
        try:
            pid_int = int(pid)
        except (TypeError, ValueError):
            return fail("Argument 'pid' must be an integer.")
        cmd.extend(["/PID", str(pid_int)])
    elif name:
        img = name if name.lower().endswith(".exe") else f"{name}.exe"
        cmd.extend(["/IM", img])

    if tree:
        cmd.append("/T")
    if force:
        cmd.append("/F")

    try:
        proc = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
        out = (proc.stdout + "\n" + proc.stderr).strip()
        if proc.returncode != 0:
            return fail(out or f"taskkill exited with code {proc.returncode}")
        return ToolExecutionOutput(ok=True, output=out or "Process terminated.")
    except OSError as exc:
        return fail(f"Failed running taskkill: {exc}")


def handle_win_services(args: dict[str, Any], ctx: ExecutionContext) -> ToolExecutionOutput:
    try:
        name_filter = get_str(args, "filter")
        status = (get_str(args, "status", "all") or "all").lower()
        limit = get_int(args, "limit", 50, minimum=1, maximum=250)
    except ValueError as exc:
        return fail(str(exc))

    if status not in {"all", "running", "stopped"}:
        return fail("Argument 'status' must be one of: all, running, stopped.")

    clauses: list[str] = []
    if status == "running":
        clauses.append("$_.Status -eq 'Running'")
    elif status == "stopped":
        clauses.append("$_.Status -eq 'Stopped'")
    if name_filter:
        safe = name_filter.replace("'", "''")
        clauses.append(f"($_.Name -like '*{safe}*' -or $_.DisplayName -like '*{safe}*')")
    where_block = f"| Where-Object {{ {' -and '.join(clauses)} }}" if clauses else ""

    ps_script = f"""
@(Get-Service {where_block} | Sort-Object Name | Select-Object -First {limit} | ForEach-Object {{
    [PSCustomObject]@{{
        Name = $_.Name
        Status = $_.Status.ToString()
        StartType = $_.StartType.ToString()
        DisplayName = $_.DisplayName
    }}
}}) | ConvertTo-Json -Compress
"""
    try:
        items = _run_ps_json(ps_script, ctx.cwd)
    except Exception as exc:
        return fail(f"Failed querying services: {exc}")

    if isinstance(items, dict):
        items = [items]
    rows = ["Status    StartType    Name                         DisplayName"]
    for item in items:
        st = str(item.get("Status", "")).ljust(8)
        start = str(item.get("StartType", "")).ljust(11)
        nm = str(item.get("Name", ""))[:28].ljust(28)
        dn = str(item.get("DisplayName", ""))[:50]
        rows.append(f"{st}  {start}  {nm}  {dn}")
    return ToolExecutionOutput(ok=True, output=f"Services ({len(items)} shown):\n" + "\n".join(rows))


def handle_win_network(args: dict[str, Any], ctx: ExecutionContext) -> ToolExecutionOutput:
    try:
        mode = (get_str(args, "mode", "ports") or "ports").lower()
        target = get_str(args, "target")
        port_filter = args.get("port")
    except ValueError as exc:
        return fail(str(exc))

    if mode not in {"ports", "adapters", "ping", "dns"}:
        return fail("Argument 'mode' must be one of: ports, adapters, ping, dns.")

    try:
        if mode == "ports":
            port_clause = f"| Where-Object {{ $_.LocalPort -eq {int(port_filter)} }}" if port_filter is not None else ""
            ps_script = f"""
$procs = @{{}}
Get-Process | ForEach-Object {{ $procs[$_.Id] = $_.ProcessName }}
@(Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue {port_clause} | Sort-Object LocalPort | Select-Object -First 80 | ForEach-Object {{
    [PSCustomObject]@{{
        Proto = 'TCP'
        LocalAddress = $_.LocalAddress
        LocalPort = $_.LocalPort
        PID = $_.OwningProcess
        Process = $procs[$_.OwningProcess]
    }}
}}) | ConvertTo-Json -Compress
"""
            items = _run_ps_json(ps_script, ctx.cwd)
            if isinstance(items, dict):
                items = [items]
            rows = ["Proto  LocalAddress             Port    PID     Process"]
            for it in items:
                addr = str(it.get("LocalAddress", ""))[:23].ljust(23)
                port = str(it.get("LocalPort", "")).ljust(6)
                pid = str(it.get("PID", "")).ljust(6)
                pname = str(it.get("Process") or "?")
                rows.append(f"TCP    {addr}  {port}  {pid}  {pname}")
            return ToolExecutionOutput(ok=True, output=f"Listening TCP Ports ({len(items)}):\n" + "\n".join(rows))

        if mode == "adapters":
            ps_script = """
@(Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue | Where-Object { $_.IPAddress -ne '127.0.0.1' } | ForEach-Object {
    [PSCustomObject]@{
        Interface = $_.InterfaceAlias
        IPv4 = $_.IPAddress
        Prefix = $_.PrefixLength
    }
}) | ConvertTo-Json -Compress
"""
            items = _run_ps_json(ps_script, ctx.cwd)
            if isinstance(items, dict):
                items = [items]
            rows = [f"- {it.get('Interface')}: {it.get('IPv4')}/{it.get('Prefix')}" for it in items]
            return ToolExecutionOutput(ok=True, output="IPv4 Adapters:\n" + ("\n".join(rows) if rows else "(none)"))

        if not target:
            return fail(f"Argument 'target' (hostname or IP) is required for mode='{mode}'.")

        safe_target = target.replace("'", "''")
        if mode == "dns":
            ps_script = f"Resolve-DnsName -Name '{safe_target}' -ErrorAction Stop | Select-Object Name,Type,IPAddress,NameHost | Format-Table -AutoSize | Out-String"
            rc, out, err, _ = execute_powershell(ps_script, ctx.cwd, timeout_sec=15)
            return ToolExecutionOutput(ok=(rc == 0), output=(out or err).strip())

        # ping
        proc = subprocess.run(
            ["ping", "-n", "3", target],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
        return ToolExecutionOutput(ok=(proc.returncode == 0), output=(proc.stdout + proc.stderr).strip())
    except Exception as exc:
        return fail(f"Network inspection failed: {exc}")


def handle_win_installed_apps(args: dict[str, Any], ctx: ExecutionContext) -> ToolExecutionOutput:
    try:
        query = get_str(args, "query", "") or ""
        limit = get_int(args, "limit", 50, minimum=1, maximum=200)
    except ValueError as exc:
        return fail(str(exc))

    safe_q = query.replace("'", "''")
    filter_expr = f"| Where-Object {{ $_.DisplayName -like '*{safe_q}*' }}" if safe_q else ""
    ps_script = f"""
$paths = @(
    'HKLM:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*',
    'HKLM:\\Software\\WOW6432Node\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*',
    'HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*'
)
@(Get-ItemProperty $paths -ErrorAction SilentlyContinue |
    Where-Object {{ $_.DisplayName }} {filter_expr} |
    Sort-Object DisplayName -Unique |
    Select-Object -First {limit} |
    ForEach-Object {{
        [PSCustomObject]@{{
            Name = $_.DisplayName
            Version = $_.DisplayVersion
            Publisher = $_.Publisher
        }}
    }}) | ConvertTo-Json -Compress
"""
    try:
        items = _run_ps_json(ps_script, ctx.cwd, timeout_sec=20)
    except Exception as exc:
        return fail(f"Failed listing installed apps: {exc}")

    if isinstance(items, dict):
        items = [items]
    rows = [f"- {it.get('Name')} ({it.get('Version') or '?'}) — {it.get('Publisher') or 'Unknown'}" for it in items]
    return ToolExecutionOutput(
        ok=True,
        output=f"Installed Applications ({len(items)} matched):\n" + ("\n".join(rows) if rows else "(none matched)"),
    )


def handle_win_registry_read(args: dict[str, Any], ctx: ExecutionContext) -> ToolExecutionOutput:
    if sys.platform != "win32":
        return fail("Registry access is only available on Windows.")

    import winreg

    hives = {
        "HKCU": winreg.HKEY_CURRENT_USER,
        "HKEY_CURRENT_USER": winreg.HKEY_CURRENT_USER,
        "HKLM": winreg.HKEY_LOCAL_MACHINE,
        "HKEY_LOCAL_MACHINE": winreg.HKEY_LOCAL_MACHINE,
        "HKCR": winreg.HKEY_CLASSES_ROOT,
        "HKEY_CLASSES_ROOT": winreg.HKEY_CLASSES_ROOT,
        "HKU": winreg.HKEY_USERS,
        "HKEY_USERS": winreg.HKEY_USERS,
        "HKCC": winreg.HKEY_CURRENT_CONFIG,
        "HKEY_CURRENT_CONFIG": winreg.HKEY_CURRENT_CONFIG,
    }
    try:
        hive_name = (get_str(args, "hive", required=True) or "").upper()
        subkey = get_str(args, "subkey", required=True) or ""
        value_name = get_str(args, "value_name")
    except ValueError as exc:
        return fail(str(exc))

    root = hives.get(hive_name)
    if root is None:
        return fail("Argument 'hive' must be one of: HKCU, HKLM, HKCR, HKU, HKCC.")

    subkey_norm = subkey.lstrip("\\/").replace("/", "\\")
    try:
        with winreg.OpenKey(root, subkey_norm, 0, winreg.KEY_READ) as key:
            if value_name is not None:
                val, reg_type = winreg.QueryValueEx(key, value_name)
                safe_val = mask_if_secret(value_name, str(val))
                return ToolExecutionOutput(
                    ok=True,
                    output=f"{hive_name}\\{subkey_norm}\\{value_name} (type={reg_type}): {safe_val}",
                )

            num_subkeys, num_values, _ = winreg.QueryInfoKey(key)
            lines = [f"Registry Key: {hive_name}\\{subkey_norm} ({num_subkeys} subkeys, {num_values} values)"]
            if num_subkeys:
                lines.append("Subkeys:")
                for idx in range(min(num_subkeys, 50)):
                    lines.append(f"  [{winreg.EnumKey(key, idx)}]")
            if num_values:
                lines.append("Values:")
                for idx in range(min(num_values, 80)):
                    v_name, v_data, v_type = winreg.EnumValue(key, idx)
                    display_name = v_name or "(Default)"
                    safe_val = mask_if_secret(display_name, str(v_data))
                    lines.append(f"  {display_name} = {safe_val[:200]} (type={v_type})")
            return ToolExecutionOutput(ok=True, output="\n".join(lines))
    except FileNotFoundError:
        return fail(f"Registry key/value not found: {hive_name}\\{subkey_norm}")
    except PermissionError:
        return fail(f"Permission denied reading registry key: {hive_name}\\{subkey_norm}")
    except OSError as exc:
        return fail(f"Registry read failed: {exc}")


SYSTEM_TOOLS: list[ToolSpec] = [
    ToolSpec(
        name="win_system_info",
        risk=RiskLevel.READ,
        description="Inspect Windows OS build, CPU, RAM, disk space, uptime, battery, and optional redacted env vars.",
        parameters={"include_env": "bool (default false)"},
        handler=handle_win_system_info,
    ),
    ToolSpec(
        name="win_processes",
        risk=RiskLevel.READ,
        description="List running Windows processes sorted by memory, CPU, or name.",
        parameters={
            "filter": "string substring filter on process or window title (optional)",
            "sort_by": "'memory'|'cpu'|'name' (default 'memory')",
            "limit": "int (default 35)",
        },
        handler=handle_win_processes,
    ),
    ToolSpec(
        name="win_kill_process",
        risk=RiskLevel.EXEC,
        description="Terminate a running process by PID or executable image name.",
        parameters={
            "pid": "int process ID (optional if name provided)",
            "name": "string image name, e.g. 'notepad.exe' (optional if pid provided)",
            "force": "bool (default false)",
            "tree": "bool kill child process tree (default false)",
        },
        handler=handle_win_kill_process,
    ),
    ToolSpec(
        name="win_services",
        risk=RiskLevel.READ,
        description="List Windows services with optional name and running/stopped status filters.",
        parameters={
            "filter": "string substring filter (optional)",
            "status": "'all'|'running'|'stopped' (default 'all')",
            "limit": "int (default 50)",
        },
        handler=handle_win_services,
    ),
    ToolSpec(
        name="win_network",
        risk=RiskLevel.READ,
        description="Inspect listening TCP ports + owning PIDs, IPv4 adapters, DNS resolution, or ping.",
        parameters={
            "mode": "'ports'|'adapters'|'ping'|'dns' (default 'ports')",
            "target": "string hostname/IP (required for ping/dns)",
            "port": "int TCP port filter (optional for ports mode)",
        },
        handler=handle_win_network,
    ),
    ToolSpec(
        name="win_installed_apps",
        risk=RiskLevel.READ,
        description="Search installed Windows applications from the Uninstall registry hives.",
        parameters={
            "query": "string search substring (optional)",
            "limit": "int (default 50)",
        },
        handler=handle_win_installed_apps,
    ),
    ToolSpec(
        name="win_registry_read",
        risk=RiskLevel.READ,
        description="Safely read a Windows Registry key or value (secrets redacted).",
        parameters={
            "hive": "'HKCU'|'HKLM'|'HKCR'|'HKU'|'HKCC' (required)",
            "subkey": "string registry path (required)",
            "value_name": "string specific value name (optional)",
        },
        handler=handle_win_registry_read,
    ),
]
