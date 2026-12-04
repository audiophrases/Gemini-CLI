# Win-Gemini Clipboard Relay CLI (`win-gemini`)

Zero-API-Key Windows OS agentic clipboard relay for **Gemini Neon** (`https://gemini.google.com/app`).

Because the `gemini.google.com` web chat does not expose a developer API key or native tool-calling endpoint, `win-gemini` bridges your local Windows machine and your open Gemini Neon browser tab transparently through the Windows clipboard—with **no cookie extraction, no credential scraping, and no browser automation**.

## Quick Start

### Installing on Another Windows Machine

Copy this folder (or clone the repository) onto the target Windows 10/11 PC and double-click **`install.bat`** (or run it in a terminal):

```bat
install.bat
```

`install.bat` automatically:
1. Installs [`uv`](https://docs.astral.sh/uv/) if not already present (and `uv` automatically provisions Python 3.13+ if Python is not installed).
2. Creates the local `.venv` and installs dependencies (`uv sync --no-dev`).
3. Installs the global `win-gemini` command onto your user `PATH` (`uv tool install --force .` + `uv tool update-shell`).

Pass `--local-only` if you only want the local `.venv` without adding `win-gemini` globally.

### Running the CLI

From any new terminal (after running `install.bat`), or directly from `c:\Users\Admin\Gemini CLI`:

```powershell
# Interactive auto-watch mode
uv run win-gemini

# Or launch with an initial task right away
uv run win-gemini -t "Check which process is listening on port 8000 and inspect my Desktop"
```

Convenience launchers are also provided:
- `.\win_gemini_cli.ps1` (PowerShell)
- `win_gemini_cli.bat` (Command Prompt / Explorer double-click)

### Typical Workflow (3-Second Loop)

1. Run `uv run win-gemini` and type your task (or press `Enter`).
2. `win-gemini` automatically copies the **Bootstrap Prompt** (system contract + tool catalog + Windows context + your task) to your clipboard.
3. Switch to Chrome (`gemini.google.com` with **Neon** selected) and press **`Ctrl+V`**, then send.
4. When Neon responds with a `tool_calls` JSON block, click **Copy** (either *Copy code* on the JSON block or *Copy response* on the whole reply).
5. `win-gemini` detects the clipboard change immediately via `GetClipboardSequenceNumber()`, previews/confirms any risky tools, runs them locally on Windows, and automatically copies `[WINDOWS TOOL RESULT]` back onto your clipboard.
6. Switch back to Chrome and press **`Ctrl+V`**!

## Interactive Shortcuts

| Key | Action |
| --- | --- |
| `t` | Enter a new task or follow-up message and copy it to the clipboard |
| `p` | Force-process whatever text is currently on the clipboard |
| `m` | Paste a multi-line reply directly in the terminal (end with `END`) |
| `b` | Re-copy the full Turn-0 Bootstrap Prompt (for a new Neon chat) |
| `r` | Re-copy the last outbound `[WINDOWS TOOL RESULT]` / prompt |
| `i` | Copy the most recent captured screenshot PNG (`CF_DIB`) to clipboard for `Ctrl+V` into Neon |
| `a` | Cycle approval mode: `tiered` → `ask-all` → `auto-safe` |
| `c` | Change active working directory (`cwd`) |
| `s` | Print tool catalog & session statistics |
| `h` | Show help & audit log path |
| `q` | Quit |

## Approval Modes & Safety

- **`tiered` (default):** Auto-runs `[read]` tools (with visible logging) and asks interactive confirmation before `[write]`, `[exec]`, and `[desktop]` actions.
- **`ask-all`:** Confirms every single tool call, including reads.
- **`auto-safe`:** Auto-runs `[read]` tools and `win_screenshot`; confirms writes, shells, process kills, and app launches.
- **Built-in Guards:**
  - High-risk shell commands (`Remove-Item -Recurse -Force`, `reg delete`, `diskpart`, `bcdedit`, `shutdown`, `iex`, writes to `System32`, permanent deletion) always show a red warning banner and disable session-wide auto-trust.
  - `fs_delete` (`fs_manage` with `action="delete"`) sends items to the **Windows Recycle Bin** by default (`permanent=false`).
  - Environment variables and registry values whose names match secret patterns (`*KEY*`, `*TOKEN*`, `*SECRET*`, `*PASSWORD*`, etc.) are automatically redacted.
  - Every executed and denied tool call is logged to `.relay_logs/relay_<timestamp>.jsonl`.

## Available Windows OS Tools (22 tools)

- **Filesystem:** `fs_list`, `fs_read`, `fs_search`, `fs_find`, `fs_write`, `fs_edit`, `fs_manage`
- **Shells:** `win_powershell`, `win_cmd`
- **System & Registry:** `win_system_info`, `win_processes`, `win_kill_process`, `win_services`, `win_network`, `win_installed_apps`, `win_registry_read`
- **Desktop & Screen:** `win_windows_list`, `win_window_action`, `win_open`, `win_screenshot`, `win_clipboard_get`
- **HTTP/Web:** `web_fetch`

## Development & Tests

```powershell
uv run pytest
```
