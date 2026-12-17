import asyncio
import os
import sys
import threading
import time
import unittest
from unittest.mock import call, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QObject, Qt, Slot
from PySide6.QtWidgets import QApplication

from app.database import repo
from app.services.feed_updater import CheckResult
from app.services.http_client import FetchResult
from app.services.refresh_worker import RefreshWorker


class RefreshWorkerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.clients = []
        self.started = []
        self.results = []
        self.finished = []
        self.logged_errors = []
        clients = self.clients

        class FakeHttp:
            def __init__(inner_self):
                inner_self.closed = False
                inner_self.thread_id = threading.get_ident()
                clients.append(inner_self)

            async def close(inner_self):
                inner_self.closed = True

        self.http_class = FakeHttp
        self.patch('app.services.refresh_worker.HttpClient', FakeHttp)
        self.patch('app.services.refresh_worker.exception', self.record_exception)
        # Never fall through to the user's database, including on test failure.
        for name in ('get_source', 'record_source_check', 'list_sources', 'due_sources'):
            self.patch('app.database.repo.' + name,
                       lambda *args, **kwargs: self.fail('unexpected repository access'))

    def patch(self, target, replacement):
        patcher = patch(target, replacement)
        result = patcher.start()
        self.addCleanup(patcher.stop)
        return result

    def record_exception(self, message, *args):
        self.logged_errors.append((message, args, sys.exc_info()))

    def make_worker(self, source_ids, **kwargs):
        worker = RefreshWorker(source_ids, **kwargs)
        self.observe(worker)
        self.addCleanup(self.stop_worker, worker)
        return worker

    def observe(self, worker):
        worker.source_started.connect(self.started.append, Qt.ConnectionType.DirectConnection)
        worker.source_finished.connect(self.results.append, Qt.ConnectionType.DirectConnection)
        worker.finished.connect(lambda: self.finished.append(True), Qt.ConnectionType.DirectConnection)

    def stop_worker(self, worker):
        worker.cancel()
        self.assertTrue(worker.wait(6000), 'worker failed to stop')

    def wait_worker(self, worker):
        self.assertTrue(worker.wait(6000), 'worker failed to finish')

    def test_unique_ids_results_shared_client_and_next_check(self):
        checked = []
        clients = []
        main_thread = threading.get_ident()

        class FakeUpdater:
            def __init__(self, http):
                clients.append(http)

            async def check(self, source_id, *, next_check):
                checked.append((source_id, next_check, threading.get_ident()))
                await asyncio.sleep(0)
                return CheckResult(source_id, 'ok', [{'source_id': source_id}])

        self.patch('app.services.refresh_worker.FeedUpdater', FakeUpdater)
        ids = [4, 2, 4, 3, 2, 1]
        worker = self.make_worker(ids, max_parallel=2, interval_seconds=71)
        ids.append(99)
        before = time.time()
        worker.start()
        self.wait_worker(worker)
        after = time.time()

        self.assertEqual(self.started, [4, 2, 3, 1])
        self.assertEqual([item[0] for item in checked], [4, 2, 3, 1])
        self.assertEqual({r.source_id for r in self.results}, {1, 2, 3, 4})
        self.assertEqual(len(self.results), 4)
        self.assertTrue(all(r.status == 'ok' and r.new_items for r in self.results))
        self.assertTrue(all(before + 71 <= item[1] <= after + 71 for item in checked))
        self.assertTrue(all(item[2] != main_thread for item in checked))
        self.assertEqual(len(self.clients), 1)
        self.assertEqual(clients, self.clients)
        self.assertTrue(self.clients[0].closed)
        self.assertNotEqual(self.clients[0].thread_id, main_thread)
        self.assertEqual(self.finished, [True])
        self.assertEqual(self.logged_errors, [])

    def test_next_check_is_calculated_when_each_check_starts(self):
        deadlines = []
        clock = iter([1000.0, 1200.0])

        class Clock:
            @staticmethod
            def time():
                return next(clock)

        class FakeUpdater:
            def __init__(self, http):
                pass

            async def check(self, source_id, *, next_check):
                deadlines.append((source_id, next_check))
                return CheckResult(source_id, 'ok')

        self.patch('app.services.refresh_worker.time', Clock)
        self.patch('app.services.refresh_worker.FeedUpdater', FakeUpdater)
        worker = self.make_worker([1, 2], max_parallel=1, interval_seconds=60)
        worker.start()
        self.wait_worker(worker)
        self.assertEqual(deadlines, [(1, 1060.0), (2, 1260.0)])
        self.assertEqual(self.finished, [True])

    def test_parallelism_is_bounded_and_all_queued_sources_finish(self):
        first_wave = threading.Event()
        state = {'active': 0, 'maximum': 0, 'ids': [], 'loop': None, 'release': None}

        class FakeUpdater:
            def __init__(self, http):
                pass

            async def check(self, source_id, *, next_check):
                state['active'] += 1
                state['maximum'] = max(state['maximum'], state['active'])
                state['ids'].append(source_id)
                if state['release'] is None:
                    state['loop'] = asyncio.get_running_loop()
                    state['release'] = asyncio.Event()
                if state['active'] == 2:
                    first_wave.set()
                try:
                    await asyncio.wait_for(state['release'].wait(), 5)
                    return CheckResult(source_id, 'ok')
                finally:
                    state['active'] -= 1

        self.patch('app.services.refresh_worker.FeedUpdater', FakeUpdater)
        worker = self.make_worker([1, 2, 3, 4, 5], max_parallel=2)
        worker.start()
        self.assertTrue(first_wave.wait(3))
        self.assertEqual(state['ids'], [1, 2])
        self.assertEqual(state['active'], 2)
        state['loop'].call_soon_threadsafe(state['release'].set)
        self.wait_worker(worker)
        self.assertEqual(state['maximum'], 2)
        self.assertEqual(state['active'], 0)
        self.assertEqual(state['ids'], [1, 2, 3, 4, 5])
        self.assertEqual({r.source_id for r in self.results}, {1, 2, 3, 4, 5})
        self.assertEqual(len(self.results), 5)
        self.assertTrue(self.clients[0].closed)
        self.assertEqual(self.finished, [True])

    def test_individual_exceptions_are_logged_and_do_not_stop_the_batch(self):
        class FakeUpdater:
            def __init__(self, http):
                pass

            async def check(self, source_id, *, next_check):
                if source_id == 1:
                    raise RuntimeError('broken feed')
                if source_id == 2:
                    raise ValueError()
                return CheckResult(source_id, 'not_modified')

        self.patch('app.services.refresh_worker.FeedUpdater', FakeUpdater)
        worker = self.make_worker([1, 2, 3], max_parallel=1)
        worker.start()
        self.wait_worker(worker)
        self.assertEqual(self.started, [1, 2, 3])
        self.assertEqual([(r.source_id, r.status, r.error) for r in self.results], [
            (1, 'error', 'internal error'), (2, 'error', 'internal error'),
            (3, 'not_modified', None)])
        self.assertEqual([entry[1] for entry in self.logged_errors], [(1,), (2,)])
        self.assertEqual([entry[2][0] for entry in self.logged_errors], [RuntimeError, ValueError])
        self.assertTrue(all(entry[2][2] is not None for entry in self.logged_errors))
        self.assertTrue(self.clients[0].closed)
        self.assertEqual(self.finished, [True])

    def test_real_updater_uses_only_supplied_ids_and_mocked_repository(self):
        source = {'id': 11, 'kind': 'rss', 'url': 'https://example.test/feed',
                  'enabled': True, 'added_at': 1.0, 'updated_at': 2.0,
                  'etag': None, 'last_modified': None}
        fetches = []

        class OfflineHttp(self.http_class):
            async def fetch(self, url, **kwargs):
                fetches.append((url, kwargs))
                return FetchResult(url, error='offline')

        self.patch('app.services.refresh_worker.HttpClient', OfflineHttp)
        with patch.object(repo, 'get_source', side_effect=lambda sid: source if sid == 11 else None) as get_source, \
                patch.object(repo, 'record_source_check', return_value=[]) as record, \
                patch.object(repo, 'list_sources', side_effect=AssertionError('unexpected query')), \
                patch.object(repo, 'due_sources', side_effect=AssertionError('unexpected query')):
            worker = self.make_worker([11, 12, 11], max_parallel=1, interval_seconds=42)
            before = time.time()
            worker.start()
            self.wait_worker(worker)
            after = time.time()

        self.assertEqual(get_source.call_args_list, [call(11), call(12)])
        self.assertEqual([(r.source_id, r.status, r.error) for r in self.results],
                         [(11, 'error', 'offline'), (12, 'missing', None)])
        self.assertEqual(len(fetches), 1)
        self.assertEqual(record.call_count, 1)
        self.assertTrue(before + 42 <= record.call_args.kwargs['next_check'] <= after + 42)
        self.assertTrue(self.clients[0].closed)
        self.assertEqual(self.finished, [True])

    def test_cancellation_stops_active_checks_and_waits_for_http_cleanup(self):
        active = threading.Event()
        closing = threading.Event()
        state = {'started': [], 'cancelled': [], 'settled': [], 'loop': None, 'release': None}

        class ClosingHttp(self.http_class):
            async def close(inner_self):
                state['loop'] = asyncio.get_running_loop()
                state['release'] = asyncio.Event()
                closing.set()
                await asyncio.wait_for(state['release'].wait(), 5)
                inner_self.closed = True

        class FakeUpdater:
            def __init__(self, http):
                pass

            async def check(self, source_id, *, next_check):
                state['started'].append(source_id)
                if source_id == 1:
                    return CheckResult(source_id, 'ok')
                if len(state['started']) == 3:
                    active.set()
                try:
                    await asyncio.sleep(30)
                except asyncio.CancelledError:
                    state['cancelled'].append(source_id)
                    raise
                finally:
                    await asyncio.sleep(0)
                    state['settled'].append(source_id)

        self.patch('app.services.refresh_worker.HttpClient', ClosingHttp)
        self.patch('app.services.refresh_worker.FeedUpdater', FakeUpdater)
        worker = self.make_worker([1, 2, 3, 4], max_parallel=2)
        worker.start()
        self.assertTrue(active.wait(3))
        worker.cancel()
        self.assertTrue(closing.wait(3))
        callers = [threading.Thread(target=worker.cancel) for _ in range(8)]
        for caller in callers:
            caller.start()
        for caller in callers:
            caller.join(3)
            self.assertFalse(caller.is_alive())
        self.assertEqual(state['started'], [1, 2, 3])
        self.assertCountEqual(state['cancelled'], [2, 3])
        self.assertCountEqual(state['settled'], [2, 3])
        self.assertEqual([r.source_id for r in self.results], [1])
        self.assertFalse(self.clients[0].closed)
        self.assertEqual(self.finished, [])
        state['loop'].call_soon_threadsafe(state['release'].set)
        self.wait_worker(worker)
        self.assertTrue(self.clients[0].closed)
        self.assertEqual(self.finished, [True])
        self.assertEqual(self.logged_errors, [])

    def test_cancellation_does_not_interrupt_async_check_cleanup(self):
        active = threading.Event()
        cleanup_started = threading.Event()
        state = {'count': 0, 'loop': None, 'release': None,
                 'cleaned': False, 'interrupted': False}

        class FakeUpdater:
            def __init__(self, http):
                pass

            async def check(self, source_id, *, next_check):
                state['count'] += 1
                if state['count'] == 2:
                    active.set()
                try:
                    await asyncio.sleep(30)
                finally:
                    if source_id == 2:
                        state['loop'] = asyncio.get_running_loop()
                        state['release'] = asyncio.Event()
                        cleanup_started.set()
                        try:
                            await asyncio.wait_for(state['release'].wait(), 5)
                            state['cleaned'] = True
                        except asyncio.CancelledError:
                            state['interrupted'] = True
                            raise

        self.patch('app.services.refresh_worker.FeedUpdater', FakeUpdater)
        worker = self.make_worker([1, 2], max_parallel=2)
        worker.start()
        self.assertTrue(active.wait(3))
        worker.cancel()
        self.assertTrue(cleanup_started.wait(3))
        self.assertFalse(worker.wait(50))
        self.assertFalse(self.clients[0].closed)
        state['loop'].call_soon_threadsafe(state['release'].set)
        self.wait_worker(worker)
        self.assertTrue(state['cleaned'])
        self.assertFalse(state['interrupted'])
        self.assertEqual(self.results, [])
        self.assertTrue(self.clients[0].closed)
        self.assertEqual(self.finished, [True])
        self.assertEqual(self.logged_errors, [])

    def test_cancel_immediately_after_start_before_event_loop_exists(self):
        release = threading.Event()

        class DelayedWorker(RefreshWorker):
            def run(self):
                release.wait(5)
                super().run()

        class UnexpectedUpdater:
            def __init__(self, http):
                raise AssertionError('cancelled batch must not start checks')

        self.patch('app.services.refresh_worker.FeedUpdater', UnexpectedUpdater)
        worker = DelayedWorker([1, 2])
        self.observe(worker)
        self.addCleanup(self.stop_worker, worker)
        self.addCleanup(release.set)
        worker.start()
        worker.cancel()
        release.set()
        self.wait_worker(worker)
        self.assertEqual(self.started, [])
        self.assertEqual(self.results, [])
        self.assertEqual(self.finished, [True])
        self.assertEqual(len(self.clients), 1)
        self.assertTrue(self.clients[0].closed)
        self.assertEqual(self.logged_errors, [])

    def test_cancel_during_client_initialization_does_not_start_checks(self):
        entered = threading.Event()
        release = threading.Event()

        class BlockingHttp(self.http_class):
            def __init__(inner_self):
                super().__init__()
                entered.set()
                release.wait(5)

        class UnexpectedUpdater:
            def __init__(self, http):
                raise AssertionError('cancelled batch must not start checks')

        self.patch('app.services.refresh_worker.HttpClient', BlockingHttp)
        self.patch('app.services.refresh_worker.FeedUpdater', UnexpectedUpdater)
        worker = self.make_worker([1])
        self.addCleanup(release.set)
        worker.start()
        self.assertTrue(entered.wait(3))
        worker.cancel()
        release.set()
        self.wait_worker(worker)
        self.assertEqual(self.started, [])
        self.assertEqual(self.results, [])
        self.assertTrue(self.clients[0].closed)
        self.assertEqual(self.finished, [True])
        self.assertEqual(self.logged_errors, [])

    def test_cancel_during_updater_initialization_does_not_start_checks(self):
        entered = threading.Event()
        release = threading.Event()

        class BlockingUpdater:
            def __init__(self, http):
                entered.set()
                release.wait(5)

            async def check(self, source_id, *, next_check):
                raise AssertionError('cancelled batch must not start checks')

        self.patch('app.services.refresh_worker.FeedUpdater', BlockingUpdater)
        worker = self.make_worker([1, 2])
        self.addCleanup(release.set)
        worker.start()
        self.assertTrue(entered.wait(3))
        worker.cancel()
        release.set()
        self.wait_worker(worker)
        self.assertEqual(self.started, [])
        self.assertEqual(self.results, [])
        self.assertTrue(self.clients[0].closed)
        self.assertEqual(self.finished, [True])
        self.assertEqual(self.logged_errors, [])

    def test_check_cancelled_error_is_not_converted_to_error_result(self):
        class CancelledUpdater:
            def __init__(self, http):
                pass

            async def check(self, source_id, *, next_check):
                raise asyncio.CancelledError()

        self.patch('app.services.refresh_worker.FeedUpdater', CancelledUpdater)
        worker = self.make_worker([1], max_parallel=1)
        worker.start()
        self.wait_worker(worker)
        self.assertEqual(self.started, [1])
        self.assertEqual(self.results, [])
        self.assertEqual(self.logged_errors, [])
        self.assertTrue(self.clients[0].closed)
        self.assertEqual(self.finished, [True])

    def test_exception_in_cancelled_check_cleanup_is_logged(self):
        class FakeUpdater:
            def __init__(self, http):
                self.ready = asyncio.Event()

            async def check(self, source_id, *, next_check):
                if source_id == 1:
                    await self.ready.wait()
                    raise asyncio.CancelledError()
                self.ready.set()
                try:
                    await asyncio.sleep(30)
                finally:
                    raise RuntimeError('check cleanup failed')

        self.patch('app.services.refresh_worker.FeedUpdater', FakeUpdater)
        worker = self.make_worker([1, 2], max_parallel=2)
        worker.start()
        self.wait_worker(worker)
        self.assertEqual([(r.source_id, r.status, r.error) for r in self.results],
                         [(2, 'error', 'internal error')])
        self.assertEqual(len(self.logged_errors), 1)
        self.assertIs(self.logged_errors[0][2][0], RuntimeError)
        self.assertIsNotNone(self.logged_errors[0][2][2])
        self.assertTrue(self.clients[0].closed)
        self.assertEqual(self.finished, [True])

    def test_unexpected_worker_task_cleanup_exception_is_logged(self):
        errors = []

        class Logger:
            def error(self, message, *, exc_info):
                errors.append((message, exc_info))

        class FakeUpdater:
            def __init__(self, http):
                pass

        class FailingWorker(RefreshWorker):
            async def _consume(self, updater, remaining):
                source_id = next(remaining)
                if source_id == 1:
                    await self.ready.wait()
                    raise asyncio.CancelledError()
                self.ready.set()
                try:
                    await asyncio.sleep(30)
                finally:
                    raise RuntimeError('worker cleanup failed')

        self.patch('app.services.refresh_worker.FeedUpdater', FakeUpdater)
        self.patch('app.services.refresh_worker.log', lambda: Logger())
        worker = FailingWorker([1, 2], max_parallel=2)
        worker.ready = asyncio.Event()
        self.observe(worker)
        self.addCleanup(self.stop_worker, worker)
        worker.start()
        self.wait_worker(worker)
        self.assertEqual(len(errors), 1)
        self.assertIs(errors[0][1][0], RuntimeError)
        self.assertEqual(str(errors[0][1][1]), 'worker cleanup failed')
        self.assertIsNotNone(errors[0][1][2])
        self.assertTrue(self.clients[0].closed)
        self.assertEqual(self.finished, [True])

    def test_updater_setup_error_is_logged_and_client_is_closed(self):
        class BrokenUpdater:
            def __init__(self, http):
                raise RuntimeError('updater setup failed')

        self.patch('app.services.refresh_worker.FeedUpdater', BrokenUpdater)
        worker = self.make_worker([1])
        worker.start()
        self.wait_worker(worker)
        self.assertEqual(self.results, [])
        self.assertEqual(len(self.logged_errors), 1)
        self.assertEqual(self.logged_errors[0][0], 'Refresh worker failed')
        self.assertEqual(str(self.logged_errors[0][2][1]), 'updater setup failed')
        self.assertIsNotNone(self.logged_errors[0][2][2])
        self.assertTrue(self.clients[0].closed)
        self.assertEqual(self.finished, [True])

    def test_executor_work_is_joined_before_thread_finishes(self):
        entered = threading.Event()
        release = threading.Event()
        http_closed = threading.Event()

        class NotifyingHttp(self.http_class):
            async def close(inner_self):
                await super().close()
                http_closed.set()

        class ThreadedUpdater:
            def __init__(self, http):
                pass

            async def check(self, source_id, *, next_check):
                def blocking_work():
                    entered.set()
                    release.wait(5)
                await asyncio.to_thread(blocking_work)
                return CheckResult(source_id, 'ok')

        self.patch('app.services.refresh_worker.HttpClient', NotifyingHttp)
        self.patch('app.services.refresh_worker.FeedUpdater', ThreadedUpdater)
        worker = self.make_worker([1])
        self.addCleanup(release.set)
        worker.start()
        self.assertTrue(entered.wait(3))
        worker.cancel()
        self.assertTrue(http_closed.wait(3))
        self.assertFalse(worker.wait(50))
        self.assertEqual(self.finished, [])
        release.set()
        self.wait_worker(worker)
        self.assertEqual(self.results, [])
        self.assertEqual(self.finished, [True])
        self.assertEqual(self.logged_errors, [])

    def test_background_task_is_cancelled_and_its_exception_is_logged(self):
        background_cancelled = threading.Event()

        class BackgroundUpdater:
            def __init__(self, http):
                pass

            async def check(self, source_id, *, next_check):
                ready = asyncio.Event()

                async def background():
                    ready.set()
                    try:
                        await asyncio.sleep(30)
                    finally:
                        background_cancelled.set()
                        raise RuntimeError('background cleanup failed')

                asyncio.create_task(background())
                await ready.wait()
                return CheckResult(source_id, 'ok')

        self.patch('app.services.refresh_worker.FeedUpdater', BackgroundUpdater)
        worker = self.make_worker([1])
        with self.assertLogs('asyncio', level='ERROR') as logs:
            worker.start()
            self.wait_worker(worker)
        self.assertTrue(background_cancelled.is_set())
        self.assertTrue(any('background cleanup failed' in line for line in logs.output))
        self.assertEqual([r.source_id for r in self.results], [1])
        self.assertTrue(self.clients[0].closed)
        self.assertEqual(self.finished, [True])

    def test_qt_queued_signals_arrive_in_owner_thread(self):
        class FakeUpdater:
            def __init__(self, http):
                pass

            async def check(self, source_id, *, next_check):
                return CheckResult(source_id, 'ok')

        class Receiver(QObject):
            def __init__(self):
                super().__init__()
                self.calls = []

            @Slot(int)
            def started(self, source_id):
                self.calls.append(('started', source_id, threading.get_ident()))

            @Slot(object)
            def result(self, result):
                self.calls.append(('result', result.source_id, threading.get_ident()))

            @Slot()
            def finished(self):
                self.calls.append(('finished', None, threading.get_ident()))

        self.patch('app.services.refresh_worker.FeedUpdater', FakeUpdater)
        receiver = Receiver()
        worker = self.make_worker([7])
        worker.source_started.connect(receiver.started)
        worker.source_finished.connect(receiver.result)
        worker.finished.connect(receiver.finished)
        worker.start()
        self.wait_worker(worker)
        self.app.processEvents()
        self.assertEqual(receiver.calls, [
            ('started', 7, threading.get_ident()),
            ('result', 7, threading.get_ident()),
            ('finished', None, threading.get_ident())])

    def test_empty_batch_and_invalid_parallelism(self):
        with self.assertRaises(ValueError):
            RefreshWorker([1], max_parallel=0)
        with self.assertRaises(ValueError):
            RefreshWorker([1], max_parallel=-1)
        worker = self.make_worker([])
        worker.start()
        self.wait_worker(worker)
        self.assertEqual(self.started, [])
        self.assertEqual(self.results, [])
        self.assertEqual(self.finished, [True])
        self.assertEqual(len(self.clients), 1)
        self.assertTrue(self.clients[0].closed)

    def test_source_intervals_override_the_default_deadline(self):
        checked = []

        class FakeUpdater:
            def __init__(self, http):
                pass

            async def check(self, source_id, *, next_check):
                checked.append(next_check)
                return CheckResult(source_id, 'ok')

        self.patch('app.services.refresh_worker.FeedUpdater', FakeUpdater)
        worker = self.make_worker([7], interval_seconds=900,
                                  source_intervals={7: 120})
        before = time.time()
        worker.start()
        self.wait_worker(worker)
        after = time.time()
        self.assertEqual(len(checked), 1)
        self.assertTrue(before + 120 <= checked[0] <= after + 120)


if __name__ == '__main__':
    unittest.main()
