"""Routing, scheduling rules and parsers, using synthetic data and mocked transport."""
import tempfile
import unittest
from datetime import datetime, date, time
from pathlib import Path
from unittest.mock import AsyncMock, Mock
from aiogram import Bot
from aiogram.types import Update, Message, Chat, User
from bot.application import create_dispatcher
from bot.bot_states import AddLesson
from bot.lesson_service import LessonService
from bot.sqlite_storage import LessonStorage
from bot.validators import parse_date, parse_time, StartInPast


class ParserTests(unittest.TestCase):
    def test_short_and_full_dates_use_explicit_current_year(self):
        self.assertEqual(parse_date('12.12', 2030), date(2030, 12, 12))
        self.assertEqual(parse_date('12.12.2031', 2030), date(2031, 12, 12))
        self.assertEqual(parse_date('29.02', 2032), date(2032, 2, 29))
        with self.assertRaises(ValueError):
            parse_date('29.02', 2030)

    def test_supported_time_formats_and_invalid_time(self):
        for value in ('16', '16:00', '16.00'):
            self.assertEqual(parse_time(value), time(16, 0))
        for value in ('24:00', '16:60', 'text'):
            with self.assertRaises(ValueError):
                parse_time(value)


class SchedulingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.repository = Mock()
        self.service = LessonService(self.repository, clock=lambda: datetime(2030, 1, 10, 12, 0))

    async def test_week_includes_lower_boundary_and_excludes_upper(self):
        self.repository.list_lessons.return_value = [
            dict(id=n, date=d, time='12:00', duration=60) for n, d in enumerate(('2030-01-09', '2030-01-10',
                                                    '2030-01-16', '2030-01-17'), 1)]
        result = await self.service.week_lessons(101, date(2030, 1, 10))
        self.assertEqual([x['id'] for x in result], [2, 3])
        self.repository.list_lessons.assert_called_once_with(101)

    async def test_overlap_across_midnight_and_touching_boundaries(self):
        self.repository.list_lessons.return_value = [
            dict(id=1, date='2030-01-10', time='23:30', duration=60),
            dict(id=2, date='2030-01-11', time='01:00', duration=60)]
        data = dict(date='2030-01-11', time='00:15', duration=45)
        result = await self.service.find_overlapping_lessons(101, data)
        self.assertEqual([x['id'] for x in result], [1])
        data.update(time='00:30', duration=30)
        self.assertEqual(await self.service.find_overlapping_lessons(101, data), [])

    async def test_final_future_validation_before_write(self):
        with self.assertRaises(StartInPast):
            await self.service.add_lesson(101, dict(date='2030-01-10', time='12:00'), 'key')
        self.repository.add_lesson.assert_not_called()


class RoutingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.repository = LessonStorage(Path(self.temp.name) / 'test.sqlite3')
        self.repository.initialize()
        self.service = LessonService(self.repository, clock=lambda: datetime(2030, 1, 10, 12, 0))
        self.dp = create_dispatcher(self.service)
        self.addAsyncCleanup(self.dp.storage.close)
        self.addAsyncCleanup(self.dp.fsm.events_isolation.close)
        # A deliberately fake token and transport: no configuration or network access.
        self.bot = Bot('123456:FAKE_TOKEN_FOR_OFFLINE_TESTS')
        self.bot.session.make_request = AsyncMock(return_value=True)
        self.addAsyncCleanup(self.bot.session.close)
        self.sequence = 0

    async def send(self, text, chat_type='private', user_id=101):
        self.sequence += 1
        message = Message(message_id=self.sequence, date=datetime(2030, 1, 10),
                          chat=Chat(id=user_id if chat_type == 'private' else -100, type=chat_type),
                          from_user=User(id=user_id, is_bot=False, first_name='Synthetic'), text=text)
        await self.dp.feed_update(self.bot, Update(update_id=self.sequence, message=message))

    async def test_real_router_injects_service_and_completes_dialogue(self):
        for value in ('/add', 'Synthetic', 'Math', '10.01.2030', '15', '60'):
            await self.send(value)
        lessons = self.repository.list_lessons(101)
        self.assertEqual(len(lessons), 1)
        self.assertEqual(lessons[0]['time'], '15:00')
        self.assertGreater(self.bot.session.make_request.await_count, 0)
        await self.send('/day')
        await self.send('10.01')
        await self.send('/cancel')
        await self.send('/week')
        await self.send('1')
        self.assertEqual(self.repository.list_lessons(101), [])

    async def test_groups_do_not_receive_answers_or_create_dialogue(self):
        for command in ('/start', '/all', '/add'):
            await self.send(command, chat_type='group')
        self.bot.session.make_request.assert_not_awaited()
        self.assertEqual(self.repository.list_lessons(101), [])

    async def test_command_during_input_is_not_saved_as_student_name(self):
        await self.send('/add')
        await self.send('/week')
        context = self.dp.fsm.get_context(bot=self.bot, chat_id=101, user_id=101)
        self.assertIsNone(await context.get_state())
        self.assertNotIn('student', await context.get_data())

    async def test_two_dispatchers_get_distinct_routers(self):
        other = create_dispatcher(self.service)
        self.addAsyncCleanup(other.storage.close)
        self.addAsyncCleanup(other.fsm.events_isolation.close)
        self.assertIsNot(self.dp.sub_routers[0], other.sub_routers[0])
