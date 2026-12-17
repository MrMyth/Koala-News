@echo off
rem Create export\<folder name> as a clean source tree ready for GitHub.
setlocal
chcp 65001 >nul
cd /d "%~dp0"

where powershell >nul 2>nul
if errorlevel 1 (
    echo [Koala News] PowerShell not found.
    pause
    exit /b 1
)

powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "packaging\prepare_github.ps1"
if errorlevel 1 exit /b 1
pause
endlocal
