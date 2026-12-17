@echo off
rem Koala News: portable EXE build via PyInstaller (onedir, no registry)
setlocal
chcp 65001 >nul
cd /d "%~dp0"

set "PY=.venv\Scripts\python.exe"
if not exist "%PY%" goto setup

"%PY%" -c "import PyInstaller" >nul 2>nul
if errorlevel 1 goto install_pyinstaller
goto build

:setup
echo [Koala News] Virtual environment not found. Running setup.bat...
call setup.bat
if errorlevel 1 exit /b 1
if not exist "%PY%" goto no_python
goto build

:install_pyinstaller
echo [Koala News] Installing PyInstaller...
"%PY%" -m pip install "pyinstaller>=6.0,<7"
if errorlevel 1 goto pip_failed

:build
echo [Koala News] Cleaning previous build...
if exist build rmdir /s /q build
if errorlevel 1 goto clean_failed
if exist "dist\Koala News" rmdir /s /q "dist\Koala News"
if errorlevel 1 goto clean_failed
if exist "dist\KoalaNews" rmdir /s /q "dist\KoalaNews"
if errorlevel 1 goto clean_failed

rem The portable .venv has unused Qt translations removed; the WebEngine hook
rem still expects this directory to exist, so create an empty placeholder.
if not exist ".venv\Lib\site-packages\PySide6\translations" mkdir ".venv\Lib\site-packages\PySide6\translations"
if not exist ".venv\Lib\site-packages\PySide6\translations\qtwebengine_locales" mkdir ".venv\Lib\site-packages\PySide6\translations\qtwebengine_locales"

echo [Koala News] Building Koala News.exe...
"%PY%" -m PyInstaller --noconfirm --clean --windowed --onedir --name "Koala News" --icon "%CD%\assets\images\koala.ico" --specpath build --distpath dist --workpath build\work --collect-submodules app --exclude-module tests --exclude-module pytest main.py
if errorlevel 1 goto build_failed

echo [Koala News] Copying portable resources...
if not exist "dist\Koala News\assets" mkdir "dist\Koala News\assets"
xcopy "assets\*" "dist\Koala News\assets\" /E /I /Y /Q >nul
if errorlevel 1 goto copy_failed

echo [Koala News] Copying license notices...
copy /Y "LICENSE" "dist\Koala News\LICENSE" >nul
if errorlevel 1 goto copy_failed
copy /Y "THIRD_PARTY_NOTICES.md" "dist\Koala News\THIRD_PARTY_NOTICES.md" >nul
if errorlevel 1 goto copy_failed
if not exist "dist\Koala News\licenses" mkdir "dist\Koala News\licenses"
xcopy "licenses\*" "dist\Koala News\licenses\" /E /I /Y /Q >nul
if errorlevel 1 goto copy_failed

rem Pre-create the portable folder layout (TZ 3.2): the app re-ensures it on
rem every start, so a freshly built folder is complete without running the EXE.
rem sounds/ and icons/ are filled by the app from assets/ on the first start.
for %%D in (data settings cache cache\images cache\webengine logs backups sounds icons) do if not exist "dist\Koala News\%%D" mkdir "dist\Koala News\%%D"

echo.
echo [Koala News] Build complete:
echo   dist\Koala News\Koala News.exe
echo Copy the whole dist\Koala News folder - data is stored next to the EXE.
pause
endlocal
exit /b 0

:no_python
echo [Koala News] Python executable was not created in .venv.
pause
exit /b 1

:pip_failed
echo [Koala News] PyInstaller installation failed. Check your internet connection.
pause
exit /b 1

:clean_failed
echo [Koala News] Could not clean previous build files. Close the app/explorer windows holding them and retry.
pause
exit /b 1

:build_failed
echo [Koala News] EXE build failed. See the PyInstaller log above.
pause
exit /b 1

:copy_failed
echo [Koala News] Could not copy assets into dist\Koala News.
pause
exit /b 1
