import os
import unittest
from contextlib import ExitStack
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import main as app_main


class MainStartupTests(unittest.TestCase):
    def test_instance_lock_is_released_when_startup_stops_early(self):
        instance = MagicMock()
        instance.acquire.return_value = True
        with ExitStack() as stack:
            stack.enter_context(patch.object(app_main.sys, "platform", "linux"))
            stack.enter_context(patch.object(app_main, "QCoreApplication"))
            stack.enter_context(patch.object(app_main, "QApplication"))
            stack.enter_context(patch.object(app_main, "install_button_localizer"))
            stack.enter_context(patch.object(app_main, "SingleInstance", return_value=instance))
            stack.enter_context(patch.object(app_main, "register_aumid"))
            stack.enter_context(patch.object(app_main.QMessageBox, "critical"))
            stack.enter_context(patch.object(app_main.QMessageBox, "information"))
            stack.enter_context(patch.object(app_main.paths, "cleanup_pycache"))
            stack.enter_context(patch.object(app_main.paths, "ensure_dirs",
                                             return_value=["bad-dir"]))
            stack.enter_context(patch.object(app_main.DB, "close"))
            stack.enter_context(patch.object(app_main.logger, "setup"))
            stack.enter_context(patch.object(app_main.logger, "update_size_limit"))
            stack.enter_context(patch.object(app_main.logger, "exception"))
            info = stack.enter_context(patch.object(app_main.logger, "info"))

            result = app_main.main()

        self.assertEqual(result, 1)
        instance.acquire.assert_called_once_with()
        instance.buffer_activations.assert_called_once_with()
        instance.release.assert_called_once_with()
        info.assert_any_call("Koala News stopped")


if __name__ == "__main__":
    unittest.main()
