"""Real routers and temporary SQLite; Telegram transport is mocked."""
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock
from aiogram import Bot
from aiogram.types import Update, Message, Chat, User
from bot.application import create_dispatcher
from bot.bot_states import FindFreeTime, AddLesson
from bot.lesson_service import LessonService
from bot.sqlite_storage import LessonStorage


class FreeTimeRoutingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.repository=LessonStorage(Path(self.temp.name)/'synthetic.sqlite3');self.repository.initialize()
        self.service=LessonService(self.repository,clock=lambda:datetime(2030,1,10,12))
        self.dp=create_dispatcher(self.service)
        self.addAsyncCleanup(self.dp.storage.close);self.addAsyncCleanup(self.dp.fsm.events_isolation.close)
        self.bot=Bot('123456:FAKE_TOKEN_FOR_OFFLINE_TESTS')
        self.bot.session.make_request=AsyncMock(return_value=True)
        self.addAsyncCleanup(self.bot.session.close)
        self.context=self.dp.fsm.get_context(bot=self.bot,chat_id=101,user_id=101)
        self.sequence=0

    async def send(self,text=None,group=False):
        self.sequence+=1
        message=Message(message_id=self.sequence,date=datetime(2030,1,10),
            chat=Chat(id=-100 if group else 101,type='group' if group else 'private'),
            from_user=User(id=101,is_bot=False,first_name='Synthetic'),text=text)
        await self.dp.feed_update(self.bot,Update(update_id=self.sequence,message=message))

    def answer(self):
        return self.bot.session.make_request.call_args.args[1].text

    def add(self,user,start,duration,key):
        self.repository.add_lesson(user,dict(student='Synthetic',subject='Math',
            date='2030-01-11',time=start,duration=duration),key)

    async def search(self,values=('/free','11.01','30','9','14')):
        for value in values:await self.send(value)

    async def test_complete_search_preserves_lessons_and_ignores_other_owner(self):
        self.add(101,'10:00',60,'own');self.add(202,'09:00',60,'other')
        before=self.repository.list_lessons(101)
        await self.search()
        result=self.answer()
        self.assertIn('09:00–10:00',result);self.assertIn('09:00–09:30',result)
        self.assertIn('11:00–14:00',result);self.assertIn('11:00–13:30',result)
        self.assertIn('Занятие не записано',result)
        self.assertIn('Занятые интервалы:\n\n10:00–11:00 · Synthetic',result)
        self.assertEqual(self.repository.list_lessons(101),before)
        self.assertEqual(len(self.repository.list_lessons(202)),1)
        self.assertIsNone(await self.context.get_state())

    async def test_no_matching_gap(self):
        self.add(101,'09:00',300,'busy')
        await self.search()
        self.assertIn('подходящих промежутков нет',self.answer())

    async def test_midnight_is_accepted_only_as_end(self):
        await self.search(('/free','11.01','60','23','24'))
        self.assertIn('23:00–24:00',self.answer());self.assertIn('Можно начать: 23:00',self.answer())

    async def test_invalid_date_duration_and_time_keep_current_step(self):
        await self.send('/free')
        for value in ('32.12','09.01.2030',None):
            await self.send(value);self.assertEqual(await self.context.get_state(),FindFreeTime.date.state)
        await self.send('11.01')
        for value in ('0','два часа',None):
            await self.send(value);self.assertEqual(await self.context.get_state(),FindFreeTime.duration.state)
        await self.send('полчаса')
        for value in ('24:00','25',None):
            await self.send(value);self.assertEqual(await self.context.get_state(),FindFreeTime.start.state)
        await self.send('9.30')
        for value in ('9','9:30','25:00',None):
            await self.send(value);self.assertEqual(await self.context.get_state(),FindFreeTime.end.state)
        await self.send('11')
        self.assertIn('09:30–11:00',self.answer())

    async def test_commands_interrupt_search_and_answers_do_not_create_lessons(self):
        await self.send('/free');await self.send('/start');await self.send('11.01')
        self.assertIsNone(await self.context.get_state())
        self.assertEqual(self.repository.list_lessons(101),[])
        await self.send('/free');await self.send('/add')
        self.assertEqual(await self.context.get_state(),AddLesson.student.state)
        await self.send('/free')
        self.assertEqual(await self.context.get_state(),FindFreeTime.date.state)
        self.assertNotIn('operation_id',await self.context.get_data())

    async def test_group_command_and_search_answers_are_ignored(self):
        await self.send('/free',group=True);await self.send('11.01',group=True)
        self.bot.session.make_request.assert_not_awaited()

    async def test_date_can_expire_during_dialogue(self):
        for value in ('/free','11.01','30','9'):await self.send(value)
        self.service.now=lambda:datetime(2030,1,12)
        await self.send('14')
        self.assertEqual(await self.context.get_state(),FindFreeTime.date.state)
        self.assertIn('дата уже прошла',self.answer())

    async def test_today_excludes_elapsed_minutes(self):
        await self.search(('/free','10.01','30','9','14'))
        self.assertIn('12:01–14:00',self.answer())
        self.assertIn('12:01–13:30',self.answer())

    async def test_busy_list_excludes_other_owner_and_lessons_touching_window(self):
        for user, start, duration, name in (
            (101, '08:00', 60, 'Before'),
            (101, '10:00', 60, 'Inside'),
            (101, '14:00', 30, 'After'),
            (202, '11:00', 60, 'OTHER_PRIVATE_STUDENT'),
        ):
            self.repository.add_lesson(user, dict(student=name, subject='Math',
                date='2030-01-11', time=start, duration=duration), name)
        await self.search()
        result = self.answer()
        self.assertIn('10:00–11:00 · Inside', result)
        for excluded in ('Before', 'After', 'OTHER_PRIVATE_STUDENT'):
            self.assertNotIn(excluded, result)

    async def test_busy_lesson_from_previous_day_keeps_date_and_actual_start(self):
        self.repository.add_lesson(101, dict(student='Overnight', subject='Math',
            date='2030-01-10', time='23:30', duration=60), 'overnight')
        await self.search(('/free', '11.01', '30', '0', '2'))
        self.assertIn('10.01.2030 23:30–00:30 · Overnight', self.answer())
        self.assertIn('Свободно: 00:30–02:00', self.answer())

    async def test_empty_busy_list_and_midnight_ending_are_displayed(self):
        await self.search()
        self.assertIn('В выбранное время занятий нет.', self.answer())
        self.repository.add_lesson(101, dict(student='Late', subject='Math',
            date='2030-01-11', time='23:30', duration=30), 'late')
        await self.search(('/free', '11.01', '30', '23', '24'))
        self.assertIn('23:30–24:00 · Late', self.answer())
