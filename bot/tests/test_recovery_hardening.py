"""Regression cases from the independent privacy review, using temporary data."""
import asyncio
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime
from pathlib import Path
from shutil import copyfile
from unittest.mock import Mock, AsyncMock, patch
from bot.application import automatic_backups
from bot.backup_policy import maintain_backups, cleanup_backups
from bot.privacy_storage import DeletionLedger, PrivacyRepository
from bot.sqlite_storage import LessonStorage, StorageError


class LedgerRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.raw = LessonStorage(self.root / 'lessons.sqlite3')
        self.raw.initialize()
        self.row = dict(student='Synthetic', subject='Math', date='2030-01-10', time='15:00', duration=60)
        self.raw.add_lesson(101, self.row, 'own')
        self.path = self.root / 'deletions.sqlite3'

    def open(self):
        result = PrivacyRepository(self.raw, DeletionLedger(self.path))
        result.initialize()
        return result

    def test_interrupted_first_publication_leaves_no_broken_final_files(self):
        ledger = DeletionLedger(self.path)
        with patch('bot.deletion_ledger.os.replace', side_effect=OSError('simulated publish failure')):
            with self.assertRaises(StorageError):
                ledger.initialize()
        self.assertFalse(self.path.exists())
        self.assertFalse(ledger.identity.exists())
        self.assertEqual(len(self.open().list_lessons(101)), 1)

    def test_interrupted_mirror_setup_can_resume_from_complete_primary(self):
        ledger = DeletionLedger(self.path)
        with patch.object(ledger, '_copy_verified', side_effect=StorageError('simulated copy failure')):
            with self.assertRaises(StorageError):
                ledger.initialize()
        self.assertTrue(self.path.exists())
        self.assertFalse(ledger.identity.exists())
        result = self.open()
        self.assertTrue(result.ledger.mirror.exists())
        self.assertTrue(result.ledger.identity.exists())
        self.assertEqual(len(result.list_lessons(101)), 1)

    def test_interrupted_identity_publication_can_resume(self):
        ledger = DeletionLedger(self.path)
        with patch.object(ledger, '_write_identity', side_effect=StorageError('simulated marker failure')):
            with self.assertRaises(StorageError):
                ledger.initialize()
        self.assertEqual(len(self.open().list_lessons(101)), 1)

    def test_existing_legacy_ledger_gets_current_mirror_without_losing_requests(self):
        result = self.open()
        result.delete_user_data(101)
        expected = result.ledger.events()
        result.ledger.mirror.unlink()  # Legacy deployments had no mirror.
        upgraded = self.open()
        self.assertEqual(upgraded.ledger.events(), expected)
        self.assertEqual(upgraded.ledger._inspect(upgraded.ledger.path),
                         upgraded.ledger._inspect(upgraded.ledger.mirror))

    def test_corrupt_primary_recovers_latest_deletion_and_filters_old_schedule(self):
        result = self.open()
        snapshot = result.backup(self.root / 'backups')
        result.delete_user_data(101)
        self.path.write_bytes(b'corrupt synthetic primary')
        copyfile(snapshot, self.raw.path)
        recovered = self.open()
        self.assertEqual(recovered.list_lessons(101), [])
        self.assertEqual(len(recovered.ledger.events()), 1)

    def test_corrupt_mirror_is_replaced_from_valid_primary(self):
        result = self.open()
        result.delete_user_data(101)
        result.ledger.mirror.write_bytes(b'corrupt synthetic mirror')
        self.assertEqual(len(self.open().ledger.events()), 1)

    def test_loss_of_both_logs_refuses_empty_reset(self):
        result = self.open()
        result.delete_user_data(101)
        self.path.unlink()
        result.ledger.mirror.unlink()
        result.ledger.identity.unlink()
        with self.assertRaises(StorageError):
            self.open()
        self.assertFalse(self.path.exists())

    def test_two_valid_but_different_histories_require_manual_recovery(self):
        result = self.open()
        result.delete_user_data(101)
        with closing(sqlite3.connect(str(result.ledger.mirror))) as db:
            db.execute('UPDATE deletions SET owner_hash=?', ('a' * 64,))
            db.commit()
        with self.assertRaises(StorageError):
            self.open()

    def test_failure_writing_mirror_rolls_back_both_logs_and_keeps_schedule(self):
        result = self.open()
        with closing(sqlite3.connect(str(result.ledger.mirror))) as db:
            db.execute('''CREATE TRIGGER simulated_mirror_failure BEFORE INSERT ON deletions
                BEGIN SELECT RAISE(ABORT, 'simulated failure'); END''')
            db.commit()
        with self.assertRaises(StorageError):
            result.delete_user_data(101)
        self.assertEqual(result.ledger.events(), [])
        self.assertEqual(len(result.list_lessons(101)), 1)
        self.assertEqual(result.ledger._inspect(self.path), result.ledger._inspect(result.ledger.mirror))

    def test_missing_mirror_does_not_accept_unreplicated_deletion(self):
        result = self.open()
        result.ledger.mirror.unlink()
        with self.assertRaises(StorageError):
            result.delete_user_data(101)
        self.assertEqual(result.ledger.events(), [])
        self.assertEqual(len(result.list_lessons(101)), 1)

    def test_missing_privacy_state_row_cannot_reset_history(self):
        result = self.open()
        result.delete_user_data(101)
        with closing(sqlite3.connect(str(self.raw.path))) as db:
            db.execute('DELETE FROM privacy_state')
            db.commit()
        with self.assertRaises(StorageError):
            self.open()


class CleanupRegressionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.storage = LessonStorage(self.root / 'main.sqlite3')
        self.storage.initialize()
        self.directory = self.root / 'backups'
        self.directory.mkdir()

    def test_expired_orphan_temporary_database_and_companions_are_removed(self):
        basename = 'lessons-20000101-000000-' + 'a' * 32
        paths = [self.directory / (basename + suffix) for suffix in ('.tmp', '.tmp-journal', '.tmp-wal', '.tmp-shm')]
        copyfile(self.storage.path, paths[0])
        for path in paths[1:]:
            path.write_bytes(b'synthetic companion')
        maintain_backups(self.storage, self.directory)
        self.assertTrue(all(not path.exists() for path in paths))

    def test_failed_snapshot_still_expires_old_copy_but_keeps_fresh_copy(self):
        old = self.directory / ('lessons-20000101-000000-' + 'a' * 32 + '.sqlite3')
        fresh = self.directory / ('lessons-' + datetime.now().strftime('%Y%m%d-%H%M%S') + '-' + 'b' * 32 + '.sqlite3')
        for path in (old, fresh):
            copyfile(self.storage.path, path)
        with patch.object(self.storage, 'backup', side_effect=StorageError('simulated full disk')):
            with self.assertRaises(StorageError):
                maintain_backups(self.storage, self.directory)
        self.assertFalse(old.exists())
        self.assertTrue(fresh.exists())

    def test_denied_cleanup_reports_failure_instead_of_claiming_expiration(self):
        old = self.directory / ('lessons-20000101-000000-' + 'a' * 32 + '.tmp')
        copyfile(self.storage.path, old)
        with patch.object(Path, 'unlink', side_effect=PermissionError('simulated denial')):
            with self.assertRaises(StorageError):
                cleanup_backups(self.directory)
        self.assertTrue(old.exists())

    def test_unrelated_temp_file_and_fresh_orphan_are_preserved(self):
        unknown = self.directory / 'notes.tmp'
        fresh = self.directory / ('lessons-' + datetime.now().strftime('%Y%m%d-%H%M%S') + '-' + 'a' * 32 + '.tmp')
        for path in (unknown, fresh):
            path.write_bytes(b'synthetic')
        cleanup_backups(self.directory)
        self.assertTrue(unknown.exists() and fresh.exists())

    def test_one_locked_expired_file_does_not_block_removal_of_other_files(self):
        # Exercise equivalent spellings of a path, as on Windows CI runners.
        directory = self.directory / '..' / self.directory.name
        locked = directory / ('lessons-20000101-000000-' + 'a' * 32 + '.tmp')
        other = directory / ('lessons-20000101-000000-' + 'b' * 32 + '.tmp')
        for path in (locked, other):
            copyfile(self.storage.path, path)
        original_unlink = Path.unlink

        def selective_unlink(path, *args, **kwargs):
            if path.resolve() == locked.resolve():
                raise PermissionError('simulated locked file')
            return original_unlink(path, *args, **kwargs)

        with patch.object(Path, 'unlink', selective_unlink):
            with self.assertRaises(StorageError):
                cleanup_backups(self.directory)
        self.assertTrue(locked.exists())
        self.assertFalse(other.exists())


class CleanupSchedulerTests(unittest.IsolatedAsyncioTestCase):
    async def test_cleanup_runs_hourly_without_waiting_for_daily_snapshot(self):
        sleep = AsyncMock(side_effect=[None, asyncio.CancelledError()])
        with patch('bot.application.asyncio.sleep', sleep), \
                patch('bot.application.cleanup_backups') as cleanup, patch('bot.application.maintain_backups') as snapshot:
            with self.assertRaises(asyncio.CancelledError):
                await automatic_backups(Mock(), Path('unused-synthetic-directory'), clock=Mock(side_effect=[0, 3600]))
        cleanup.assert_called_once()
        snapshot.assert_not_called()
        self.assertEqual(sleep.await_args_list[0].args, (3600,))
