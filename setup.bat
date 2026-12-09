@echo off
rem Koala News: first-time setup (TZ 2.3)
setlocal
chcp 65001 >nul
cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
    echo [Koala News] Python not found. Install Python 3.12+ from python.org
    echo and make sure "Add python.exe to PATH" is enabled.
    pause
    exit /b 1
)
python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)" >nul 2>nul
if errorlevel 1 (
    echo [Koala News] Python 3.12 or newer is required.
    pause
    exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
    echo [Koala News] Creating virtual environment...
    python -m venv .venv
    if errorlevel 1 (
        echo [Koala News] Failed to create virtual environment.
        pause
        exit /b 1
    )
)

echo [Koala News] Installing dependencies...
".venv\Scripts\python.exe" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)" >nul 2>nul
if errorlevel 1 (
    echo [Koala News] Existing .venv uses an unsupported Python version. Remove it and run setup again.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" -m pip install --upgrade pip >nul 2>nul
".venv\Scripts\python.exe" -m pip install -r requirements.lock.txt
if errorlevel 1 (
    echo [Koala News] Dependency installation failed. Check internet connection.
    pause
    exit /b 1
)

echo [Koala News] Setup complete. Run start.bat
pause
