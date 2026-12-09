from __future__ import annotations

import ctypes
import html
import os
import subprocess
import sys
import threading
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path

from app.core import AUMID, paths
from app.core.logger import log

try:  # Only present on Windows; tests patch sys.platform on other systems.
    import winreg
except ImportError:  # pragma: no cover - non-Windows hosts
    winreg = None

_DISPLAY_NAME = "Koala News"
_AUMID_KEY = rf"Software\Classes\AppUserModelId\{AUMID}"
_SHCNE_ASSOCCHANGED = 0x08000000

_aumid_set = False
_aumid_lock = threading.Lock()
_aumid_registered = False
_registration_lock = threading.Lock()


def _ensure_aumid() -> None:
    global _aumid_set
    if sys.platform != "win32":
        return
    if _aumid_set:
        return
    with _aumid_lock:
        if _aumid_set:
            return
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(AUMID)
            _aumid_set = True
        except Exception:
            log().debug("Could not set the process AUMID", exc_info=True)


def register_aumid() -> None:
    """Register our identity with Windows so toasts are labelled Koala News.

    Unpackaged apps must register DisplayName/IconUri in HKCU before the
    notification platform will attribute toasts to their AUMID.  Without it
    Windows either drops them or falls back to the dispatcher's identity.
    """
    global _aumid_registered
    _ensure_aumid()
    if sys.platform != "win32" or winreg is None:
        return
    if _aumid_registered:
        return
    with _registration_lock:
        if _aumid_registered:
            return
        try:
            with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, _AUMID_KEY) as key:
                winreg.SetValueEx(key, "DisplayName", 0, winreg.REG_SZ, _DISPLAY_NAME)
                icon = paths.ICONS_DIR / "koala.png"
                if not icon.is_file():
                    icon = paths.ICONS_DIR / "koala.ico"
                if icon.is_file():
                    winreg.SetValueEx(key, "IconUri", 0, winreg.REG_SZ, str(icon))
                else:
                    try:
                        winreg.DeleteValue(key, "IconUri")
                    except OSError:
                        log().debug("Could not remove a stale toast icon", exc_info=True)
            # Refresh shell associations so the new AUMID takes effect at once.
            ctypes.windll.shell32.SHChangeNotify(_SHCNE_ASSOCCHANGED, 0, None, None)
            _aumid_registered = True
        except Exception:
            log().debug("Could not register the application AUMID", exc_info=True)


def _xml_text(value: object, limit: int = 240) -> str:
    text = str(value or "")
    if len(text) > limit:
        text = text[: max(0, limit - 1)].rstrip() + "..."
    return html.escape(text, quote=True)


def show_native_toast(title: object, body: object, icon_path: str | Path | None = None,
                      duration_ms: int | None = None) -> bool:
    """Show a native Windows toast and report whether its dispatcher succeeded."""
    if sys.platform != "win32":
        return False
    # Avoid spawning toast processes in automated/offscreen UI runs.
    if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
        return False
    _ensure_aumid()
    title_xml = _xml_text(title, 120)
    body_xml = _xml_text(body, 300)
    icon = Path(icon_path) if icon_path is not None else paths.ICONS_DIR / "koala.png"
    if not icon.is_absolute():
        icon = Path(os.path.abspath(icon))
    if not icon.is_file():
        icon = paths.ICONS_DIR / "koala.png"
    icon_xml = (
        f'<image placement="appLogoOverride" src="{_xml_text(icon.as_uri(), 500)}"/>'
        if icon.is_file() else ""
    )
    # XML attributes must use double quotes: the markup is embedded into a
    # single-quoted PowerShell string, and single quotes inside it would end
    # the string early and break the whole script (verified 2026-11-21).
    # Windows only exposes short/long for display duration on native toasts;
    # exact duration_ms additionally drives ExpirationTime + tray fallback.
    toast_duration = "long" if (duration_ms or 0) >= 20_000 else "short"
    toast_xml = (
        f'<toast duration="{toast_duration}"><visual><binding template="ToastGeneric">'
        f"{icon_xml}<text>{title_xml}</text><text>{body_xml}</text>"
        '</binding></visual><audio silent="true"/></toast>'
    )
    script = (
        "Add-Type -TypeDefinition @'\n"
        "using System;\n"
        "using System.Runtime.InteropServices;\n"
        "public static class KoalaAumid {\n"
        "    [DllImport(\"shell32.dll\", CharSet = CharSet.Unicode)]\n"
        "    public static extern int SetCurrentProcessExplicitAppUserModelID(string appId);\n"
        "}\n"
        "'@\n"
        f"[KoalaAumid]::SetCurrentProcessExplicitAppUserModelID('{AUMID}') | Out-Null; "
        "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null; "
        "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null; "
        "$xml = New-Object Windows.Data.Xml.Dom.XmlDocument; "
        f"$xml.LoadXml('{toast_xml}'); "
        "$toast = [Windows.UI.Notifications.ToastNotification]::new($xml); "
        + (f"$toast.ExpirationTime = [System.DateTimeOffset]::Now.AddMilliseconds({max(0, int(duration_ms))}); "
           if duration_ms else "")
        + f"[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{AUMID}').Show($toast)"
    )
    creationflags = 0
    startupinfo = None
    if os.name == "nt":
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    try:
        process = subprocess.Popen(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                script,
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            creationflags=creationflags,
            startupinfo=startupinfo,
        )
    except Exception:
        log().debug("Could not launch the native toast process", exc_info=True)
        return False
    try:
        return process.wait(timeout=5) == 0
    except subprocess.TimeoutExpired:
        try:
            process.kill()
        except OSError:
            log().debug("Could not kill a timed-out toast process", exc_info=True)
        try:
            process.wait(timeout=1)
        except Exception:
            log().debug("Could not reap a timed-out toast process", exc_info=True)
        return False
    except Exception:
        log().debug("Native toast process failed", exc_info=True)
        return False


class ToastDispatcher:
    """Serialize native toast processes outside the Qt UI thread."""

    def __init__(self) -> None:
        self._tasks: deque = deque()
        self._condition = threading.Condition()
        self._thread: threading.Thread | None = None
        self._accepting = True
        self._active = False

    def submit(self, title: object, body: object,
               icon_path: str | Path | None = None,
               on_failure: Callable[[], None] | None = None,
               duration_ms: int | None = None) -> bool:
        if sys.platform != "win32" or os.environ.get("QT_QPA_PLATFORM") == "offscreen":
            return False
        with self._condition:
            if not self._accepting:
                return False
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(
                    target=self._run, name="koala-toast", daemon=True)
                self._thread.start()
            self._tasks.append((title, body, icon_path, on_failure, duration_ms))
            self._condition.notify_all()
            return True

    @staticmethod
    def _failed(task) -> None:
        callback = task[3]
        if callback is not None:
            try:
                callback()
            except Exception:
                log().exception("Toast failure callback failed")

    def _run(self) -> None:
        while True:
            with self._condition:
                while not self._tasks and self._accepting:
                    self._condition.wait()
                if not self._tasks:
                    return
                task = self._tasks.popleft()
                self._active = True
            try:
                succeeded = False
                try:
                    duration = task[4] if len(task) > 4 else None
                    if duration is None:
                        succeeded = show_native_toast(task[0], task[1], task[2])
                    else:
                        succeeded = show_native_toast(task[0], task[1], task[2], duration)
                except Exception:
                    log().debug("Native toast failed", exc_info=True)
                if not succeeded:
                    self._failed(task)
            finally:
                with self._condition:
                    self._active = False
                    self._condition.notify_all()
                self._throttle()

    def _throttle(self) -> None:
        """Pause between consecutive toasts so a burst doesn't replace itself."""
        try:
            from app.core.settings import SETTINGS
            throttle_ms = int(SETTINGS.get("notify.throttle_ms", 800))
        except Exception:
            throttle_ms = 800
        if throttle_ms > 0:
            time.sleep(throttle_ms / 1000.0)

    def is_idle(self) -> bool:
        with self._condition:
            return not self._active and not self._tasks

    def shutdown(self, timeout: float = 7.0) -> bool:
        deadline = time.monotonic() + max(0.0, float(timeout))
        pending = []
        with self._condition:
            self._accepting = False
            thread = self._thread
            if thread is None:
                return True
            self._condition.notify_all()
            while thread.is_alive() and (self._tasks or self._active):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    pending = list(self._tasks)
                    self._tasks.clear()
                    self._condition.notify_all()
                    break
                self._condition.wait(remaining)
        if thread.is_alive():
            thread.join(max(0.0, deadline - time.monotonic()))
        for task in pending:
            self._failed(task)
        return not thread.is_alive()
