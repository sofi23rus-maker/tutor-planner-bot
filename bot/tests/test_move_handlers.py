"""Actual dispatcher/FSM with a fake Telegram transport and temporary SQLite."""
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, patch
from aiogram import Bot
from aiogram.types import Update, Message, Chat, User
from bot.application import create_dispatcher
from bot.bot_states import MoveLesson, AddLesson, FindFreeTime
from bot.lesson_service import LessonService
from bot.sqlite_storage import LessonStorage, StorageError
from bot.move_handlers import move_confirm_handler


class MoveRoutingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.repository = LessonStorage(Path(self.temp.name) / 'synthetic.sqlite3')
        self.repository.initialize()
        self.service = LessonService(self.repository, clock=lambda: datetime(2030, 1, 10, 12))
        self.dp = create_dispatcher(self.service)
        self.addAsyncCleanup(self.dp.storage.close)
        self.addAsyncCleanup(self.dp.fsm.events_isolation.close)
        self.bot = Bot('123456:FAKE_TOKEN_FOR_OFFLINE_TESTS')
        self.bot.session.make_request = AsyncMock(return_value=True)
        self.addAsyncCleanup(self.bot.session.close)
        self.context = self.dp.fsm.get_context(bot=self.bot, chat_id=101, user_id=101)
        self.sequence = 0
        self.original = self.add()

    def add(self, owner=101, time='10:00', key='original', student='Synthetic', date='2030-01-11'):
        number = self.repository.add_lesson(owner, dict(student=student, subject='Math',
            date=date, time=time, duration=60), key)
        return next(row for row in self.repository.list_lessons(owner) if row['id'] == number)

    async def send(self, text=None, group=False):
        self.sequence += 1
        message = Message(message_id=self.sequence, date=datetime(2030, 1, 10),
            chat=Chat(id=-100 if group else 101, type='group' if group else 'private'),
            from_user=User(id=101, is_bot=False, first_name='Synthetic'), text=text)
        await self.dp.feed_update(self.bot, Update(update_id=self.sequence, message=message))
        return message

    def answer(self):
        return self.bot.session.make_request.call_args.args[1].text

    async def prepare(self, date='12.01', time='12'):
        for text in ('/move', '1', date, time):
            await self.send(text)

    async def test_complete_move_requires_confirmation_and_preserves_fields(self):
        await self.prepare()
        self.assertEqual(self.repository.list_lessons(101), [self.original])
        self.assertEqual(await self.context.get_state(), MoveLesson.confirm.state)
        await self.send(' Да ')
        self.assertEqual(self.repository.list_lessons(101), [dict(self.original, date='2030-01-12', time='12:00')])
        self.assertIn('№ 1 перенесено', self.answer())
        self.assertIsNone(await self.context.get_state())
        await self.send('да')
        self.assertEqual(len(self.repository.list_lessons(101)), 1)

    async def test_no_and_start_leave_original_unchanged(self):
        for last in ('нет', '/start'):
            await self.prepare()
            await self.send(last)
            self.assertEqual(self.repository.list_lessons(101), [self.original])
            self.assertIsNone(await self.context.get_state())

    async def test_invalid_numbers_dates_times_and_nontext_keep_current_step(self):
        await self.send('/move')
        for value in (None, 'abc', '0', '-1', '1.5', str(2**100), '999'):
            await self.send(value)
            self.assertEqual(await self.context.get_state(), MoveLesson.lesson_id.state)
        await self.send('1')
        for value in (None, '32.12', '09.01.2030', '29.02.2030'):
            await self.send(value)
            self.assertEqual(await self.context.get_state(), MoveLesson.date.state)
        await self.send('12.01')
        for value in (None, '25', '24:00', 'abc'):
            await self.send(value)
            self.assertEqual(await self.context.get_state(), MoveLesson.time.state)
        await self.send('16.30')
        self.assertIn('16:30', self.answer())
        for value in (None, 'ok', '1'):
            await self.send(value)
            self.assertEqual(await self.context.get_state(), MoveLesson.confirm.state)
        self.assertEqual(self.repository.list_lessons(101), [self.original])

    async def test_unchanged_date_and_time_does_not_save_or_finish(self):
        await self.prepare('11.01', '10')
        self.assertIn('уже назначено', self.answer())
        self.assertEqual(await self.context.get_state(), MoveLesson.time.state)

    async def test_today_elapsed_time_returns_to_date(self):
        await self.prepare('10.01', '12')
        self.assertEqual(await self.context.get_state(), MoveLesson.date.state)
        self.assertEqual(self.repository.list_lessons(101), [self.original])

    async def test_time_expiring_during_confirmation_leaves_original(self):
        await self.prepare()
        self.service.now = lambda: datetime(2030, 1, 12, 12)
        await self.send('да')
        self.assertEqual(await self.context.get_state(), MoveLesson.date.state)
        self.assertEqual(self.repository.list_lessons(101), [self.original])
        self.service.now = lambda: datetime(2030, 1, 10)
        for text in ('13.01', '14', 'да'):
            await self.send(text)
        self.assertEqual(self.repository.list_lessons(101)[0]['date'], '2030-01-13')

    async def test_overlap_no_and_yes_and_self_exclusion(self):
        self.add(time='12:00', key='busy', date='2030-01-12')
        await self.prepare()
        self.assertIn('пересекается', self.answer())
        await self.send('нет')
        self.assertEqual(self.repository.list_lessons(101)[0], self.original)
        await self.prepare()
        await self.send('да')
        self.assertEqual(len(self.repository.list_lessons(101)), 2)
        await self.prepare('12.01', '12:30')
        # Own lesson #1 is not listed as a conflict; #2 remains visible.
        data = await self.context.get_data()
        self.assertEqual([row['id'] for row in data['approved_conflicts']], [2])

    async def test_new_conflict_after_preview_needs_another_yes(self):
        await self.prepare()
        self.add(time='12:00', key='new', date='2030-01-12')
        await self.send('да')
        self.assertEqual(self.repository.list_lessons(101)[0], self.original)
        self.assertEqual(await self.context.get_state(), MoveLesson.confirm.state)
        self.assertIn('пересекается', self.answer())
        await self.send('да')
        self.assertEqual(self.repository.list_lessons(101)[0]['date'], '2030-01-12')

    async def test_changed_or_deleted_original_ends_stale_dialogue(self):
        await self.prepare()
        self.repository.move_lesson(101, self.original, '2030-01-13', '15:00', 'external',
                                    clock=self.service.now)
        await self.send('да')
        self.assertIn('изменено или удалено', self.answer())
        self.assertIsNone(await self.context.get_state())
        await self.prepare()
        self.repository.cancel_lesson(101, 1)
        await self.send('да')
        self.assertEqual(self.repository.list_lessons(101), [])

    async def test_other_user_cannot_be_selected_and_is_not_disclosed(self):
        private = self.add(owner=202, time='12:00', student='OTHER_PRIVATE_STUDENT', date='2030-01-12')
        self.repository.cancel_lesson(101, 1)
        await self.send('/move')
        await self.send('1')
        self.assertIn('не найдено', self.answer())
        self.assertNotIn('OTHER_PRIVATE_STUDENT', self.answer())
        self.assertEqual(self.repository.list_lessons(202), [private])

    async def test_other_users_overlaps_do_not_trigger_warning(self):
        self.add(owner=202, time='12:00', student='OTHER_PRIVATE_STUDENT', date='2030-01-12')
        await self.prepare()
        self.assertNotIn('пересекается', self.answer())
        self.assertNotIn('OTHER_PRIVATE_STUDENT', self.answer())
        await self.send('да')

    async def test_schedule_lookup_resumes_number_step_for_all_week_and_day(self):
        for command in ('/all', '/week', '/day'):
            await self.send('/move')
            await self.send(command)
            if command == '/day':
                await self.send('11.01')
            self.assertEqual(await self.context.get_state(), MoveLesson.lesson_id.state)
            await self.send('1')
            self.assertEqual(await self.context.get_state(), MoveLesson.date.state)

    async def test_empty_day_lookup_also_resumes_number_step(self):
        for value in ('/move', '/day', '15.01'):
            await self.send(value)
        self.assertEqual(await self.context.get_state(), MoveLesson.lesson_id.state)
        await self.send('1')
        self.assertEqual(await self.context.get_state(), MoveLesson.date.state)

    async def test_commands_interrupt_later_steps_and_new_move_discards_old_data(self):
        for command, expected in (('/add', AddLesson.student), ('/free', FindFreeTime.date),
                                  ('/move', MoveLesson.lesson_id)):
            await self.prepare()
            await self.send(command)
            self.assertEqual(await self.context.get_state(), expected.state)
            self.assertNotIn('original', await self.context.get_data())
        await self.prepare()
        await self.send('/all')
        self.assertIsNone(await self.context.get_state())
        await self.send('да')
        self.assertEqual(self.repository.list_lessons(101), [self.original])

    async def test_group_messages_are_ignored(self):
        await self.send('/move', group=True)
        await self.send('1', group=True)
        self.bot.session.make_request.assert_not_awaited()

    async def test_storage_error_preserves_dialogue_and_retry_works(self):
        await self.prepare()
        with patch.object(self.repository, 'move_lesson', side_effect=StorageError('PRIVATE')):
            await self.send('да')
        self.assertIn('Подтверждения изменения нет', self.answer())
        self.assertNotIn('PRIVATE', self.answer())
        self.assertEqual(self.repository.list_lessons(101), [self.original])
        self.assertEqual(await self.context.get_state(), MoveLesson.confirm.state)
        await self.send('да')
        self.assertIn('перенесено', self.answer())

    async def test_transport_failure_after_commit_does_not_repeat_move(self):
        await self.prepare()
        self.bot.session.make_request.side_effect = RuntimeError('synthetic transport failure')
        with self.assertRaises(RuntimeError):
            await self.send('да')
        self.assertIsNone(await self.context.get_state())
        self.assertEqual(self.repository.list_lessons(101)[0]['time'], '12:00')
        self.bot.session.make_request.side_effect = None
        await self.send('да')
        self.assertEqual(len(self.repository.list_lessons(101)), 1)

    async def test_fsm_clear_failure_retries_without_undoing_later_move(self):
        await self.prepare()
        message = Message(message_id=500, date=datetime(2030, 1, 10), chat=Chat(id=101, type='private'),
            from_user=User(id=101, is_bot=False, first_name='Synthetic'), text='да')
        with patch.object(self.context, 'clear', AsyncMock(side_effect=RuntimeError('synthetic FSM failure'))):
            with self.assertRaises(RuntimeError):
                await move_confirm_handler(message, self.context, self.service)
        current = self.repository.list_lessons(101)[0]
        self.repository.move_lesson(101, current, '2030-01-13', '15:00', 'later', clock=self.service.now)
        await self.send('да')
        self.assertEqual(self.repository.list_lessons(101)[0]['time'], '15:00')
        self.assertIn('Повторный ответ ничего не изменил', self.answer())

    async def test_calendar_overflow_is_reported_without_change(self):
        await self.prepare('31.12.9999', '23:30')
        self.assertEqual(await self.context.get_state(), MoveLesson.time.state)
        self.assertEqual(self.repository.list_lessons(101), [self.original])

    async def test_long_conflict_list_is_split_and_keeps_all_numbers(self):
        for index in range(25):
            self.add(time='12:00', key=f'busy-{index}', student='😀' * 200, date='2030-01-12')
        await self.prepare()
        data = await self.context.get_data()
        self.assertEqual(len(data['approved_conflicts']), 25)
        replies = [call.args[1].text for call in self.bot.session.make_request.call_args_list]
        self.assertTrue(all(len(text.encode('utf-16-le')) // 2 <= 4000 for text in replies))
        combined = '\n'.join(replies)
        for number in range(2, 27):
            self.assertIn(f'№ {number} ·', combined)

    async def test_old_lesson_can_be_moved_to_future_without_new_number(self):
        self.service.now = lambda: datetime(2030, 1, 20)
        await self.prepare('21.01', '14')
        await self.send('да')
        self.assertEqual(self.repository.list_lessons(101),
                         [dict(self.original, date='2030-01-21', time='14:00')])
