"""Repository tests on temporary synthetic databases, without the bot or .env."""
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from shutil import copyfile

from bot.sqlite_storage import LessonStorage, OperationConflict, StorageError


class SQLiteStorageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.storage = LessonStorage(self.directory / 'test.sqlite3')
        self.storage.initialize()
        self.data = {'student': 'Synthetic student', 'subject': 'Math',
                     'date': '2030-01-10', 'time': '15:00', 'duration': 60}

    def add(self, user_id=101, key='one', **changes):
        return self.storage.add_lesson(user_id, dict(self.data, **changes), key)

    def test_round_trip_after_reopening_and_unicode(self):
        self.add(student='Тестовый ученик')
        reopened = LessonStorage(self.storage.path)
        reopened.initialize()
        lessons = reopened.list_lessons(101)
        self.assertEqual(len(lessons), 1)
        self.assertEqual(lessons[0]['student'], 'Тестовый ученик')
        self.assertEqual(lessons[0]['duration'], 60)

    def test_calendar_overflow_does_not_write_or_consume_number(self):
        with self.assertRaises(OverflowError):
            self.add(date='9999-12-31', time='23:30', duration=60)
        self.assertEqual(self.storage.list_lessons(101), [])
        self.assertEqual(self.add(), 1)

    def test_users_have_independent_numbering_and_records(self):
        self.assertEqual(self.add(), 1)
        self.assertEqual(self.add(202), 1)
        self.assertEqual(self.add(101, 'two'), 2)
        self.assertEqual([x['id'] for x in self.storage.list_lessons(101)], [1, 2])
        self.assertEqual(len(self.storage.list_lessons(202)), 1)
        self.assertEqual(self.storage.list_lessons(303), [])

    def test_cancel_does_not_reuse_highest_number(self):
        self.add()
        self.assertTrue(self.storage.cancel_lesson(101, 1))
        self.assertEqual(self.storage.list_lessons(101), [])
        self.assertEqual(self.add(key='two'), 2)

    def test_cancel_only_affects_owner(self):
        self.add()
        self.assertFalse(self.storage.cancel_lesson(202, 1))
        self.assertEqual(len(self.storage.list_lessons(101)), 1)
        self.assertFalse(self.storage.cancel_lesson(101, 999))

    def test_same_operation_cannot_add_twice_after_reopen(self):
        self.add()
        reopened = LessonStorage(self.storage.path)
        self.assertEqual(reopened.add_lesson(101, self.data, 'one'), 1)
        self.assertEqual(len(reopened.list_lessons(101)), 1)
        self.assertEqual(self.add(key='two'), 2)

    def test_changed_payload_with_same_key_rejected(self):
        self.add()
        with self.assertRaises(OperationConflict):
            self.add(time='16:00')
        self.assertEqual(len(self.storage.list_lessons(101)), 1)

    def test_replayed_add_does_not_resurrect_cancelled_record(self):
        self.add()
        self.storage.cancel_lesson(101, 1)
        self.assertEqual(self.add(), 1)
        self.assertEqual(self.storage.list_lessons(101), [])

    def test_schedule_order_is_chronological(self):
        self.add(key='late', time='17:00')
        self.add(key='early', time='09:00')
        self.add(key='previous', date='2030-01-09')
        self.assertEqual([x['id'] for x in self.storage.list_lessons(101)], [3, 2, 1])

    def test_failure_rolls_back_record_counter_and_operation(self):
        with closing(sqlite3.connect(str(self.storage.path))) as db:
            db.execute('''CREATE TRIGGER simulated_failure BEFORE INSERT ON operations
                BEGIN SELECT RAISE(ABORT, 'simulated failure'); END''')
            db.commit()
        with self.assertRaises(StorageError):
            self.add()
        self.assertEqual(self.storage.list_lessons(101), [])
        with closing(sqlite3.connect(str(self.storage.path))) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM users').fetchone()[0], 0)
            db.execute('DROP TRIGGER simulated_failure')
            db.commit()
        self.assertEqual(self.add(), 1)

    def test_concurrent_unique_adds_do_not_lose_records_or_numbers(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            ids = list(pool.map(lambda number: self.add(key=str(number)), range(30)))
        self.assertEqual(sorted(ids), list(range(1, 31)))
        self.assertEqual(len(self.storage.list_lessons(101)), 30)

    def test_concurrent_retries_save_one_record(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            ids = list(pool.map(lambda _: self.add(), range(20)))
        self.assertEqual(set(ids), {1})
        self.assertEqual(len(self.storage.list_lessons(101)), 1)

    def test_backup_restore_preserves_records_and_number_counter(self):
        self.add()
        self.add(key='two')
        self.storage.cancel_lesson(101, 2)
        self.add(202)
        snapshot = self.storage.backup(self.directory / 'backups')
        restored_path = self.directory / 'restored.sqlite3'
        copyfile(snapshot, restored_path)
        restored = LessonStorage(restored_path)
        restored.initialize()
        self.assertEqual(len(restored.list_lessons(101)), 1)
        self.assertEqual(len(restored.list_lessons(202)), 1)
        self.assertEqual(restored.add_lesson(101, self.data, 'three'), 3)
        self.assertEqual(len(self.storage.list_lessons(101)), 1)

    def test_repeated_backups_do_not_replace_previous_snapshots(self):
        first = self.storage.backup(self.directory / 'backups')
        self.add()
        second = self.storage.backup(self.directory / 'backups')
        self.assertNotEqual(first, second)
        self.assertEqual(LessonStorage(first).list_lessons(101), [])
        self.assertEqual(len(LessonStorage(second).list_lessons(101)), 1)

    def test_corrupt_database_not_replaced_with_empty_one(self):
        corrupt = self.directory / 'corrupt.sqlite3'
        content = b'This is not a database'
        corrupt.write_bytes(content)
        with self.assertRaises(StorageError):
            LessonStorage(corrupt).initialize()
        self.assertEqual(corrupt.read_bytes(), content)

    def test_missing_database_does_not_silently_reset_schedule(self):
        missing = self.directory / 'missing.sqlite3'
        with self.assertRaises(StorageError):
            LessonStorage(missing).list_lessons(101)
        self.assertFalse(missing.exists())

    def test_invalid_values_rejected_without_writing(self):
        cases = [{'duration': 0}, {'duration': 1441}, {'duration': True},
                 {'student': '  '}, {'subject': 'x' * 201}, {'date': '2030-02-30'},
                 {'time': '25:00'}, {'time': '9:00'}]
        for changes in cases:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.add(**changes)
        self.assertEqual(self.storage.list_lessons(101), [])

    def test_sql_in_student_is_stored_as_text(self):
        name = "Robert'); DROP TABLE lessons;--"
        self.add(student=name)
        self.assertEqual(self.storage.list_lessons(101)[0]['student'], name)


if __name__ == '__main__':
    unittest.main()
