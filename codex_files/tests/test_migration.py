import json
import tempfile
import unittest
from pathlib import Path
from codex_files.migrate_to_sqlite import migrate, check_records, print_report, safe_error
from contextlib import redirect_stdout
from io import StringIO
from codex_files.sqlite_storage import LessonStorage, StorageError


class MigrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / 'synthetic.json'
        self.target = self.root / 'data' / 'test.sqlite3'
        self.row = dict(id=17, user_id=101, student='Synthetic', subject='Math',
                        date='2026-12-08', time='15:00', duration=60)

    def write(self, records):
        self.source.write_text(json.dumps(records), encoding='utf-8')

    def test_import_preserves_ids_and_owners_and_original_bytes(self):
        self.write([self.row, dict(self.row, user_id=202, id=4)])
        original = self.source.read_bytes()
        self.assertEqual(migrate(self.source, self.target), 2)
        db = LessonStorage(self.target)
        self.assertEqual(db.list_lessons(101)[0]['id'], 17)
        self.assertEqual(db.list_lessons(202)[0]['id'], 4)
        self.assertEqual(db.add_lesson(101, self.row, 'new'), 18)
        self.assertEqual(self.source.read_bytes(), original)

    def test_repeat_import_leaves_database_and_new_records_unchanged(self):
        self.write([self.row])
        migrate(self.source, self.target)
        db = LessonStorage(self.target)
        db.add_lesson(101, self.row, 'new')
        self.assertIsNone(migrate(self.source, self.target))
        self.assertEqual(len(db.list_lessons(101)), 2)

    def test_changed_source_cannot_overwrite_existing_database(self):
        self.write([self.row])
        migrate(self.source, self.target)
        self.write([])
        with self.assertRaises(StorageError):
            migrate(self.source, self.target)
        self.assertEqual(len(LessonStorage(self.target).list_lessons(101)), 1)

    def test_invalid_second_row_leaves_no_partial_destination(self):
        self.write([self.row, dict(self.row, id=18, user_id=None)])
        with self.assertRaises(ValueError):
            migrate(self.source, self.target)
        self.assertFalse(self.target.exists())
        self.assertEqual(list(self.target.parent.glob('migration-*')), [])

    def test_duplicate_personal_id_rejected(self):
        self.write([self.row, self.row])
        with self.assertRaises(ValueError):
            migrate(self.source, self.target)
        self.assertFalse(self.target.exists())

    def test_empty_json_can_be_migrated(self):
        self.write([])
        self.assertEqual(migrate(self.source, self.target), 0)
        self.assertEqual(LessonStorage(self.target).list_lessons(101), [])

    def test_malformed_json_does_not_create_database(self):
        self.source.write_text('{broken', encoding='utf-8')
        with self.assertRaises(ValueError):
            migrate(self.source, self.target)
        self.assertFalse(self.target.exists())

    def test_diagnostics_detect_legacy_rows_without_exposing_values(self):
        private_name = 'PRIVATE_STUDENT_MUST_NOT_BE_PRINTED'
        report = check_records([dict(self.row, student=private_name),
                                dict(self.row, user_id=None),
                                dict(self.row, user_id='PRIVATE_OWNER'),
                                dict(self.row, id=0), self.row,
                                dict(self.row, id=18, duration=0)])
        self.assertEqual(report, dict(total=6, missing_owner=1, invalid_owner=1,
                                      invalid_id=1, duplicate_id=1, invalid_lesson=1))
        output = StringIO()
        with redirect_stdout(output):
            print_report(report)
        self.assertNotIn(private_name, output.getvalue())
        self.assertNotIn('PRIVATE_OWNER', output.getvalue())

    def test_error_output_does_not_include_exception_contents(self):
        for error in (ValueError('PRIVATE'), StorageError('PRIVATE'),
                      FileNotFoundError('PRIVATE'), PermissionError('PRIVATE')):
            self.assertNotIn('PRIVATE', safe_error(error))

    def test_explicit_skip_unowned_preserves_owned_ids_and_original_file(self):
        unowned = dict(self.row, id=1)
        del unowned['user_id']
        self.write([unowned, dict(self.row, id=2, user_id=None), self.row,
                    dict(self.row, user_id=202, id=4)])
        original = self.source.read_bytes()
        self.assertEqual(migrate(self.source, self.target, skip_unowned=True), 2)
        db = LessonStorage(self.target)
        self.assertEqual([row['id'] for row in db.list_lessons(101)], [17])
        self.assertEqual([row['id'] for row in db.list_lessons(202)], [4])
        self.assertEqual(db.add_lesson(101, self.row, 'new'), 18)
        self.assertEqual(self.source.read_bytes(), original)
        self.assertIsNone(migrate(self.source, self.target, skip_unowned=True))
        self.assertEqual(len(db.list_lessons(101)), 2)
        with self.assertRaises(StorageError):
            migrate(self.source, self.target)

    def test_skip_unowned_does_not_skip_other_errors_or_publish_partial_data(self):
        for invalid in [dict(self.row, user_id='101'), dict(self.row, duration=0), self.row]:
            with self.subTest(invalid=invalid):
                self.write([dict(self.row, user_id=None), self.row, invalid])
                with self.assertRaises(ValueError):
                    migrate(self.source, self.target, skip_unowned=True)
                self.assertFalse(self.target.exists())

    def test_skip_all_unowned_is_explicit_and_leaves_json_unchanged(self):
        self.write([dict(self.row, user_id=None)])
        original = self.source.read_bytes()
        self.assertEqual(migrate(self.source, self.target, skip_unowned=True), 0)
        self.assertEqual(self.source.read_bytes(), original)
        self.assertEqual(LessonStorage(self.target).list_lessons(101), [])
