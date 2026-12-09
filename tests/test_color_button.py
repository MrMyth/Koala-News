import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app.ui.color_button import ColorPreviewButton


class ColorPreviewButtonTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_dynamic_colors_do_not_require_inline_stylesheet(self):
        button = ColorPreviewButton(swatch_only=True)
        self.addCleanup(button.close)
        button.setColorName("#abcdef")
        self.assertEqual(button.color().name(), "#abcdef")
        self.assertEqual(button.styleSheet(), "")
        button.setColorName("")
        self.assertFalse(button.color().isValid())
        self.assertEqual(button.styleSheet(), "")


if __name__ == "__main__":
    unittest.main()
