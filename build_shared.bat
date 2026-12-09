@echo off
rem Build a tiny launcher EXE; Python, app sources, assets and .venv stay shared.
setlocal
chcp 65001 >nul
cd /d "%~dp0"

where powershell >nul 2>nul
if errorlevel 1 (
    echo [Koala News] PowerShell not found.
    pause
    exit /b 1
)

powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "packaging\build_shared.ps1"
if errorlevel 1 exit /b 1
pause
endlocal
