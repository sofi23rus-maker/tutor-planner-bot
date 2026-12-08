"""Pagination with real routing/FSM and an in-memory Telegram transport."""
import re
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, patch
from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import SendMessage, EditMessageText, AnswerCallbackQuery
from aiogram.types import Message, CallbackQuery, Chat, User, Update
from bot.application import create_dispatcher
from bot.bot_states import CancelLesson, MoveLesson, EditLesson, AddLesson
from bot.lesson_service import LessonService
from bot.sqlite_storage import LessonStorage, StorageError


class SchedulePageTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.repo = LessonStorage(Path(self.temp.name) / 'synthetic.sqlite3'); self.repo.initialize()
        self.service = LessonService(self.repo, clock=lambda: datetime(2030, 1, 10))
        self.dp = create_dispatcher(self.service)
        self.addAsyncCleanup(self.dp.storage.close); self.addAsyncCleanup(self.dp.fsm.events_isolation.close)
        self.bot = Bot('123456:FAKE_TOKEN_FOR_OFFLINE_TESTS'); self.addAsyncCleanup(self.bot.session.close)
        self.requests = []; self.messages = {}; self.sequence = 0; self.sent_id = 1000
        self.bot.session.make_request = AsyncMock(side_effect=self.transport)
        self.state = self.dp.fsm.get_context(bot=self.bot, chat_id=101, user_id=101)

    async def transport(self, bot, method, **kwargs):
        self.requests.append(method)
        if isinstance(method, (SendMessage, EditMessageText)):
            if isinstance(method, SendMessage):
                self.sent_id += 1; number = self.sent_id
            else: number = method.message_id
            message = Message(message_id=number, date=datetime(2030, 1, 10),
                chat=Chat(id=method.chat_id, type='private'), text=method.text,
                reply_markup=method.reply_markup)
            self.messages[number] = message
            return message
        return True

    def add(self, count=12, owner=101, long=False):
        for i in range(count):
            self.repo.add_lesson(owner, dict(student='😀'*200 if long else f'Student {i+1}',
                subject='😀'*200 if long else 'Math', date='2030-01-11',
                time=f'{i//2:02d}:{(i%2)*30:02d}', duration=30), str(i))

    async def send(self, text, group=False):
        self.sequence += 1
        message = Message(message_id=self.sequence, date=datetime(2030, 1, 10),
            chat=Chat(id=-100 if group else 101, type='group' if group else 'private'),
            from_user=User(id=101, first_name='Synthetic', is_bot=False), text=text)
        await self.dp.feed_update(self.bot, Update(update_id=self.sequence, message=message))

    async def view(self): return (await self.state.get_data()).get('schedule_view')

    async def click(self, page=1, data=None, message_id=None, owner=101, group=False, dp=None):
        view = await self.view()
        number = message_id if message_id is not None else view['message_id']
        message = self.messages[number]
        if group:
            message = message.model_copy(update={'chat': Chat(id=-100, type='group')})
        self.sequence += 1
        callback = CallbackQuery(id=str(self.sequence), from_user=User(id=owner, first_name='Synthetic', is_bot=False),
            chat_instance='offline', message=message,
            data=data if data is not None else f"page:{view['token']}:{page}")
        await (dp or self.dp).feed_update(self.bot, Update(update_id=self.sequence, callback_query=callback))

    def last_text(self):
        return next(request.text for request in reversed(self.requests) if isinstance(request, (SendMessage, EditMessageText)))

    def edits(self): return [r for r in self.requests if isinstance(r, EditMessageText)]

    def shown_ids(self): return [int(n) for n in re.findall(r'^№ (\d+) ·', self.last_text(), re.M)]

    async def test_next_and_previous_pages_edit_one_message(self):
        self.add(); await self.send('/all')
        view = await self.view()
        self.assertEqual(self.shown_ids(), [1,2,3,4,5])
        first = self.messages[view['message_id']]
        self.assertEqual([b.text for b in first.reply_markup.inline_keyboard[0]], ['Далее'])
        await self.click(1); self.assertEqual(self.shown_ids(), [6,7,8,9,10])
        self.assertIn('Страница 2 из 3', self.last_text())
        self.assertEqual([b.text for b in self.edits()[-1].reply_markup.inline_keyboard[0]], ['Назад','Далее'])
        await self.click(2); self.assertEqual(self.shown_ids(), [11,12])
        self.assertEqual([b.text for b in self.edits()[-1].reply_markup.inline_keyboard[0]], ['Назад'])
        await self.click(0); self.assertEqual(self.shown_ids(), [1,2,3,4,5])
        self.assertTrue(all(r.message_id == view['message_id'] for r in self.edits()))

    async def test_no_keyboard_for_empty_or_single_page(self):
        await self.send('/all')
        self.assertIn('пока нет', self.last_text()); self.assertIsNone(await self.view())
        self.add(5); await self.send('/all')
        self.assertIsNone(self.requests[-1].reply_markup)
        self.assertEqual(self.shown_ids(), [1,2,3,4,5])

    async def test_pages_never_load_or_show_other_owner(self):
        self.add(); self.add(6, owner=202)
        with patch.object(self.service, 'list_lessons', side_effect=AssertionError('Full list must not be loaded')):
            await self.send('/all'); await self.click(1)
        self.assertIn('Всего: 12', self.last_text())
        self.assertEqual(self.shown_ids(), [6,7,8,9,10])

    async def test_expired_token_wrong_message_and_foreign_user_are_rejected(self):
        self.add(); await self.send('/all')
        view = await self.view()
        await self.click(data='page:wrong:1')
        self.assertEqual(self.edits(), [])
        # A valid token copied to a different message is also invalid.
        self.messages[999] = self.messages[view['message_id']].model_copy(update={'message_id':999})
        await self.click(message_id=999)
        await self.click(owner=202)
        self.assertEqual(self.edits(), [])
        self.assertIsInstance(self.requests[-1], AnswerCallbackQuery)

    async def test_old_view_is_invalid_after_start_or_opening_another_view(self):
        self.add(); await self.send('/all')
        old = await self.view()
        await self.send('/all')
        await self.click(data=f"page:{old['token']}:1", message_id=old['message_id'])
        self.assertEqual(self.edits(), [])
        current = await self.view(); await self.send('/start')
        await self.click(data=f"page:{current['token']}:1", message_id=current['message_id'])
        self.assertEqual(self.edits(), [])

    async def test_buttons_after_restart_are_rejected(self):
        self.add(); await self.send('/all')
        other = create_dispatcher(self.service)
        self.addAsyncCleanup(other.storage.close); self.addAsyncCleanup(other.fsm.events_isolation.close)
        await self.click(dp=other)
        self.assertEqual(self.edits(), [])

    async def test_group_buttons_are_ignored(self):
        self.add(); await self.send('/all')
        self.requests.clear(); await self.click(group=True)
        self.assertEqual(self.requests, [])

    async def test_malformed_page_numbers_are_rejected_and_large_page_is_clamped(self):
        self.add(); await self.send('/all'); view = await self.view()
        for value in ('-1','abc','١','9'*10,'1:extra',''):
            await self.click(data=f"page:{view['token']}:{value}")
        self.assertEqual(self.edits(), [])
        await self.click(999999999); self.assertEqual(self.shown_ids(), [11,12])

    async def test_deleted_last_page_and_empty_schedule_are_refreshed(self):
        self.add(6); await self.send('/all'); await self.click(1)
        self.repo.cancel_lesson(101,6)
        await self.click(1)
        self.assertIn('Страница 1 из 1', self.last_text()); self.assertIsNone(self.edits()[-1].reply_markup)
        self.repo.delete_user_data(101)
        await self.click(0)
        self.assertIn('пока нет', self.last_text()); self.assertIsNone(self.edits()[-1].reply_markup)

    async def test_edit_and_new_lesson_are_reflected_on_next_click(self):
        self.add(6); await self.send('/all')
        old = self.repo.get_lesson(101,6)
        self.repo.edit_lesson(101,old,'student','Updated','edit')
        await self.click(1); self.assertIn('Updated', self.last_text())
        self.repo.add_lesson(101,dict(old, time='20:00', student='New lesson'),'new')
        await self.click(1)
        self.assertIn('Всего: 7', self.last_text()); self.assertIn('New lesson', self.last_text())

    async def test_duplicate_click_does_not_send_unchanged_edit(self):
        self.add(); await self.send('/all'); await self.click(1)
        count = len(self.edits()); await self.click(1)
        self.assertEqual(len(self.edits()), count)

    async def test_same_message_error_is_ignored_but_missing_message_invalidates_view(self):
        self.add(); await self.send('/all')
        real = self.transport
        async def unchanged(bot, method, **kwargs):
            if isinstance(method, EditMessageText): raise TelegramBadRequest(method=method,message='message is not modified')
            return await real(bot,method,**kwargs)
        self.bot.session.make_request.side_effect = unchanged
        await self.click(1)
        self.assertIsNotNone(await self.view())
        async def missing(bot, method, **kwargs):
            if isinstance(method, EditMessageText): raise TelegramBadRequest(method=method,message='message to edit not found')
            return await real(bot,method,**kwargs)
        self.bot.session.make_request.side_effect = missing
        await self.click(1)
        self.assertIsNone(await self.view()); self.assertIn('Откройте /all', self.last_text())

    async def test_storage_error_is_reported_without_private_details_and_can_retry(self):
        self.add(); await self.send('/all')
        with patch.object(self.repo,'lesson_page',side_effect=StorageError('PRIVATE')):
            await self.click(1)
        self.assertIn('Подтверждения изменения нет', self.last_text())
        self.assertNotIn('PRIVATE', self.last_text())
        await self.click(1); self.assertEqual(self.shown_ids(), [6,7,8,9,10])

    async def test_page_navigation_preserves_cancel_move_and_edit_number_states(self):
        self.add()
        for command, step in (('/cancel',CancelLesson.lesson_id),('/move',MoveLesson.lesson_id),('/edit',EditLesson.lesson_id)):
            await self.send(command); await self.send('/all'); await self.click(1)
            self.assertEqual(await self.state.get_state(),step.state)
            await self.send('6' if command == '/cancel' else '7')
            if command == '/cancel': self.assertIsNone(self.repo.get_lesson(101,6))
            else: self.assertNotEqual(await self.state.get_state(),step.state)

    async def test_old_buttons_do_not_interrupt_new_add_dialogue(self):
        self.add(); await self.send('/all'); view = await self.view()
        await self.send('/add')
        await self.click(data=f"page:{view['token']}:1",message_id=view['message_id'])
        self.assertEqual(await self.state.get_state(),AddLesson.student.state)
        self.assertEqual(len(self.repo.list_lessons(101)),12)

    async def test_long_emoji_fields_fit_one_page_and_remain_full_in_storage(self):
        self.add(5,long=True); await self.send('/all')
        self.assertLessEqual(len(self.last_text().encode('utf-16-le'))//2,4000)
        self.assertIn('…', self.last_text())
        self.assertEqual(self.repo.get_lesson(101,1)['student'],'😀'*200)
        self.assertEqual(self.shown_ids(),[1,2,3,4,5])
