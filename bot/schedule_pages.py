"""Bounded /all pages; old or foreign buttons cannot change an active dialogue."""
import secrets
from datetime import datetime
from aiogram import Router, F
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton


def short_text(value):
    value = ' '.join(value.split())
    return value if len(value) <= 100 else value[:99] + '…'


def page_text(page):
    if not page['lessons']:
        return 'Сохранённых занятий пока нет.'
    blocks = [f"Все сохранённые занятия:\nСтраница {page['page'] + 1} из {page['pages']} · Всего: {page['total']}"]
    for lesson in page['lessons']:
        date = datetime.fromisoformat(lesson['date']).strftime('%d.%m.%Y')
        blocks.append(f"№ {lesson['id']} · {date} · {lesson['time']}\n"
                      f"Ученик: {short_text(lesson['student'])}\n"
                      f"Предмет: {short_text(lesson['subject'])}\n"
                      f"Продолжительность: {lesson['duration']} мин.")
    return '\n\n'.join(blocks)


def page_keyboard(page, token):
    buttons = []
    if page['page'] > 0:
        buttons.append(InlineKeyboardButton(text='Назад', callback_data=f"page:{token}:{page['page'] - 1}"))
    if page['page'] + 1 < page['pages']:
        buttons.append(InlineKeyboardButton(text='Далее', callback_data=f"page:{token}:{page['page'] + 1}"))
    return InlineKeyboardMarkup(inline_keyboard=[buttons]) if buttons else None


async def show_all_page(message, state, service):
    page = await service.lesson_page(message.from_user.id)
    token = secrets.token_hex(8)
    # Invalidate the previous view even when the new result is empty.
    await state.update_data(schedule_view=None)
    sent = await message.answer(page_text(page), reply_markup=page_keyboard(page, token))
    if page['lessons']:
        message_id = getattr(sent, 'message_id', None)
        if type(message_id) is int:
            await state.update_data(schedule_view=dict(token=token, message_id=message_id))


async def page_callback(callback, state, service):
    parts = (callback.data or '').split(':')
    data = await state.get_data()
    view = data.get('schedule_view')
    message = callback.message
    if (len(parts) != 3 or not view or not parts[1].isascii()
            or not secrets.compare_digest(parts[1], view['token'])
            or message is None or not hasattr(message, 'edit_text')
            or message.message_id != view['message_id']
            or message.chat.id != callback.from_user.id):
        await callback.answer('Кнопка устарела. Откройте /all заново.')
        return
    try:
        if not parts[2].isascii() or not parts[2].isdigit() or len(parts[2]) > 9:
            raise ValueError()
        requested = int(parts[2])
    except ValueError:
        await callback.answer('Некорректная страница. Откройте /all заново.')
        return
    # Stop the Telegram spinner before a potentially slow storage operation.
    await callback.answer()
    page = await service.lesson_page(callback.from_user.id, requested)
    text = page_text(page)
    markup = page_keyboard(page, view['token'])
    current_markup = message.reply_markup.model_dump(exclude_none=True) if message.reply_markup else None
    new_markup = markup.model_dump(exclude_none=True) if markup else None
    if message.text == text and current_markup == new_markup:
        return
    try:
        await message.edit_text(text, reply_markup=markup)
    except TelegramBadRequest as exc:
        # A duplicate tap may already have applied this exact page on Telegram.
        error = exc.message.lower()
        if 'message is not modified' in error:
            return
        if 'message to edit not found' in error or "message can't be edited" in error:
            await state.update_data(schedule_view=None)
            await message.answer('Не удалось обновить старое сообщение. Откройте /all заново.')
            return
        raise


def create_pages_router():
    router = Router(name='schedule_pages')
    router.callback_query.register(page_callback, F.data.startswith('page:'))
    return router
