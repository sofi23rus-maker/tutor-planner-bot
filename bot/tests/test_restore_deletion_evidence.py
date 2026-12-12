"""Contrast settings deletion and cancellation against a pre-deletion snapshot."""
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from shutil import copyfile

from bot.deletion_ledger import DeletionLedger
from bot.lesson_service import LessonService
from bot.privacy_storage import PrivacyRepository
from bot.sqlite_storage import LessonStorage


class RestoreDeletionEvidenceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.path = root / 'synthetic.sqlite3'
        self.log_path = root / 'synthetic_deletions.sqlite3'
        self.backups = root / 'backups'
        self.repository = self.reopen()
        self.service = LessonService(self.repository, clock=lambda: datetime(2030, 1, 1))
        self.before = {}
        for owner, student in ((101, 'Synthetic A'), (202, 'Synthetic B')):
            data = dict(student=student, subject='Math', date='2030-01-11',
                        time='10:00', duration=60)
            self.assertEqual(await self.service.add_lesson(owner, data, 'initial'), 1)
            self.before[owner] = [dict(data, id=1, user_id=owner)]
        self.snapshot = self.repository.backup(self.backups)
        self.assertEqual(self.repository.ledger.events(), [])

    def reopen(self):
        repository = PrivacyRepository(LessonStorage(self.path), DeletionLedger(self.log_path))
        repository.initialize()
        return repository

    def restore_snapshot(self):
        # Both paths belong to this test's TemporaryDirectory. Connections are
        # closed by repository operations; only the schedule file is replaced.
        copyfile(self.snapshot, self.path)
        return self.reopen()

    def evidence(self, action, after_delete, restored):
        after_restore = {owner: restored.list_lessons(owner) for owner in (101, 202)}
        print(json.dumps(dict(scenario=action, synthetic_data_only=True,
            snapshot_created_before_deletion=True, current_ledger_preserved=True,
            before=self.before, after_delete=after_delete, after_restore=after_restore,
            ledger_event_count=len(restored.ledger.events()), result='PASS'), ensure_ascii=True))

    async def test_settings_deletion_is_replayed_after_restoring_old_snapshot(self):
        # Exercise the service operation used by confirmed /settings deletion.
        self.assertEqual(await self.service.delete_user_data(101), 1)
        after_delete = {owner: await self.service.list_lessons(owner) for owner in (101, 202)}
        self.assertEqual(after_delete, {101: [], 202: self.before[202]})
        self.assertEqual(len(self.repository.ledger.events()), 1)
        restored = self.restore_snapshot()
        self.assertEqual(restored.list_lessons(101), [])
        self.assertEqual(restored.list_lessons(202), self.before[202])
        with restored.repository._connection() as db:
            self.assertIsNone(db.execute('SELECT * FROM users WHERE user_id=101').fetchone())
            self.assertEqual(db.execute('SELECT count(*) FROM operations WHERE user_id=101').fetchone()[0], 0)
        self.evidence('confirmed_settings_deletion', after_delete, restored)

    async def test_cancelled_lesson_returns_from_snapshot_without_ledger_event(self):
        # Exercise the service operation used by /cancel.
        self.assertTrue(await self.service.cancel_lesson(101, 1))
        after_delete = {owner: await self.service.list_lessons(owner) for owner in (101, 202)}
        self.assertEqual(after_delete, {101: [], 202: self.before[202]})
        self.assertEqual(self.repository.ledger.events(), [])
        restored = self.restore_snapshot()
        self.assertEqual(restored.list_lessons(101), self.before[101])
        self.assertEqual(restored.list_lessons(202), self.before[202])
        self.evidence('ordinary_cancel', after_delete, restored)
