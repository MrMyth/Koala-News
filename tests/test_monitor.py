import asyncio
import os
import socket
import threading
import time
import unittest
from unittest.mock import AsyncMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.services.http_client import HttpClient
from app.services.monitor import NetMonitor, _ProbeResolver


def wait_until(predicate, timeout=2):
    deadline = time.monotonic() + timeout
    while not predicate() and time.monotonic() < deadline:
        QTest.qWait(5)
    return bool(predicate())


class NetMonitorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.http = AsyncMock()
        self.http.reachable.return_value = True
        self.factory = patch("app.services.monitor.HttpClient", return_value=self.http)
        self.factory.start()
        self.addCleanup(self.factory.stop)
        self.monitor = NetMonitor()
        self.states = []
        self.finished = []
        self.monitor.state_checked.connect(self.states.append)
        self.monitor.finished.connect(lambda: self.finished.append(True))
        self.addCleanup(self.stop_monitor)

    def stop_monitor(self):
        self.monitor.cancel()
        self.assertTrue(self.monitor.wait(2000))
        self.app.processEvents()

    def test_initial_periodic_and_requested_checks_emit_every_result(self):
        self.http.reachable.side_effect = [True, True, False, False, True]
        with patch("app.services.monitor.CHECK_EVERY", 0.03), \
                patch("app.services.monitor.QUICK_RETRY", 0.03):
            self.monitor.start()
            self.assertTrue(wait_until(lambda: len(self.states) >= 4))
            self.monitor.request_check()
            self.assertTrue(wait_until(lambda: len(self.states) >= 5))
            self.stop_monitor()
        self.assertEqual(self.states[:5], [True, True, False, False, True])
        self.http.close.assert_awaited_once()
        self.assertEqual(self.finished, [True])

    def test_request_wakes_sleep_without_waiting_for_interval(self):
        self.monitor.start()
        self.assertTrue(wait_until(lambda: self.states == [True]))
        self.monitor.request_check()
        self.assertTrue(wait_until(lambda: self.states == [True, True]))
        self.stop_monitor()
        self.http.close.assert_awaited_once()

    def test_repeated_requests_coalesce_and_never_overlap_probes(self):
        arrived = threading.Event()
        release = threading.Event()
        active = 0
        maximum = 0
        calls = 0

        async def reachable():
            nonlocal active, maximum, calls
            active += 1
            maximum = max(maximum, active)
            calls += 1
            arrived.set()
            try:
                while not release.is_set():
                    await asyncio.sleep(0.005)
                return True
            finally:
                active -= 1

        self.http.reachable.side_effect = reachable
        self.monitor.start()
        self.assertTrue(wait_until(arrived.is_set))
        for _ in range(100):
            self.monitor.request_check()
        release.set()
        self.assertTrue(wait_until(lambda: len(self.states) == 2))
        QTest.qWait(40)
        self.assertEqual(calls, 2)
        self.assertEqual(maximum, 1)

    def test_cancel_before_start_does_not_probe_and_closes_client(self):
        self.monitor.request_check()
        self.monitor.cancel()
        self.monitor.cancel()
        self.monitor.start()
        self.assertTrue(wait_until(lambda: self.finished == [True]))
        self.http.reachable.assert_not_awaited()
        self.http.close.assert_awaited_once()
        self.assertEqual(self.states, [])

    def test_cancel_during_probe_and_repeated_cancel_preserve_cleanup(self):
        arrived = threading.Event()
        closing = threading.Event()
        release_close = threading.Event()

        async def reachable():
            arrived.set()
            await asyncio.Event().wait()

        async def close():
            closing.set()
            while not release_close.is_set():
                await asyncio.sleep(0.005)

        self.http.reachable.side_effect = reachable
        self.http.close.side_effect = close
        self.addCleanup(release_close.set)
        self.monitor.start()
        self.assertTrue(wait_until(arrived.is_set))
        self.monitor.cancel()
        self.assertTrue(wait_until(closing.is_set))
        self.monitor.cancel()
        self.monitor.request_check()
        release_close.set()
        self.assertTrue(wait_until(lambda: self.finished == [True]))
        self.assertEqual(self.states, [])
        self.http.close.assert_awaited_once()
        self.assertIsNone(self.monitor._loop)
        self.monitor.request_check()

    def test_cancel_during_sleep_finishes_promptly(self):
        self.monitor.start()
        self.assertTrue(wait_until(lambda: self.states == [True]))
        self.monitor.cancel()
        self.assertTrue(wait_until(lambda: self.finished == [True]))
        self.assertEqual(self.http.reachable.await_count, 1)
        self.http.close.assert_awaited_once()

    def test_cancel_finishes_even_when_system_dns_is_still_blocked(self):
        arrived = threading.Event()
        release = threading.Event()
        threads = []

        def resolve(*args, **kwargs):
            threads.append(threading.current_thread())
            arrived.set()
            release.wait(5)
            raise OSError("simulated slow DNS")

        with patch("app.services.monitor.HttpClient", HttpClient), \
                patch("app.services.monitor.socket.getaddrinfo", resolve):
            try:
                self.monitor.start()
                self.assertTrue(wait_until(arrived.is_set))
                self.monitor.cancel()
                self.assertTrue(wait_until(lambda: self.finished == [True], timeout=0.5))
                self.assertFalse(release.is_set())
                self.assertTrue(all(thread.daemon for thread in threads))
            finally:
                release.set()
                for thread in threads:
                    thread.join(1)
        self.assertEqual(self.states, [])

    def test_unexpected_failure_closes_client_and_logs(self):
        self.http.reachable.side_effect = RuntimeError("test failure")
        with patch("app.services.monitor.exception") as logged:
            self.monitor.start()
            self.assertTrue(wait_until(lambda: self.finished == [True]))
            logged.assert_called_once()
        self.http.close.assert_awaited_once()
        self.assertEqual(self.states, [])


class ProbeResolverTests(unittest.IsolatedAsyncioTestCase):
    async def test_resolves_ipv4_and_ipv6_using_system_dns(self):
        resolver = _ProbeResolver()
        self.addAsyncCleanup(resolver.close)
        addresses = [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("192.0.2.1", 443)),
                     (socket.AF_INET6, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("2001:db8::1", 443, 0, 0))]
        with patch("app.services.monitor.socket.getaddrinfo", return_value=addresses) as lookup:
            result = await resolver.resolve("example.test", 443, socket.AF_UNSPEC)
        lookup.assert_called_once_with("example.test", 443, family=socket.AF_UNSPEC, type=socket.SOCK_STREAM)
        self.assertEqual([row["host"] for row in result], ["192.0.2.1", "2001:db8::1"])
        self.assertTrue(all(row["hostname"] == "example.test" and row["port"] == 443 for row in result))
        self.assertEqual(resolver._pending, {})

    async def test_dns_error_propagates_and_releases_slot(self):
        resolver = _ProbeResolver()
        self.addAsyncCleanup(resolver.close)
        with patch("app.services.monitor.socket.getaddrinfo", side_effect=OSError("no DNS")):
            with self.assertRaises(OSError):
                await resolver.resolve("example.test", 443)
        self.assertEqual(resolver._pending, {})

    async def test_cancellation_keeps_three_dns_slots_bounded_until_completion(self):
        resolver = _ProbeResolver()
        release = threading.Event()
        calls = []

        def resolve(host, port, **kwargs):
            calls.append(host)
            release.wait(5)
            raise OSError("simulated DNS delay")

        with patch("app.services.monitor.socket.getaddrinfo", resolve):
            try:
                for i in range(3):
                    with self.assertRaises(asyncio.TimeoutError):
                        await asyncio.wait_for(resolver.resolve(f"host{i}.test", 443), 0.01)
                with self.assertRaises(OSError):
                    await resolver.resolve("fourth.test", 443)
                for _ in range(3):
                    with self.assertRaises(asyncio.TimeoutError):
                        await asyncio.wait_for(resolver.resolve("host0.test", 443), 0.01)
                self.assertEqual(len(calls), 3)
                self.assertEqual(len(resolver._pending), 3)
                await resolver.close()
                self.assertEqual(resolver._pending, {})
                with self.assertRaises(OSError):
                    await resolver.resolve("closed.test", 443)
            finally:
                release.set()
                await resolver.close()

    async def test_http_client_closes_supplied_resolver(self):
        resolver = AsyncMock()
        http = HttpClient(resolver=resolver)
        await http.close()
        resolver.close.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
