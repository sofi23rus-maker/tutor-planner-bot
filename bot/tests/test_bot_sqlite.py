"""Exercise imported handlers with real FSM and synthetic SQLite, no token or network."""
import inspect
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from bot.sqlite_storage import LessonStorage, StorageError
from bot.storage_middleware import StorageErrorsMiddleware
from bot import bot_handlers
from bot.lesson_service import LessonService


class BotSQLiteTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.repository = LessonStorage(Path(self.temp.name) / 'test.sqlite3')
        self.repository.initialize()
        self.service = LessonService(self.repository, clock=lambda: datetime(2030, 1, 10, 12, 0))
        self.ns = vars(bot_handlers)
        self.memory = MemoryStorage()
        self.addAsyncCleanup(self.memory.close)
        self.state = FSMContext(self.memory, StorageKey(bot_id=1, chat_id=101, user_id=101))
        self.message = SimpleNamespace(from_user=SimpleNamespace(id=101), text=None, answer=AsyncMock())

    async def call(self, name, text=None):
        self.message.text = text
        callback = self.ns[name]
        kwargs = {'service': self.service} if 'service' in inspect.signature(callback).parameters else {}
        await callback(self.message, self.state, **kwargs)

    async def add(self):
        for handler, text in [('add_lesson_handler', '/add'), ('student_handler', 'Synthetic'),
                              ('subject_handler', 'Math'), ('date_handler', '10.01.2030'),
                              ('time_handler', '15:00'), ('duration_handler', '60 минут')]:
            await self.call(handler, text)

    async def test_complete_add_view_cancel_and_non_reused_number(self):
        await self.add()
        self.assertEqual(len(self.repository.list_lessons(101)), 1)
        self.assertIsNone(await self.state.get_state())
        await self.call('day_handler', '/day')
        await self.call('schedule_date_handler', '10.01.2030')
        self.assertIn('Synthetic', self.message.answer.call_args.args[0])
        await self.call('cancel_handler', '/cancel')
        await self.call('cancel_lesson_handler', '1')
        self.assertEqual(self.repository.list_lessons(101), [])
        await self.add()
        self.assertEqual(self.repository.list_lessons(101)[0]['id'], 2)

    async def test_day_and_week_display_both_dates_for_previous_night(self):
        self.repository.add_lesson(101, dict(student='Night', subject='Math',
            date='2030-01-09', time='23:30', duration=90), 'night')
        for action in ('day', 'week'):
            self.message.answer.reset_mock()
            if action == 'day':
                await self.call('day_handler', '/day')
                await self.call('schedule_date_handler', '10.01.2030')
            else:
                await self.call('week_handler', '/week')
            replies = '\n'.join(x.args[0] for x in self.message.answer.call_args_list)
            self.assertIn('09.01.2030 23:30 — 10.01.2030 01:00', replies)
            self.assertIn('Night', replies)

    async def test_midnight_end_is_not_displayed_on_next_day_or_week(self):
        self.repository.add_lesson(101, dict(student='Ended yesterday', subject='Math',
            date='2030-01-09', time='23:30', duration=30), 'midnight')
        await self.call('day_handler', '/day')
        await self.call('schedule_date_handler', '10.01.2030')
        self.assertIn('занятий нет', self.message.answer.call_args.args[0])
        await self.call('week_handler', '/week')
        self.assertIn('занятий нет', self.message.answer.call_args.args[0])
        self.assertEqual(len(self.repository.list_lessons(101)), 1)

    async def test_calendar_overflow_replies_and_allows_correcting_date(self):
        for handler, text in [('add_lesson_handler', '/add'), ('student_handler', 'Synthetic'),
                              ('subject_handler', 'Math'), ('date_handler', '31.12.9999'),
                              ('time_handler', '23.30'), ('duration_handler', '60')]:
            await self.call(handler, text)
        self.assertIn('Введите другую дату', self.message.answer.call_args.args[0])
        self.assertEqual(await self.state.get_state(), self.ns['AddLesson'].date.state)
        self.assertEqual(self.repository.list_lessons(101), [])
        for handler, text in [('date_handler', '31.12.9999'), ('time_handler', '23.30'),
                              ('duration_handler', '29')]:
            await self.call(handler, text)
        lessons = self.repository.list_lessons(101)
        self.assertEqual(len(lessons), 1)
        self.assertEqual(lessons[0]['id'], 1)
        self.assertEqual(lessons[0]['duration'], 29)
        self.assertIsNone(await self.state.get_state())

    async def test_calendar_overflow_does_not_prevent_starting_new_dialog(self):
        await self.state.set_state(self.ns['AddLesson'].duration)
        await self.state.update_data(student='Synthetic', subject='Math',
                                     date='9999-12-31', time='23:30')
        await self.call('duration_handler', '60')
        await self.add()
        self.assertEqual(len(self.repository.list_lessons(101)), 1)

    async def test_overlap_confirmation_saves_once(self):
        await self.add()
        await self.add()
        self.assertEqual(await self.state.get_state(), self.ns['AddLesson'].confirm_overlap.state)
        self.assertEqual(len(self.repository.list_lessons(101)), 1)
        await self.call('confirm_overlap_handler', 'Да')
        self.assertEqual(len(self.repository.list_lessons(101)), 2)

    async def test_cancel_can_resume_after_day_view(self):
        await self.add()
        await self.call('cancel_handler', '/cancel')
        await self.call('day_handler', '/day')
        self.message.answer.reset_mock()
        await self.call('schedule_date_handler', '10.01.2030')
        self.assertEqual(self.message.answer.await_count, 2)
        result = self.message.answer.call_args.args[0]
        self.assertIn('Synthetic', result)
        self.assertIn('Расписание на 10.01.2030:', result)
        self.assertNotIn('Введите номер', result)
        self.assertEqual(self.message.answer.call_args_list[0].args[0],
                         'После просмотра расписания отправьте номер занятия, которое хотите отменить.')
        self.assertEqual(await self.state.get_state(), self.ns['CancelLesson'].lesson_id.state)
        await self.call('cancel_lesson_handler', '1')
        self.assertEqual(self.repository.list_lessons(101), [])
        await self.call('cancel_handler', '/cancel')
        await self.call('day_handler', '/day')
        self.message.answer.reset_mock()
        await self.call('schedule_date_handler', '10.01.2030')
        self.assertEqual(self.message.answer.await_count, 1)
        self.assertIn('занятий нет.', self.message.answer.call_args.args[0])
        self.assertIn('Выберите другую дату через /day', self.message.answer.call_args.args[0])
        self.assertNotIn('Введите номер', self.message.answer.call_args.args[0])
        self.assertEqual(await self.state.get_state(), self.ns['CancelLesson'].lesson_id.state)

    async def test_long_day_is_split_without_losing_entries(self):
        for index in range(45):
            self.repository.add_lesson(101, dict(student=f'Student {index} ' + '😀' * 100,
                subject='Math', date='2030-01-10', time='15:00', duration=60), f'long-{index}')
        await self.call('cancel_handler', '/cancel')
        await self.call('day_handler', '/day')
        self.message.answer.reset_mock()
        await self.call('schedule_date_handler', '10.01.2030')
        replies = [call.args[0] for call in self.message.answer.call_args_list]
        self.assertGreater(len(replies), 2)
        self.assertTrue(all(0 < len(text.encode('utf-16-le')) // 2 <= 4000 for text in replies))
        joined = '\n'.join(replies[1:])
        for index in range(45):
            self.assertEqual(joined.count(f'Student {index} '), 1)
        self.assertEqual(replies[0],
                         'После просмотра расписания отправьте номер занятия, которое хотите отменить.')
        oversized = '😀' * 5000
        parts = list(bot_handlers.schedule_messages([oversized]))
        self.assertEqual(''.join(parts), oversized)
        self.assertTrue(all(len(part.encode('utf-16-le')) // 2 <= 4000 for part in parts))

    async def test_users_records_are_not_shown_or_cancelled(self):
        data = dict(student='OTHER_PRIVATE_STUDENT', subject='Math', date='2030-01-10', time='15:00', duration=60)
        self.repository.add_lesson(202, data, 'other')
        await self.call('all_lessons_handler', '/all')
        await self.call('week_handler', '/week')
        await self.call('cancel_handler', '/cancel')
        await self.call('cancel_lesson_handler', '1')
        for answer in self.message.answer.call_args_list:
            self.assertNotIn('OTHER_PRIVATE_STUDENT', answer.args[0])
        self.assertEqual(len(self.repository.list_lessons(202)), 1)

    async def test_failure_after_commit_before_fsm_clear_does_not_duplicate(self):
        await self.state.update_data(student='Synthetic', subject='Math', date='2030-01-10',
                                     time='15:00', duration=60, operation_id='stable-key')
        real_clear = self.state.clear
        self.state.clear = AsyncMock(side_effect=RuntimeError('simulated FSM failure'))
        with self.assertRaises(RuntimeError):
            await self.call('finish_add_lesson')
        self.state.clear = real_clear
        await self.call('finish_add_lesson')
        self.assertEqual(len(self.repository.list_lessons(101)), 1)

    async def test_storage_error_is_reported_without_internal_details(self):
        middleware = StorageErrorsMiddleware()
        handler = AsyncMock(side_effect=StorageError('PRIVATE INTERNAL DETAILS'))
        await middleware(handler, self.message, {})
        self.assertEqual(self.message.answer.await_count, 1)
        self.assertNotIn('PRIVATE INTERNAL DETAILS', self.message.answer.call_args.args[0])
