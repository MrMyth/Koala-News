import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtNetwork import QLocalServer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.core.single_instance import SingleInstance


def unique_name() -> str:
    return "koala-single-test-" + os.urandom(6).hex()


class SingleInstanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_first_owner_rejects_second_and_reports_activation(self):
        name = unique_name()
        first = SingleInstance(server_name=name)
        self.addCleanup(first.release)
        self.assertTrue(first.acquire())

        activations = []
        first.activated.connect(lambda: activations.append(True))
        second = SingleInstance(server_name=name)
        self.addCleanup(second.release)
        self.assertFalse(second.acquire())
        for _ in range(10):
            QTest.qWait(10)
        self.assertEqual(len(activations), 1)

    def test_activations_during_startup_are_replayed(self):
        name = unique_name()
        first = SingleInstance(server_name=name)
        self.addCleanup(first.release)
        self.assertTrue(first.acquire())
        first.buffer_activations()

        activations = []
        second = SingleInstance(server_name=name)
        self.addCleanup(second.release)
        self.assertFalse(second.acquire())
        for _ in range(10):
            QTest.qWait(10)
        self.assertEqual(activations, [])

        first.activated.connect(lambda: activations.append(True))
        first.flush_activations()
        self.assertEqual(len(activations), 1)

    def test_release_allows_a_new_owner(self):
        name = unique_name()
        first = SingleInstance(server_name=name)
        self.assertTrue(first.acquire())
        first.release()
        second = SingleInstance(server_name=name)
        self.addCleanup(second.release)
        self.assertTrue(second.acquire())

    def test_stale_endpoint_is_recovered(self):
        name = unique_name()
        stale = QLocalServer()
        if not stale.listen(name):
            self.skipTest("Local sockets are unavailable")
        stale.close()
        owner = SingleInstance(server_name=name)
        self.addCleanup(owner.release)
        self.assertTrue(owner.acquire())


if __name__ == "__main__":
    unittest.main()
