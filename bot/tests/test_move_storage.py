"""Atomic moves on synthetic SQLite only; no application configuration is loaded."""
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from bot.sqlite_storage import LessonStorage, MoveChanged, MoveOverlap, MoveAlreadyApplied, OperationConflict, StorageError
from bot.validators import StartInPast
from bot.privacy_storage import PrivacyRepository
from bot.deletion_ledger import DeletionLedger


class MoveStorageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.storage = LessonStorage(Path(self.temp.name) / 'synthetic.sqlite3')
        self.storage.initialize()
        self.original = self.add('10:00', 60, 'original')

    def add(self, time, duration=60, key='other', owner=101, date='2030-01-11'):
        number = self.storage.add_lesson(owner, dict(student='Synthetic', subject='Math',
            date=date, time=time, duration=duration), key)
        return next(row for row in self.storage.list_lessons(owner) if row['id'] == number)

    def move(self, key='first', time='12:00', date='2030-01-11', original=None, approved=(), clock=None):
        return self.storage.move_lesson(101, original or self.original, date, time, key, approved,
                                       clock or (lambda: datetime(2030, 1, 10, 12)))

    def test_move_preserves_id_fields_counter_and_survives_reopen(self):
        self.assertEqual(self.move(), 1)
        row = LessonStorage(self.storage.path).list_lessons(101)[0]
        self.assertEqual(row, dict(self.original, time='12:00'))
        self.assertEqual(self.add('15:00', key='new')['id'], 2)

    def test_other_owner_is_never_modified_or_considered_a_conflict(self):
        other = self.add('12:00', key='private', owner=202)
        self.move()
        self.assertEqual(self.storage.list_lessons(202), [other])
        self.storage.cancel_lesson(101, 1)
        with self.assertRaises(MoveChanged):
            self.move(key='missing')
        self.assertEqual(self.storage.list_lessons(202), [other])

    def test_deleted_or_changed_original_is_not_overwritten(self):
        self.move()
        with self.assertRaises(MoveChanged):
            self.move(key='stale', time='14:00')
        self.storage.cancel_lesson(101, 1)
        with self.assertRaises(MoveChanged):
            self.move(key='deleted')
        self.assertEqual(self.storage.list_lessons(101), [])

    def test_overlap_requires_approval_and_excludes_selected_lesson(self):
        # New time still overlaps its old slot: that alone is not a conflict.
        self.move(time='10:30')
        original = self.storage.list_lessons(101)[0]
        other = self.add('12:30', 30)
        with self.assertRaises(MoveOverlap) as error:
            self.move(key='conflict', original=original)
        self.assertEqual(error.exception.lessons, [other])
        self.assertEqual(self.storage.list_lessons(101)[0], original)
        self.move(key='conflict', original=original, approved=[other])

    def test_new_or_changed_conflicts_invalidate_previous_approval(self):
        other = self.add('12:00')
        third = self.add('12:30', 30, 'third')
        with self.assertRaises(MoveOverlap) as error:
            self.move(approved=[other])
        self.assertEqual(len(error.exception.lessons), 2)
        self.storage.cancel_lesson(101, third['id'])
        self.storage.move_lesson(101, other, '2030-01-11', '12:15', 'change',
                                clock=lambda: datetime(2030, 1, 10))
        with self.assertRaises(MoveOverlap):
            self.move(approved=[other])

    def test_removed_conflicts_do_not_require_unnecessary_approval(self):
        other = self.add('12:00')
        self.storage.cancel_lesson(101, other['id'])
        self.move(approved=[other])

    def test_touching_intervals_are_allowed(self):
        self.add('11:00', key='before')
        self.add('13:00', key='after')
        self.move()

    def test_previous_day_and_following_day_conflicts_are_detected(self):
        previous = self.add('23:30', 90, 'overnight', date='2030-01-10')
        with self.assertRaises(MoveOverlap) as error:
            self.move(time='00:15')
        self.assertEqual(error.exception.lessons, [previous])
        following = self.add('00:15', 30, 'next', date='2030-01-12')
        with self.assertRaises(MoveOverlap) as error:
            self.move(time='23:30')
        self.assertEqual(error.exception.lessons, [following])

    def test_time_is_checked_inside_write_transaction(self):
        for now in (datetime(2030, 1, 11, 12), datetime(2030, 1, 12)):
            with self.assertRaises(StartInPast):
                self.move(clock=lambda: now)
        self.assertEqual(self.storage.list_lessons(101), [self.original])

    def test_clock_is_refreshed_after_waiting_for_write_lock(self):
        import threading
        locked = threading.Event()
        now = [datetime(2030, 1, 10)]
        with ThreadPoolExecutor(max_workers=1) as pool:
            with self.storage._connection(write=True):
                def worker():
                    locked.set()
                    return self.move(clock=lambda: now[0])
                future = pool.submit(worker)
                self.assertTrue(locked.wait(2))
                now[0] = datetime(2030, 1, 11, 12)
            with self.assertRaises(StartInPast):
                future.result(timeout=10)
        self.assertEqual(self.storage.list_lessons(101), [self.original])

    def test_replay_is_idempotent_even_after_time_passes_or_cancellation(self):
        self.move()
        self.move(clock=lambda: datetime(2031, 1, 1))
        self.storage.cancel_lesson(101, 1)
        with self.assertRaises(MoveAlreadyApplied):
            self.move()
        self.assertEqual(self.storage.list_lessons(101), [])

    def test_replay_never_undoes_a_later_move_and_key_payload_is_checked(self):
        self.move()
        current = self.storage.list_lessons(101)[0]
        self.move(key='second', original=current, time='14:00')
        with self.assertRaises(MoveAlreadyApplied):
            self.move()
        self.assertEqual(self.storage.list_lessons(101)[0]['time'], '14:00')
        with self.assertRaises(OperationConflict):
            self.move(time='15:00')

    def test_parallel_repeated_operation_is_saved_once(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(list(pool.map(lambda _: self.move(), range(2))), [1, 1])
        with self.storage._connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM operations WHERE operation_id LIKE 'move:%'").fetchone()[0], 1)

    def test_parallel_different_moves_cannot_overwrite_a_stale_snapshot(self):
        def attempt(hour):
            try:
                return self.move(key=hour, time=hour)
            except MoveChanged:
                return 'changed'
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(attempt, ('12:00', '14:00')))
        self.assertCountEqual(results, [1, 'changed'])

    def test_failure_after_update_rolls_back_record_and_operation(self):
        with self.storage._connection(write=True) as db:
            db.execute("""CREATE TRIGGER fail_move BEFORE INSERT ON operations
                WHEN NEW.operation_id LIKE 'move:%'
                BEGIN SELECT RAISE(ABORT, 'synthetic failure'); END""")
        with self.assertRaises(StorageError):
            self.move()
        self.assertEqual(self.storage.list_lessons(101), [self.original])
        with self.storage._connection(write=True) as db:
            db.execute('DROP TRIGGER fail_move')
        self.move()

    def test_invalid_calendar_and_number_do_not_change_anything(self):
        for date, time in (('2030-02-30', '12:00'), ('2030-01-11', '24:00'), ('2030-1-11', '12:00')):
            with self.assertRaises(ValueError):
                self.move(date=date, time=time)
        with self.assertRaises(OverflowError):
            self.move(date='9999-12-31', time='23:30')
        with self.assertRaises(ValueError):
            self.move(original=dict(self.original, id=2**100))
        self.assertEqual(self.storage.list_lessons(101), [self.original])

    def test_privacy_wrapper_replays_deletion_before_move(self):
        ledger = DeletionLedger(Path(self.temp.name) / 'deletions.sqlite3')
        repository = PrivacyRepository(self.storage, ledger)
        repository.initialize()
        repository.move_lesson(101, self.original, '2030-01-11', '12:00', 'privacy',
                               clock=lambda: datetime(2030, 1, 10))
        current = repository.list_lessons(101)[0]
        ledger.record(101)
        with self.assertRaises(MoveChanged):
            repository.move_lesson(101, current, '2030-01-11', '14:00', 'after-delete',
                                   clock=lambda: datetime(2030, 1, 10))
        self.assertEqual(repository.list_lessons(101), [])
        with self.storage._connection() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM operations').fetchone()[0], 0)
