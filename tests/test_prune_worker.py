import unittest
from unittest.mock import patch

from app.database.db import DatabaseError
from app.services.prune_worker import PruneWorker


class PruneWorkerTests(unittest.TestCase):
    def test_success_emits_integer_count_and_forwards_bookmark_policy(self):
        for preserve_bookmarks in (True, False):
            with self.subTest(preserve_bookmarks=preserve_bookmarks):
                worker = PruneWorker(14, 3, preserve_bookmarks=preserve_bookmarks)
                done = []
                failed = []
                worker.done.connect(done.append)
                worker.failed.connect(failed.append)
                with patch("app.services.prune_worker.repo.prune_items", return_value=7) as prune, \
                        patch("app.services.prune_worker.exception") as log_exception:
                    worker.run()
                prune.assert_called_once_with(
                    14, 3, preserve_bookmarks=preserve_bookmarks)
                self.assertEqual(done, [7])
                self.assertIs(type(done[0]), int)
                self.assertEqual(failed, [])
                log_exception.assert_not_called()

    def test_database_error_emits_failure_without_done_for_either_bookmark_policy(self):
        for preserve_bookmarks in (True, False):
            with self.subTest(preserve_bookmarks=preserve_bookmarks):
                worker = PruneWorker(30, 10, preserve_bookmarks=preserve_bookmarks)
                done = []
                failed = []
                worker.done.connect(done.append)
                worker.failed.connect(failed.append)
                with patch("app.services.prune_worker.repo.prune_items",
                           side_effect=DatabaseError("database is locked")) as prune, \
                        patch("app.services.prune_worker.exception") as log_exception:
                    worker.run()
                prune.assert_called_once_with(
                    30, 10, preserve_bookmarks=preserve_bookmarks)
                self.assertEqual(done, [])
                self.assertEqual(failed, ["database is locked"])
                log_exception.assert_called_once_with("Article retention pruning failed")


if __name__ == "__main__":
    unittest.main()
