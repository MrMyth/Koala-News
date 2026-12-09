from __future__ import annotations

import os
import sys
import time
import uuid

from PySide6.QtCore import QCoreApplication, Qt
from PySide6.QtWidgets import QApplication, QMessageBox

from app.core import AUMID, logger, paths
from app.core.i18n import tr
from app.core.settings import DEFAULTS, SETTINGS
from app.core.single_instance import SingleInstance
from app.database import repo
from app.database.db import DB, DatabaseError, DatabaseSchemaTooNew
from app.notifications.toast import register_aumid
from app.ui.main_window import MainWindow
from app.ui.qt_localization import install_button_localizer


def main() -> int:
    QCoreApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)
    if sys.platform == "win32":
        import ctypes
        set_app_id = ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID
        set_app_id.argtypes = [ctypes.c_wchar_p]
        set_app_id(AUMID)
    app = QApplication(sys.argv)
    install_button_localizer(app)
    app.setApplicationName("Koala News")
    app.setQuitOnLastWindowClosed(False)
    instance = SingleInstance()
    if not instance.acquire():
        QMessageBox.information(None, tr("already_running_title"), tr("already_running_text"))
        return 0
    # Drop stale bytecode left by interrupted runs; regenerated on demand.
    # Do it only after the single-instance guard: a second copy must not delete
    # caches that the running instance is still using.
    paths.cleanup_pycache()
    window = None
    try:
        # The socket accepts connections before the window exists; keep any early
        # activation and replay it once the restore slot is connected.
        instance.buffer_activations()
        unwritable = paths.ensure_dirs()
        if unwritable:
            QMessageBox.critical(None, tr("error_title"), tr("unwritable_dirs", dirs=", ".join(unwritable)))
            return 1
        paths.ensure_resources()
        register_aumid()
        logger.setup()
        if not os.path.lexists(paths.CONFIG_PATH):
            if not SETTINGS.save():
                QMessageBox.critical(None, tr("error_title"), tr("settings_save_error"))
                return 1
        elif SETTINGS.load_failed:
            backup = paths.BACKUPS_DIR / (
                "koala_settings_corrupt_" + time.strftime("%Y%m%d_%H%M%S")
                + "_" + uuid.uuid4().hex[:8] + ".json")
            if not SETTINGS.reset_to_defaults(backup_path=backup):
                QMessageBox.critical(None, tr("error_title"), tr("settings_recovery_failed"))
                return 1
            QMessageBox.warning(None, tr("settings_title"),
                                tr("settings_recovered", path=str(backup)))
        logger.update_size_limit(SETTINGS.get("log_max_size_mb", 2))
        removed_logs = logger.cleanup_old_logs()
        if removed_logs:
            logger.info("Removed %d log files older than %d days",
                        removed_logs, logger.LOG_MAX_AGE_DAYS)
        logger.info("Starting Koala News")
        DB.connect()
        try:
            repo.sync_builtin_sources(
                twitch_drops=bool(SETTINGS.get("twitch_drops_enabled", False)),
                game_deals=bool(SETTINGS.get("game_deals_enabled", True)),
                game_deal_providers=SETTINGS.get(
                    "game_deals_providers", DEFAULTS["game_deals_providers"]),
                cheapshark_stores=SETTINGS.get(
                    "game_deals_cheapshark_stores", DEFAULTS["game_deals_cheapshark_stores"]),
                game_deals_import_mode=SETTINGS.get(
                    "game_deals_import_mode", DEFAULTS["game_deals_import_mode"]))
        except Exception:
            logger.exception("Built-in source sync failed")
        window = MainWindow()
        instance.activated.connect(window.restore_from_activation)
        window.quit_requested.connect(app.quit)
        window.show()
        window.apply_startup_view()
        instance.flush_activations()
        return app.exec()
    except DatabaseSchemaTooNew as exc:
        logger.exception("Database schema is newer than supported")
        text = tr("db_schema_too_new", actual=exc.found, expected=exc.expected)
        QMessageBox.critical(None, tr("error_title"), text)
        return 1
    except DatabaseError as exc:
        logger.exception("Database failed to open")
        text = tr("db_open_failed", err=str(exc), log=str(paths.LOGS_DIR))
        QMessageBox.critical(None, tr("error_title"), text)
        return 1
    except Exception as exc:
        logger.exception("Application failed")
        QMessageBox.critical(None, tr("error_title"), tr("app_failed", err=str(exc)))
        return 1
    finally:
        try:
            if window is not None:
                window.shutdown()
        except Exception:
            logger.exception("Window shutdown failed")
        try:
            DB.close()
        except Exception:
            logger.exception("Database close failed")
        logger.info("Koala News stopped")
        instance.release()
        paths.cleanup_pycache()


if __name__ == "__main__":
    raise SystemExit(main())
