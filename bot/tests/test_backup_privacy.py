"""Retention and restoration checks on temporary synthetic snapshots only."""
import sqlite3
import asyncio
import tempfile
import unittest
from contextlib import closing
from datetime import datetime
from pathlib import Path
from shutil import copyfile
from unittest.mock import Mock, AsyncMock, patch
from types import SimpleNamespace
from bot.backup_policy import maintain_backups
from bot.privacy_storage import DeletionLedger, PrivacyRepository, owner_hash
from bot.sqlite_storage import LessonStorage, StorageError


class RetentionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.now = datetime(2030, 2, 1, 12, 0)
        self.repository = Mock()
        self.new = self.snapshot('20300201-120000', 'f')
        self.repository.backup.return_value = self.new

    def snapshot(self, stamp, suffix='a'):
        path = self.directory / f'lessons-{stamp}-{suffix * 32}.sqlite3'
        path.write_bytes(b'synthetic backup placeholder')
        return path

    def test_only_older_than_30_days_removed(self):
        expired = self.snapshot('20300102-115959')
        boundary = self.snapshot('20300102-120000')
        fresh = self.snapshot('20300120-120000')
        created, count = maintain_backups(self.repository, self.directory, now=self.now)
        self.assertEqual((created, count), (self.new, 1))
        self.assertFalse(expired.exists())
        self.assertTrue(boundary.exists())
        self.assertTrue(fresh.exists())

    def test_unrelated_files_invalid_names_and_subdirectories_preserved(self):
        keep = [self.directory / 'lessons.sqlite3', self.directory / 'deletions.sqlite3',
                self.directory / 'notes.txt', self.snapshot('20309999-120000')]
        for path in keep[:3]:
            path.write_bytes(b'keep')
        subdir = self.directory / ('lessons-20000101-000000-' + 'b' * 32 + '.sqlite3')
        subdir.mkdir()
        maintain_backups(self.repository, self.directory, now=self.now)
        self.assertTrue(all(path.exists() for path in keep))
        self.assertTrue(subdir.is_dir())

    def test_failed_new_backup_does_not_suspend_expiration(self):
        old = self.snapshot('20000101-000000')
        self.repository.backup.side_effect = StorageError('simulated snapshot failure')
        with self.assertRaises(StorageError):
            maintain_backups(self.repository, self.directory, now=self.now)
        self.assertFalse(old.exists())

    def test_timestamp_comes_from_name_not_file_modification_time(self):
        old = self.snapshot('20000101-000000')
        # The file was created just now, but its snapshot timestamp is expired.
        maintain_backups(self.repository, self.directory, now=self.now)
        self.assertFalse(old.exists())


class RestorationPrivacyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.path = self.root / 'lessons.sqlite3'
        self.log_path = self.root / 'deletions.sqlite3'
        self.raw = LessonStorage(self.path)
        self.repository = PrivacyRepository(self.raw, DeletionLedger(self.log_path))
        self.repository.initialize()
        self.row = dict(student='Synthetic student', subject='Math', date='2030-01-10', time='15:00', duration=60)
        self.repository.add_lesson(101, self.row, 'own')
        self.repository.add_lesson(202, dict(self.row, student='Other owner'), 'other')

    def reopen(self):
        result = PrivacyRepository(LessonStorage(self.path), DeletionLedger(self.log_path))
        result.initialize()
        return result

    def test_old_snapshot_replays_deletion_without_removing_other_users(self):
        snapshot = self.repository.backup(self.root / 'backups')
        self.repository.delete_user_data(101)
        copyfile(snapshot, self.path)
        restored = self.reopen()
        self.assertEqual(restored.list_lessons(101), [])
        self.assertEqual(len(restored.list_lessons(202)), 1)

    def test_snapshot_created_before_privacy_support_is_also_filtered(self):
        old_path = self.root / 'legacy.sqlite3'
        legacy = LessonStorage(old_path)
        legacy.initialize()
        legacy.add_lesson(101, self.row, 'old')
        legacy.add_lesson(202, self.row, 'other')
        self.repository.delete_user_data(101)
        copyfile(old_path, self.path)
        restored = self.reopen()
        self.assertEqual(restored.list_lessons(101), [])
        self.assertEqual(len(restored.list_lessons(202)), 1)

    def test_new_data_after_deletion_survives_restart_and_new_snapshot(self):
        self.repository.delete_user_data(101)
        self.repository.add_lesson(101, self.row, 'new')
        snapshot = self.repository.backup(self.root / 'backups')
        restored = self.reopen()
        self.assertEqual(len(restored.list_lessons(101)), 1)
        copyfile(snapshot, self.path)
        self.assertEqual(len(self.reopen().list_lessons(101)), 1)

    def test_second_deletion_replayed_against_intermediate_snapshot(self):
        self.repository.delete_user_data(101)
        self.repository.add_lesson(101, self.row, 'new')
        snapshot = self.repository.backup(self.root / 'backups')
        self.repository.delete_user_data(101)
        copyfile(snapshot, self.path)
        self.assertEqual(self.reopen().list_lessons(101), [])

    def test_missing_log_is_recovered_from_current_mirror(self):
        self.repository.delete_user_data(101)
        self.log_path.unlink()
        restored = self.reopen()
        self.assertTrue(self.log_path.exists())
        self.assertEqual(restored.list_lessons(101), [])
        self.assertEqual(len(restored.ledger.events()), 1)

    def test_missing_marker_is_recovered_from_valid_history(self):
        self.repository.ledger.identity.unlink()
        restored = self.reopen()
        self.assertTrue(restored.ledger.identity.exists())

    def test_older_log_is_detected_against_newer_database(self):
        previous_log = self.root / 'previous.sqlite3'
        copyfile(self.log_path, previous_log)
        self.repository.delete_user_data(101)
        copyfile(previous_log, self.log_path)
        with self.assertRaises(StorageError):
            self.reopen()

    def test_log_contains_no_raw_owner_or_lesson_fields(self):
        self.repository.delete_user_data(101)
        with closing(sqlite3.connect(str(self.log_path))) as db:
            columns = [row[1] for row in db.execute('PRAGMA table_info(deletions)')]
            rows = db.execute('SELECT owner_hash FROM deletions').fetchall()
        self.assertEqual(columns, ['event_id', 'owner_hash', 'created_at'])
        self.assertEqual(rows, [(owner_hash(101),)])
        self.assertNotEqual(rows[0][0], '101')

    def test_failed_schedule_deletion_is_replayed_before_next_read(self):
        original = self.repository._apply_deletions
        calls = 0

        def fail_second_call():
            nonlocal calls
            calls += 1
            if calls == 2:
                raise StorageError('simulated failure after log commit')
            return original()

        with patch.object(self.repository, '_apply_deletions', side_effect=fail_second_call):
            with self.assertRaises(StorageError):
                self.repository.delete_user_data(101)
        self.assertEqual(self.repository.list_lessons(101), [])
        self.assertEqual(len(self.repository.list_lessons(202)), 1)

    def test_failed_log_write_does_not_delete_active_data(self):
        with patch.object(self.repository.ledger, 'record', side_effect=StorageError('simulated failure')):
            with self.assertRaises(StorageError):
                self.repository.delete_user_data(101)
        self.assertEqual(len(self.repository.list_lessons(101)), 1)

    def test_retention_does_not_remove_independent_deletion_history(self):
        maintain_backups(self.repository, self.root / 'backups')
        self.assertTrue(self.log_path.exists())
        self.assertTrue(self.repository.ledger.identity.exists())

    def test_confirmed_settings_deletion_is_recorded_and_survives_restore(self):
        from aiogram.fsm.context import FSMContext
        from aiogram.fsm.storage.base import StorageKey
        from aiogram.fsm.storage.memory import MemoryStorage
        from bot.lesson_service import LessonService
        from bot.settings_handlers import settings_handler, settings_callback
        snapshot = self.repository.backup(self.root / 'backups')

        async def interact():
            memory = MemoryStorage()
            try:
                state = FSMContext(memory, StorageKey(bot_id=1, chat_id=101, user_id=101))
                message = SimpleNamespace(answer=AsyncMock(), edit_text=AsyncMock())
                callback = SimpleNamespace(message=message, from_user=SimpleNamespace(id=101), answer=AsyncMock())
                service = LessonService(self.repository)
                await settings_handler(message, state)
                callback.data = 'settings:' + (await state.get_data())['settings_token'] + ':delete'
                await settings_callback(callback, state, service)
                self.assertEqual(len(self.repository.list_lessons(101)), 1)
                callback.data = 'settings:' + (await state.get_data())['settings_token'] + ':confirm'
                await settings_callback(callback, state, service)
                self.assertIsNone(await state.get_state())
            finally:
                await memory.close()

        asyncio.run(interact())
        self.assertEqual(len(self.repository.ledger.events()), 1)
        copyfile(snapshot, self.path)
        self.assertEqual(self.reopen().list_lessons(101), [])
