"""Addition deadlines on temporary databases; no bot configuration is loaded."""
import asyncio
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, closing
from datetime import datetime
from pathlib import Path

from bot.deletion_ledger import DeletionLedger
from bot.lesson_service import LessonService
from bot.privacy_storage import PrivacyRepository
from bot.sqlite_storage import LessonStorage
from bot.validators import StartInPast


class AddDeadlineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)
        self.attempted = threading.Event()
        attempted = self.attempted

        class ObservedStorage(LessonStorage):
            observe = False

            @contextmanager
            def _connection(self, write=False):
                if write and self.observe:
                    attempted.set()
                with super()._connection(write=write) as db:
                    yield db

        self.storage = ObservedStorage(self.path / 'test.sqlite3')
        self.storage.initialize()
        self.now = datetime(2030, 1, 10, 11, 59, 59)
        self.data = dict(student='Synthetic', subject='Math', date='2030-01-10',
                         time='12:00', duration=60)

    def clock(self):
        return self.now

    def blocked_add(self, repository, after_wait):
        service = LessonService(repository, clock=self.clock)
        with closing(sqlite3.connect(self.storage.path)) as blocker:
            blocker.execute('BEGIN IMMEDIATE')
            self.storage.observe = True
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(asyncio.run, service.add_lesson(101, self.data, 'delayed'))
                try:
                    self.assertTrue(self.attempted.wait(2), 'Write was not attempted')
                    self.now = after_wait
                finally:
                    blocker.rollback()
                return future.result(timeout=5)

    def assert_no_addition(self):
        with self.storage._connection() as db:
            for table in ('lessons', 'users', 'operations'):
                self.assertEqual(db.execute(f'SELECT count(*) FROM {table}').fetchone()[0], 0)
        # A rejected request must not consume a personal number or operation key.
        self.now = datetime(2030, 1, 10, 11, 59)
        self.assertEqual(self.storage.add_lesson(101, self.data, 'delayed', clock=self.clock), 1)

    def test_start_reached_while_waiting_for_sqlite_lock_is_rejected(self):
        with self.assertRaises(StartInPast):
            self.blocked_add(self.storage, datetime(2030, 1, 10, 12, 0))
        self.assert_no_addition()

    def test_expired_start_is_rejected_through_privacy_repository(self):
        repository = PrivacyRepository(self.storage, DeletionLedger(self.path / 'deletions.sqlite3'))
        repository.initialize()
        with self.assertRaises(StartInPast):
            self.blocked_add(repository, datetime(2030, 1, 10, 12, 1))
        self.assert_no_addition()

    def test_start_still_in_future_after_wait_is_saved(self):
        self.assertEqual(self.blocked_add(self.storage, datetime(2030, 1, 10, 11, 59, 59)), 1)
        self.assertEqual(len(self.storage.list_lessons(101)), 1)

    def test_completed_operation_replay_after_deadline_does_not_duplicate(self):
        self.assertEqual(self.storage.add_lesson(101, self.data, 'once', clock=self.clock), 1)
        self.now = datetime(2030, 1, 10, 12, 1)
        self.assertEqual(self.storage.add_lesson(101, self.data, 'once', clock=self.clock), 1)
        self.assertEqual(len(self.storage.list_lessons(101)), 1)
