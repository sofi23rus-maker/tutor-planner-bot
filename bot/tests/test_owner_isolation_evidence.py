"""Two owners with lesson #1: real routing and temporary SQLite, no network."""
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock

from aiogram import Bot
from aiogram.types import Chat, Message, Update, User
from bot.application import create_dispatcher
from bot.deletion_ledger import DeletionLedger
from bot.lesson_service import LessonService
from bot.privacy_storage import PrivacyRepository
from bot.sqlite_storage import LessonStorage


class OwnerIsolationEvidenceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.database = root / 'synthetic.sqlite3'
        self.ledger = root / 'synthetic_deletions.sqlite3'
        self.repository = self.reopen()
        self.before = {}
        for owner, student, day, time in (
                (101, 'Synthetic A', '2030-01-11', '10:00'),
                (202, 'Synthetic B', '2030-01-12', '15:00')):
            data = dict(student=student, subject='Math', date=day, time=time, duration=60)
            number = self.repository.add_lesson(owner, data, 'initial')
            self.assertEqual(number, 1)
            self.before[owner] = dict(data, user_id=owner, id=1)
            self.assertEqual(self.repository.get_lesson(owner, 1), self.before[owner])
        self.service = LessonService(self.repository, clock=lambda: datetime(2030, 1, 10, 12))
        self.dp = create_dispatcher(self.service)
        self.addAsyncCleanup(self.dp.storage.close)
        self.addAsyncCleanup(self.dp.fsm.events_isolation.close)
        self.bot = Bot('123456:FAKE_TOKEN_FOR_OFFLINE_TESTS')
        self.bot.session.make_request = AsyncMock(return_value=True)
        self.addAsyncCleanup(self.bot.session.close)
        self.sequence = 0

    def reopen(self):
        repository = PrivacyRepository(LessonStorage(self.database), DeletionLedger(self.ledger))
        repository.initialize()
        return repository

    async def send(self, owner, text):
        self.sequence += 1
        message = Message(message_id=self.sequence, date=datetime(2030, 1, 10, 12),
            chat=Chat(id=owner, type='private'),
            from_user=User(id=owner, first_name='Synthetic', is_bot=False), text=text)
        await self.dp.feed_update(self.bot, Update(update_id=self.sequence, message=message))

    def evidence(self, action, after):
        print(json.dumps(dict(scenario=action, synthetic_data_only=True,
            before=self.before, after=after, compared_fields=[
                'id', 'user_id', 'student', 'subject', 'date', 'time', 'duration'],
            result='PASS'), ensure_ascii=True, sort_keys=True))

    async def test_move_number_one_preserves_other_owner_after_reopen(self):
        for text in ('/move', '1', '13.01.2030', '12:00', 'да'):
            await self.send(101, text)
        expected = dict(self.before[101], date='2030-01-13', time='12:00')
        for repository in (self.repository, self.reopen()):
            self.assertEqual(repository.get_lesson(101, 1), expected)
            self.assertEqual(repository.list_lessons(101), [expected])
            self.assertEqual(repository.get_lesson(202, 1), self.before[202])
            self.assertEqual(repository.list_lessons(202), [self.before[202]])
        self.evidence('move_owner_101_lesson_1', {101: expected, 202: self.before[202]})

    async def test_cancel_number_one_preserves_other_owner_after_reopen(self):
        for text in ('/cancel', '1'):
            await self.send(101, text)
        for repository in (self.repository, self.reopen()):
            self.assertIsNone(repository.get_lesson(101, 1))
            self.assertEqual(repository.list_lessons(101), [])
            self.assertEqual(repository.get_lesson(202, 1), self.before[202])
            self.assertEqual(repository.list_lessons(202), [self.before[202]])
        self.evidence('cancel_owner_101_lesson_1', {101: None, 202: self.before[202]})
