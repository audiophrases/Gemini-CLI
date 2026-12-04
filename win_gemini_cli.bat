@echo off
setlocal
set "PROJ_DIR=%~dp0"
if "%PROJ_DIR:~-1%"=="\" set "PROJ_DIR=%PROJ_DIR:~0,-1%"
uv run --no-dev --project "%PROJ_DIR%" gemini-cli %*
