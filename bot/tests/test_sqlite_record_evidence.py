"""Compare all seven fields via a fresh raw SQLite connection after changes."""
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime
from pathlib import Path

from bot.deletion_ledger import DeletionLedger
from bot.lesson_service import LessonService
from bot.privacy_storage import PrivacyRepository
from bot.sqlite_storage import LessonStorage


class SQLiteRecordEvidenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_two_records_match_independent_expectations_after_reopen(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'synthetic.sqlite3'
            repository = PrivacyRepository(LessonStorage(path),
                DeletionLedger(Path(folder) / 'synthetic_deletions.sqlite3'))
            repository.initialize()
            service = LessonService(repository, clock=lambda: datetime(2030, 1, 1))
            before = [
                dict(id=1, user_id=101, student='Тестовый ученик А', subject='Математика',
                     date='2030-01-11', time='10:00', duration=60),
                dict(id=2, user_id=101, student='Тестовый ученик Б', subject='Английский',
                     date='2030-01-12', time='15:00', duration=45),
            ]
            expected = [
                dict(id=1, user_id=101, student='Тестовый ученик А (изменён)', subject='Физика',
                     date='2030-01-13', time='12:00', duration=90),
                dict(id=2, user_id=101, student='Тестовый ученик Б', subject='Английский',
                     date='2030-01-12', time='15:00', duration=45),
            ]
            for record in before:
                number = await service.add_lesson(101, record, f"seed-{record['id']}")
                self.assertEqual(number, record['id'])
            self.assertEqual(await service.list_lessons(101), before)
            for field in ('student', 'subject', 'duration'):
                original = await service.get_lesson(101, 1)
                await service.edit_lesson(101, original, field, expected[0][field], f'edit-{field}')
            original = await service.get_lesson(101, 1)
            await service.move_lesson(101, original, expected[0]['date'], expected[0]['time'], 'move')

            # Do not use the repository reader to verify the repository writer.
            # All application connections are closed; read through a new connection.
            with closing(sqlite3.connect(path)) as db:
                db.row_factory = sqlite3.Row
                actual = [dict(row) for row in db.execute('''SELECT id,user_id,student,subject,
                    date,time,duration FROM lessons ORDER BY user_id,id''')]
                integrity = db.execute('PRAGMA integrity_check').fetchone()[0]
            self.assertEqual(integrity, 'ok')
            self.assertEqual(len(actual), 2)
            fields = ('id', 'user_id', 'student', 'subject', 'date', 'time', 'duration')
            comparisons = []
            for initial, wanted, found in zip(before, expected, actual):
                for field in fields:
                    with self.subTest(lesson_id=wanted['id'], field=field):
                        self.assertEqual(found[field], wanted[field])
                    comparisons.append(dict(lesson_id=wanted['id'], field=field,
                        before=initial[field], expected=wanted[field], actual=found[field],
                        changed=initial[field] != wanted[field], matches=found[field] == wanted[field]))
            self.assertEqual(actual[1], before[1])
            print(json.dumps(dict(synthetic_data_only=True, verification='fresh sqlite3 connection',
                before=before, expected=expected, actual=actual, comparisons=comparisons,
                integrity_check=integrity, result='PASS'), ensure_ascii=True))
