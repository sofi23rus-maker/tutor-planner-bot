"""Real edit FSM and temporary SQLite, with a fake Telegram transport."""
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, patch
from aiogram import Bot
from aiogram.types import Message, Chat, User, Update
from bot.application import create_dispatcher
from bot.bot_states import EditLesson, AddLesson, FindFreeTime, MoveLesson
from bot.lesson_service import LessonService
from bot.sqlite_storage import LessonStorage, StorageError
from bot.edit_handlers import edit_confirm_handler


class EditRoutingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.repo = LessonStorage(Path(self.temp.name) / 'synthetic.sqlite3'); self.repo.initialize()
        self.service = LessonService(self.repo, clock=lambda: datetime(2030, 1, 10, 12))
        self.dp = create_dispatcher(self.service)
        self.addAsyncCleanup(self.dp.storage.close); self.addAsyncCleanup(self.dp.fsm.events_isolation.close)
        self.bot = Bot('123456:FAKE_TOKEN_FOR_OFFLINE_TESTS')
        self.bot.session.make_request = AsyncMock(return_value=True); self.addAsyncCleanup(self.bot.session.close)
        self.state = self.dp.fsm.get_context(bot=self.bot, chat_id=101, user_id=101)
        self.sequence = 0
        self.original = self.add()

    def add(self, owner=101, time='10:00', key='original', date='2030-01-11', duration=60):
        number = self.repo.add_lesson(owner, dict(student='Synthetic', subject='Math',
            date=date, time=time, duration=duration), key)
        return self.repo.get_lesson(owner, number)

    async def send(self, text=None, group=False):
        self.sequence += 1
        message = Message(message_id=self.sequence, date=datetime(2030, 1, 10),
            chat=Chat(id=-100 if group else 101, type='group' if group else 'private'),
            from_user=User(id=101, first_name='Synthetic', is_bot=False), text=text)
        await self.dp.feed_update(self.bot, Update(update_id=self.sequence, message=message))
        return message

    def answer(self): return self.bot.session.make_request.call_args.args[1].text

    async def prepare(self, field='1', value='New student'):
        for text in ('/edit', '1', field, value): await self.send(text)

    async def test_each_field_is_saved_only_after_confirmation(self):
        for choice, field, value, expected in (('1', 'student', 'Alice', 'Alice'),
                                               ('2', 'subject', 'Physics', 'Physics'),
                                               ('3', 'duration', 'полтора часа', 90)):
            before = self.repo.get_lesson(101, 1)
            await self.prepare(choice, value)
            self.assertEqual(self.repo.get_lesson(101, 1), before)
            await self.send(' Да ')
            self.assertEqual(self.repo.get_lesson(101, 1), dict(before, **{field: expected}))
            self.assertIsNone(await self.state.get_state())
        await self.send('да')
        self.assertEqual(len(self.repo.list_lessons(101)), 1)

    async def test_no_and_start_discard_pending_edit(self):
        for command in ('нет', '/start'):
            await self.prepare(); await self.send(command)
            self.assertIsNone(await self.state.get_state())
            self.assertEqual(self.repo.get_lesson(101, 1), self.original)

    async def test_invalid_numbers_fields_text_and_confirmation_preserve_state(self):
        await self.send('/edit')
        for text in (None, '0', '-1', '1.5', str(2**100), '999'):
            await self.send(text); self.assertEqual(await self.state.get_state(), EditLesson.lesson_id.state)
        await self.send('1')
        for text in (None, '0', '5', 'date'):
            await self.send(text); self.assertEqual(await self.state.get_state(), EditLesson.field.state)
        await self.send('ученик')
        for text in (None, ' ', 'x'*201, 'Synthetic'):
            await self.send(text); self.assertEqual(await self.state.get_state(), EditLesson.value.state)
        await self.send('Alice')
        for text in (None, 'maybe'):
            await self.send(text); self.assertEqual(await self.state.get_state(), EditLesson.confirm.state)
        self.assertEqual(self.repo.get_lesson(101, 1), self.original)

    async def test_invalid_and_unchanged_duration_do_not_reach_confirmation(self):
        for text in ('/edit', '1', '3'): await self.send(text)
        for text in (None, '0', '25 часов', 'два часа', '60', '1 час 75 минут'):
            await self.send(text); self.assertEqual(await self.state.get_state(), EditLesson.value.state)

    async def test_duration_overlap_no_and_yes_and_foreign_owner_exclusion(self):
        self.add(time='11:00', key='other'); self.add(owner=202, time='11:00')
        await self.prepare('3', '90')
        self.assertIn('пересечение', self.answer())
        self.assertEqual(len((await self.state.get_data())['edit_conflicts']), 1)
        await self.send('нет'); self.assertEqual(self.repo.get_lesson(101, 1)['duration'], 60)
        await self.prepare('3', '90'); await self.send('да')
        self.assertEqual(self.repo.get_lesson(101, 1)['duration'], 90)

    async def test_new_conflict_after_preview_requires_another_confirmation(self):
        await self.prepare('3', '90')
        self.add(time='11:00', key='new')
        await self.send('да')
        self.assertEqual(self.repo.get_lesson(101, 1)['duration'], 60)
        self.assertIn('пересечение', self.answer())
        await self.send('да'); self.assertEqual(self.repo.get_lesson(101, 1)['duration'], 90)

    async def test_stale_or_deleted_record_is_not_overwritten(self):
        await self.prepare()
        self.repo.edit_lesson(101, self.original, 'subject', 'External', 'external')
        await self.send('да')
        self.assertIn('изменено или удалено', self.answer())
        self.assertEqual(self.repo.get_lesson(101, 1)['student'], 'Synthetic')
        await self.prepare(); self.repo.cancel_lesson(101, 1); await self.send('да')
        self.assertEqual(self.repo.list_lessons(101), [])

    async def test_foreign_record_is_not_exposed_and_groups_are_ignored(self):
        self.add(owner=202)
        self.repo.cancel_lesson(101, 1)
        await self.send('/edit'); await self.send('1')
        self.assertIn('не найдено', self.answer())
        self.bot.session.make_request.reset_mock()
        await self.send('/edit', group=True); await self.send('1', group=True)
        self.bot.session.make_request.assert_not_awaited()

    async def test_schedule_lookup_keeps_number_selection(self):
        for command in ('/all', '/week', '/day'):
            await self.send('/edit'); await self.send(command)
            if command == '/day': await self.send('11.01')
            self.assertEqual(await self.state.get_state(), EditLesson.lesson_id.state)
            await self.send('1'); self.assertEqual(await self.state.get_state(), EditLesson.field.state)

    async def test_commands_interrupt_later_steps(self):
        for command, step in (('/add', AddLesson.student), ('/free', FindFreeTime.date),
                               ('/move', MoveLesson.lesson_id), ('/edit', EditLesson.lesson_id)):
            await self.prepare(); await self.send(command)
            self.assertEqual(await self.state.get_state(), step.state)
            self.assertNotIn('edit_original', await self.state.get_data())

    async def test_storage_failure_leaves_original_and_retry_is_possible(self):
        await self.prepare()
        with patch.object(self.repo, 'edit_lesson', side_effect=StorageError('PRIVATE')):
            await self.send('да')
        self.assertIn('Подтверждения изменения нет', self.answer())
        self.assertNotIn('PRIVATE', self.answer())
        self.assertEqual(self.repo.get_lesson(101, 1), self.original)
        await self.send('да'); self.assertEqual(self.repo.get_lesson(101, 1)['student'], 'New student')

    async def test_transport_failure_cannot_repeat_committed_edit(self):
        await self.prepare()
        self.bot.session.make_request.side_effect = RuntimeError('synthetic transport failure')
        with self.assertRaises(RuntimeError): await self.send('да')
        self.assertIsNone(await self.state.get_state())
        self.assertEqual(self.repo.get_lesson(101, 1)['student'], 'New student')

    async def test_fsm_clear_failure_retries_without_undoing_later_edit(self):
        await self.prepare()
        message = Message(message_id=500, date=datetime(2030, 1, 10), chat=Chat(id=101, type='private'),
            from_user=User(id=101, is_bot=False, first_name='Synthetic'), text='да')
        with patch.object(self.state, 'clear', AsyncMock(side_effect=RuntimeError('synthetic FSM failure'))):
            with self.assertRaises(RuntimeError): await edit_confirm_handler(message, self.state, self.service)
        current = self.repo.get_lesson(101, 1)
        self.repo.edit_lesson(101, current, 'subject', 'Later', 'later')
        await self.send('да')
        self.assertIn('Повторный ответ ничего не изменил', self.answer())
        self.assertEqual(self.repo.get_lesson(101, 1)['subject'], 'Later')

    async def test_name_edit_of_historical_lesson_is_allowed(self):
        self.service.now = lambda: datetime(2040, 1, 1)
        await self.prepare(); await self.send('да')
        self.assertEqual(self.repo.get_lesson(101, 1)['student'], 'New student')

    async def test_duration_overflow_is_reported_without_change(self):
        self.repo.cancel_lesson(101, 1)
        late = self.add(time='23:30', key='late', date='9999-12-31', duration=29)
        for text in ('/edit', str(late['id']), '3', '120'): await self.send(text)
        self.assertEqual(await self.state.get_state(), EditLesson.value.state)
        self.assertIn('календарь', self.answer())
        self.assertEqual(self.repo.get_lesson(101, late['id']), late)

    async def test_date_time_choice_reuses_selected_lesson_and_move_confirmation(self):
        for text in ('/edit', '1', '4'): await self.send(text)
        self.assertEqual(await self.state.get_state(), MoveLesson.date.state)
        self.assertIn('Введите новую дату', self.answer())
        data = await self.state.get_data()
        self.assertEqual(data['original'], self.original)
        self.assertNotIn('edit_original', data)
        self.assertNotIn('edit_operation_id', data)
        for text in ('12.01', '16'): await self.send(text)
        self.assertEqual(self.repo.get_lesson(101, 1), self.original)
        self.assertEqual(await self.state.get_state(), MoveLesson.confirm.state)
        await self.send('да')
        self.assertEqual(self.repo.get_lesson(101, 1), dict(self.original, date='2030-01-12', time='16:00'))

    async def test_date_time_choice_supports_text_and_no_discards_change(self):
        for text in ('/edit', '1', 'Дата и время', '12.01', '16', 'нет'): await self.send(text)
        self.assertEqual(self.repo.get_lesson(101, 1), self.original)
        self.assertIsNone(await self.state.get_state())

    async def test_date_time_choice_keeps_overlap_and_stale_record_protection(self):
        self.add(time='16:00', key='busy', date='2030-01-12')
        for text in ('/edit', '1', '4', '12.01', '16'): await self.send(text)
        self.assertIn('пересекается', self.answer())
        await self.send('нет')
        for text in ('/edit', '1'): await self.send(text)
        self.repo.edit_lesson(101, self.original, 'subject', 'External', 'external')
        for text in ('4', '12.01', '17', 'да'): await self.send(text)
        self.assertIn('изменено или удалено', self.answer())
        self.assertEqual(self.repo.get_lesson(101, 1)['date'], self.original['date'])

    async def test_date_time_choice_can_be_interrupted_without_saving(self):
        for text in ('/edit', '1', '4', '/start'): await self.send(text)
        self.assertIsNone(await self.state.get_state())
        self.assertEqual(self.repo.get_lesson(101, 1), self.original)
