"""Editing and page reads against isolated synthetic SQLite repositories."""
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from bot.sqlite_storage import (LessonStorage, EditChanged, EditAlreadyApplied,
                                EditOverlap, OperationConflict, StorageError)
from bot.privacy_storage import PrivacyRepository
from bot.deletion_ledger import DeletionLedger


class EditStorageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.repo = LessonStorage(Path(self.temp.name) / 'synthetic.sqlite3'); self.repo.initialize()
        self.original = self.add()

    def add(self, owner=101, time='10:00', duration=60, key='original', date='2030-01-11'):
        number = self.repo.add_lesson(owner, dict(student='Synthetic', subject='Math',
            date=date, time=time, duration=duration), key)
        return self.repo.get_lesson(owner, number)

    def edit(self, field='student', value='New student', key='edit', original=None, approved=()):
        return self.repo.edit_lesson(101, original or self.original, field, value, key, approved)

    def test_all_editable_fields_preserve_other_fields_and_personal_number(self):
        for field, value in (('student', 'New student'), ('subject', 'Physics'), ('duration', 90)):
            original = self.repo.get_lesson(101, 1)
            self.assertEqual(self.edit(field, value, field, original), 1)
            self.assertEqual(self.repo.get_lesson(101, 1), dict(original, **{field: value}))
        self.assertEqual(self.add(time='15:00', key='new')['id'], 2)
        self.assertEqual(LessonStorage(self.repo.path).get_lesson(101, 1)['duration'], 90)

    def test_foreign_record_is_not_returned_modified_or_considered_a_conflict(self):
        private = self.add(owner=202, time='11:00')
        self.edit('duration', 90)
        self.assertEqual(self.repo.get_lesson(202, 1), private)
        self.repo.cancel_lesson(101, 1)
        self.assertIsNone(self.repo.get_lesson(101, 1))
        with self.assertRaises(EditChanged): self.edit(key='deleted')

    def test_invalid_values_and_fields_leave_original_unchanged(self):
        for field, value in (('student', ''), ('student', ' '), ('student', 'x'*201),
                             ('subject', None), ('duration', 0), ('duration', 1441),
                             ('duration', True), ('duration', 1.5), ('date', '2030-01-12')):
            with self.assertRaises((ValueError, TypeError)): self.edit(field, value)
        self.assertEqual(self.repo.get_lesson(101, 1), self.original)

    def test_duration_overlap_requires_current_confirmation(self):
        other = self.add(time='11:00', key='other')
        with self.assertRaises(EditOverlap) as error: self.edit('duration', 90)
        self.assertEqual(error.exception.lessons, [other])
        self.assertEqual(self.repo.get_lesson(101, 1), self.original)
        self.edit('duration', 90, approved=[other])
        self.assertEqual(self.repo.get_lesson(101, 1)['duration'], 90)

    def test_name_edit_does_not_reconfirm_preexisting_overlaps(self):
        self.add(time='10:30', key='other')
        self.edit()
        self.assertEqual(self.repo.get_lesson(101, 1)['student'], 'New student')

    def test_duration_touching_boundary_is_allowed_and_selected_row_is_excluded(self):
        self.add(time='12:00', key='other')
        self.edit('duration', 120)
        self.assertEqual(self.repo.get_lesson(101, 1)['duration'], 120)

    def test_new_and_changed_conflicts_invalidate_previous_approval(self):
        other = self.add(time='11:00', key='other')
        third = self.add(time='11:15', key='third')
        with self.assertRaises(EditOverlap): self.edit('duration', 90, approved=[other])
        self.repo.cancel_lesson(101, third['id'])
        self.repo.edit_lesson(101, other, 'subject', 'Changed', 'external')
        with self.assertRaises(EditOverlap): self.edit('duration', 90, approved=[other])

    def test_removed_conflicts_allow_save_and_deleted_original_is_not_recreated(self):
        other = self.add(time='11:00', key='other')
        self.repo.cancel_lesson(101, other['id'])
        self.edit('duration', 90, approved=[other])
        self.repo.cancel_lesson(101, 1)
        with self.assertRaises(EditChanged): self.edit(key='deleted')
        self.assertEqual(self.repo.list_lessons(101), [])

    def test_stale_original_cannot_overwrite_another_edit(self):
        self.edit()
        with self.assertRaises(EditChanged): self.edit('subject', 'Physics', 'stale')

    def test_repeated_operation_does_not_undo_later_changes_or_cancellation(self):
        self.edit(); self.edit()
        current = self.repo.get_lesson(101, 1)
        self.edit('subject', 'Physics', 'later', current)
        with self.assertRaises(EditAlreadyApplied): self.edit()
        self.repo.cancel_lesson(101, 1)
        with self.assertRaises(EditAlreadyApplied): self.edit()
        self.assertEqual(self.repo.list_lessons(101), [])

    def test_operation_key_cannot_be_reused_with_different_value(self):
        self.edit()
        with self.assertRaises(OperationConflict): self.edit(value='Different')

    def test_parallel_repeated_edit_is_recorded_once(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(list(pool.map(lambda _: self.edit(), range(2))), [1, 1])
        with self.repo._connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM operations WHERE operation_id LIKE 'edit:%'").fetchone()[0], 1)

    def test_parallel_different_edits_require_reselecting_stale_record(self):
        def attempt(value):
            try: return self.edit(value=value, key=value)
            except EditChanged: return 'stale'
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(list(pool.map(attempt, ('First', 'Second'))), [1, 'stale'])

    def test_failure_after_update_rolls_back_both_record_and_operation(self):
        with self.repo._connection(write=True) as db:
            db.execute("""CREATE TRIGGER fail_edit BEFORE INSERT ON operations
                WHEN NEW.operation_id LIKE 'edit:%' BEGIN SELECT RAISE(ABORT, 'synthetic'); END""")
        with self.assertRaises(StorageError): self.edit()
        self.assertEqual(self.repo.get_lesson(101, 1), self.original)
        with self.repo._connection(write=True) as db: db.execute('DROP TRIGGER fail_edit')
        self.edit()

    def test_historical_record_can_be_corrected_and_calendar_overflow_is_rejected(self):
        self.edit('duration', 90)  # Editing does not create/move a past start.
        late = self.add(time='23:30', duration=15, key='late', date='9999-12-31')
        with self.assertRaises(OverflowError): self.edit('duration', 60, 'overflow', late)

    def test_privacy_wrapper_applies_pending_deletions_before_edit_and_page(self):
        ledger = DeletionLedger(Path(self.temp.name) / 'deletions.sqlite3')
        wrapper = PrivacyRepository(self.repo, ledger); wrapper.initialize()
        wrapper.edit_lesson(101, self.original, 'student', 'Updated', 'privacy')
        original = wrapper.get_lesson(101, 1)
        ledger.record(101)
        self.assertEqual(wrapper.lesson_page(101)['total'], 0)
        self.assertIsNone(wrapper.get_lesson(101, 1))
        with self.assertRaises(EditChanged): wrapper.edit_lesson(101, original, 'subject', 'X', 'deleted')


class PageStorageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.repo = LessonStorage(Path(self.temp.name) / 'synthetic.sqlite3'); self.repo.initialize()

    def add(self, count, owner=101):
        for i in range(count):
            self.repo.add_lesson(owner, dict(student=f'Student {i}', subject='Math',
                date=f'2030-01-{12-i//24:02d}', time=f'{i%24:02d}:00', duration=30), str(i))

    def test_empty_one_page_and_exact_multiple_boundaries(self):
        self.assertEqual(self.repo.lesson_page(101), dict(lessons=[], total=0, page=0, pages=1))
        self.add(10)
        for requested, expected in ((0, 0), (1, 1), (2, 1), (10**100, 1)):
            page = self.repo.lesson_page(101, requested)
            self.assertEqual((len(page['lessons']), page['total'], page['page'], page['pages']), (5, 10, expected, 2))

    def test_all_rows_appear_once_in_date_time_id_order(self):
        self.add(37); self.add(9, owner=202)
        expected = self.repo.list_lessons(101)
        actual = []
        for page in range(8): actual.extend(self.repo.lesson_page(101, page)['lessons'])
        self.assertEqual(actual, expected)
        self.assertTrue(all(row['user_id'] == 101 for row in actual))

    def test_last_page_clamps_after_records_are_deleted(self):
        self.add(6)
        self.repo.cancel_lesson(101, 6)
        page = self.repo.lesson_page(101, 1)
        self.assertEqual((page['page'], page['pages'], len(page['lessons'])), (0, 1, 5))
        self.repo.delete_user_data(101)
        self.assertEqual(self.repo.lesson_page(101, 2)['lessons'], [])

    def test_invalid_owner_and_page_parameters_are_rejected(self):
        for owner, page, size in ((0, 0, 5), (True, 0, 5), (101, -1, 5),
                                   (101, True, 5), (101, 0, 0), (101, 0, 6)):
            with self.assertRaises(ValueError): self.repo.lesson_page(owner, page, size)
