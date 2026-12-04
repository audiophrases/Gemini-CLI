@echo off
setlocal EnableExtensions

:: Resolve project root without trailing backslash (prevents quote-escaping issues)
set "PROJ_DIR=%~dp0"
if "%PROJ_DIR:~-1%"=="\" set "PROJ_DIR=%PROJ_DIR:~0,-1%"

set "DO_PAUSE=1"
set "GLOBAL_INSTALL=1"

:parse_args
if "%~1"=="" goto args_done
if /I "%~1"=="--no-pause" set "DO_PAUSE=0"
if /I "%~1"=="--local-only" set "GLOBAL_INSTALL=0"
if /I "%~1"=="-h" goto show_help
if /I "%~1"=="--help" goto show_help
shift
goto parse_args

:show_help
echo Usage: install.bat [--local-only] [--no-pause]
echo.
echo   --local-only   Only create the local .venv via uv sync ^(skip global win-gemini install^).
echo   --no-pause     Exit without waiting for a keypress at the end.
exit /b 0

:args_done
echo ============================================================
echo   Win-Gemini Clipboard Relay - Windows Installer
echo ============================================================
echo Project directory: "%PROJ_DIR%"
echo.

:: 1. Ensure uv is installed (uv also manages Python 3.13 automatically)
set "UV_EXE="
for /f "delims=" %%I in ('where uv 2^>nul') do (
    if not defined UV_EXE set "UV_EXE=%%I"
)

if not defined UV_EXE (
    if exist "%USERPROFILE%\.local\bin\uv.exe" set "UV_EXE=%USERPROFILE%\.local\bin\uv.exe"
)
if not defined UV_EXE (
    if exist "%LOCALAPPDATA%\uv\bin\uv.exe" set "UV_EXE=%LOCALAPPDATA%\uv\bin\uv.exe"
)

if not defined UV_EXE (
    echo [1/4] Installing uv package manager ^(also provisions Python 3.13 if missing^)...
    powershell -NoLogo -NoProfile -ExecutionPolicy Bypass -Command "irm https://astral.sh/uv/install.ps1 | iex"
    if errorlevel 1 (
        echo.
        echo ERROR: Failed to install uv automatically.
        echo Please install uv manually from https://docs.astral.sh/uv/getting-started/installation/
        goto fail
    )
    set "PATH=%USERPROFILE%\.local\bin;%LOCALAPPDATA%\uv\bin;%PATH%"
    for /f "delims=" %%I in ('where uv 2^>nul') do (
        if not defined UV_EXE set "UV_EXE=%%I"
    )
    if not defined UV_EXE (
        if exist "%USERPROFILE%\.local\bin\uv.exe" set "UV_EXE=%USERPROFILE%\.local\bin\uv.exe"
    )
    if not defined UV_EXE (
        echo ERROR: uv installed, but uv.exe was not found. Open a new terminal and re-run install.bat.
        goto fail
    )
) else (
    echo [1/4] Found uv: "%UV_EXE%"
)

:: 2. Sync local virtual environment (downloads Python 3.13 + dependencies if needed)
echo.
echo [2/4] Syncing Python environment and dependencies...
"%UV_EXE%" sync --project "%PROJ_DIR%" --no-dev
if errorlevel 1 (
    echo ERROR: uv sync failed.
    goto fail
)

:: 3. Install win-gemini globally on the user PATH
if "%GLOBAL_INSTALL%"=="1" (
    echo.
    echo [3/4] Installing global 'win-gemini' command...
    "%UV_EXE%" tool install --force "%PROJ_DIR%"
    if errorlevel 1 (
        echo ERROR: Failed installing global win-gemini tool.
        goto fail
    )
    "%UV_EXE%" tool update-shell >nul 2>nul
) else (
    echo.
    echo [3/4] Skipped global install ^(--local-only^).
)

:: 4. Verify installation
echo.
echo [4/4] Verifying installation...
"%UV_EXE%" run --no-dev --project "%PROJ_DIR%" win-gemini --version
if errorlevel 1 (
    echo ERROR: Verification failed.
    goto fail
)

echo.
echo ============================================================
echo   Installation complete!
echo ============================================================
if "%GLOBAL_INSTALL%"=="1" (
    echo - Open a NEW terminal and run:  win-gemini
    echo - Or launch directly anytime:   "%PROJ_DIR%\win_gemini_cli.bat"
) else (
    echo - Launch directly from folder:  "%PROJ_DIR%\win_gemini_cli.bat"
)
echo.
if "%DO_PAUSE%"=="1" pause
exit /b 0

:fail
echo.
echo Installation did not complete.
if "%DO_PAUSE%"=="1" pause
exit /b 1
