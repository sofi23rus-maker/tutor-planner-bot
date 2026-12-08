"""Owner-scoped settings/deletion with real routing and synthetic data only."""
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock
from aiogram import Bot
from aiogram.types import Update, Message, Chat, User, CallbackQuery
from bot.application import create_dispatcher
from bot.bot_states import Settings
from bot.lesson_service import LessonService
from bot.sqlite_storage import LessonStorage, StorageError


class SettingsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.repository = LessonStorage(Path(self.temp.name) / 'test.sqlite3')
        self.repository.initialize()
        self.row = dict(student='Synthetic owner', subject='Math', date='2030-01-10', time='15:00', duration=60)
        self.repository.add_lesson(101, self.row, 'own')
        self.repository.add_lesson(202, dict(self.row, student='Other owner'), 'other')
        self.service = LessonService(self.repository, clock=lambda: datetime(2030, 1, 10, 12, 0))
        self.dp = create_dispatcher(self.service)
        self.addAsyncCleanup(self.dp.storage.close)
        self.addAsyncCleanup(self.dp.fsm.events_isolation.close)
        self.bot = Bot('123456:FAKE_TOKEN_FOR_OFFLINE_TESTS')
        self.bot.session.make_request = AsyncMock(return_value=True)
        self.addAsyncCleanup(self.bot.session.close)
        self.user = User(id=101, first_name='Synthetic', is_bot=False)
        self.context = self.dp.fsm.get_context(bot=self.bot, chat_id=101, user_id=101)
        self.sequence = 0

    def message(self, text=None, group=False):
        return Message(message_id=500, date=datetime(2030, 1, 10), from_user=self.user,
                       chat=Chat(id=-100 if group else 101, type='group' if group else 'private'), text=text)

    async def send(self, command):
        self.sequence += 1
        await self.dp.feed_update(self.bot, Update(update_id=self.sequence, message=self.message(command)))

    async def token(self):
        return (await self.context.get_data()).get('settings_token')

    async def click(self, action, token=None, group=False):
        self.sequence += 1
        value = token if token is not None else await self.token()
        callback = CallbackQuery(id=str(self.sequence), from_user=self.user, chat_instance='offline',
                                 message=self.message(group=group), data=f'settings:{value}:{action}')
        await self.dp.feed_update(self.bot, Update(update_id=self.sequence, callback_query=callback))

    def own_count(self):
        return len(self.repository.list_lessons(101))

    async def test_menu_has_two_requested_buttons_and_no_data_changes(self):
        await self.send('/settings')
        request = self.bot.session.make_request.call_args.args[1]
        self.assertEqual([row[0].text for row in request.reply_markup.inline_keyboard],
                         ['О хранении данных', 'Удалить мои данные'])
        self.assertEqual(await self.context.get_state(), Settings.menu.state)
        self.assertEqual(self.own_count(), 1)

    async def test_info_and_back_do_not_delete_records(self):
        await self.send('/settings')
        await self.click('info')
        request = self.bot.session.make_request.call_args.args[1]
        self.assertIn('резервные копии', request.text)
        self.assertIn('30 дней', request.text)
        self.assertIn('техническая отметка', request.text)
        await self.click('menu')
        self.assertEqual(self.own_count(), 1)

    async def test_request_requires_confirmation_and_keep_preserves_records(self):
        await self.send('/settings')
        await self.click('delete')
        self.assertEqual(await self.context.get_state(), Settings.confirm_delete.state)
        self.assertEqual(self.own_count(), 1)
        await self.click('keep')
        self.assertEqual(await self.context.get_state(), Settings.menu.state)
        self.assertEqual(self.own_count(), 1)

    async def test_confirmation_removes_only_current_owners_rows_and_metadata(self):
        await self.send('/settings')
        await self.click('delete')
        await self.click('confirm')
        self.assertEqual(self.own_count(), 0)
        self.assertEqual(len(self.repository.list_lessons(202)), 1)
        with closing(sqlite3.connect(str(self.repository.path))) as db:
            for table in ('users', 'operations', 'lessons'):
                self.assertEqual(db.execute(f'SELECT count(*) FROM {table} WHERE user_id=101').fetchone()[0], 0)
                self.assertEqual(db.execute(f'SELECT count(*) FROM {table} WHERE user_id=202').fetchone()[0], 1)
        self.assertIsNone(await self.context.get_state())

    async def test_replayed_confirmation_cannot_delete_new_records(self):
        await self.send('/settings')
        await self.click('delete')
        token = await self.token()
        await self.click('confirm', token)
        self.repository.add_lesson(101, self.row, 'new')
        await self.click('confirm', token)
        self.assertEqual(self.own_count(), 1)

    async def test_old_confirmation_rejected_after_new_command(self):
        for command in ('/add', '/start'):
            await self.send('/settings')
            await self.click('delete')
            token = await self.token()
            await self.send(command)
            await self.click('confirm', token)
            self.assertEqual(self.own_count(), 1)

    async def test_confirm_on_menu_without_request_does_not_delete(self):
        await self.send('/settings')
        await self.click('confirm')
        self.assertEqual(self.own_count(), 1)

    async def test_group_callback_cannot_delete_data(self):
        await self.send('/settings')
        await self.click('delete')
        self.bot.session.make_request.reset_mock()
        await self.click('confirm', group=True)
        self.bot.session.make_request.assert_not_awaited()
        self.assertEqual(self.own_count(), 1)

    async def test_non_ascii_or_wrong_token_does_not_delete(self):
        await self.send('/settings')
        await self.click('delete')
        for token in ('другой', 'wrong-token'):
            await self.click('confirm', token)
        self.assertEqual(self.own_count(), 1)

    async def test_storage_failure_does_not_claim_success_and_keeps_confirmation(self):
        await self.send('/settings')
        await self.click('delete')
        self.service.delete_user_data = AsyncMock(side_effect=StorageError('PRIVATE INTERNAL DATA'))
        with self.assertLogs(level='ERROR'):
            await self.click('confirm')
        self.assertEqual(self.own_count(), 1)
        self.assertEqual(await self.context.get_state(), Settings.confirm_delete.state)
        requests = [call.args[1] for call in self.bot.session.make_request.call_args_list]
        self.assertFalse(any('PRIVATE INTERNAL DATA' in str(request) for request in requests))
        self.assertFalse(any('Ваши данные из рабочей базы удалены' in str(request) for request in requests))

    async def test_failed_delete_transaction_restores_all_owner_data(self):
        with closing(sqlite3.connect(str(self.repository.path))) as db:
            db.execute('''CREATE TRIGGER simulated_delete_failure BEFORE DELETE ON users
                BEGIN SELECT RAISE(ABORT, 'simulated failure'); END''')
            db.commit()
        with self.assertRaises(StorageError):
            self.repository.delete_user_data(101)
        self.assertEqual(self.own_count(), 1)
        self.assertEqual(len(self.repository.list_lessons(202)), 1)
        with closing(sqlite3.connect(str(self.repository.path))) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM operations WHERE user_id=101').fetchone()[0], 1)

    async def test_deleted_profile_can_start_fresh_without_old_metadata(self):
        self.repository.delete_user_data(101)
        self.assertEqual(self.repository.add_lesson(101, self.row, 'own'), 1)
