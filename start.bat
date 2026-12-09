@echo off
rem Koala News: main launcher (TZ 2.3)
setlocal
chcp 65001 >nul
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" goto setup
".venv\Scripts\python.exe" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)" >nul 2>nul
if errorlevel 1 goto setup
".venv\Scripts\python.exe" -c "import PySide6, feedparser, aiohttp, readability, lxml" >nul 2>nul
if errorlevel 1 goto setup
goto launch

:setup
echo [Koala News] Installing missing dependencies...
call setup.bat
if errorlevel 1 exit /b 1

:launch
if not exist ".venv\Scripts\pythonw.exe" (
    echo [Koala News] Python GUI executable not found.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" -c "import main"
if errorlevel 1 (
    echo [Koala News] Application import failed. See the error above.
    pause
    exit /b 1
)
start "Koala News" ".venv\Scripts\pythonw.exe" main.py
endlocal
