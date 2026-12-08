"""Settings and owner-scoped deletion with an explicit, single-use confirmation."""
import secrets
from aiogram import Router, F
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import Message, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup
from bot.bot_states import Settings
from bot.lesson_service import LessonService


DATA_INFO = (
    'О хранении данных\n\n'
    'Бот сохраняет ваш Telegram ID и сведения о занятиях: имя ученика, '
    'предмет, дату, время и продолжительность. Через бота другие пользователи '
    'вашего расписания не видят.\n\n'
    'Расписание хранится, пока вы его не удалите. База и резервные копии '
    'находятся на компьютере администратора, который имеет к ним доступ.\n\n'
    'Кнопка «Удалить мои данные» удаляет ваши записи из рабочей базы. '
    'Срок хранения резервных копий — 30 дней от создания. '
    'Очистка проверяется при запуске и затем каждый час. '
    'При выключенном боте или ошибке доступа к файлам удаление может задержаться '
    'до следующей успешной очистки.\n\n'
    'Сохраняется техническая отметка об удалении без сведений о занятиях. '
    'Она нужна, чтобы удалённые данные не возвращались при восстановлении копии.'
)
DELETE_WARNING = (
    'Удалить мои данные?\n\n'
    'Будут удалены все ваши занятия и данные профиля из рабочей базы. '
    'Через бота восстановить их нельзя. Данные других пользователей не изменятся.\n\n'
    'Срок хранения копий — 30 дней; они удаляются при очередной очистке. '
    'Если бот выключен или файлы недоступны, очистка задержится. '
    'Сохранится техническая отметка, чтобы учесть удаление при восстановлении.\n\n'
    'Подтвердите удаление:'
)


def keyboard(token, buttons):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=label, callback_data=f'settings:{token}:{action}')]
        for label, action in buttons
    ])


async def show_menu(message, state, edit=False):
    token = secrets.token_hex(8)
    await state.clear()
    await state.update_data(settings_token=token)
    await state.set_state(Settings.menu)
    send = message.edit_text if edit else message.answer
    await send('Настройки\nВыберите действие:', reply_markup=keyboard(token, [
        ('О хранении данных', 'info'), ('Удалить мои данные', 'delete')]))


async def settings_handler(message: Message, state: FSMContext):
    await show_menu(message, state)


async def settings_callback(callback: CallbackQuery, state: FSMContext, service: LessonService):
    parts = (callback.data or '').split(':', 2)
    current = await state.get_state()
    data = await state.get_data()
    expected = data.get('settings_token')
    if (len(parts) != 3 or parts[0] != 'settings' or not expected or not parts[1].isascii()
            or not secrets.compare_digest(parts[1], expected)
            or current not in (Settings.menu.state, Settings.confirm_delete.state)
            or callback.message is None or not hasattr(callback.message, 'edit_text')):
        await callback.answer('Кнопка устарела. Откройте /settings заново.')
        return
    action = parts[2]
    if current == Settings.menu.state and action in ('info', 'menu'):
        await callback.answer()
        if action == 'menu':
            await show_menu(callback.message, state, edit=True)
        else:
            await callback.message.edit_text(DATA_INFO, reply_markup=keyboard(expected, [('Назад', 'menu')]))
        return
    if current == Settings.menu.state and action == 'delete':
        token = secrets.token_hex(8)
        await state.update_data(settings_token=token)
        await state.set_state(Settings.confirm_delete)
        await callback.answer()
        await callback.message.edit_text(DELETE_WARNING, reply_markup=keyboard(token, [
            ('Да, удалить мои данные', 'confirm'), ('Нет, оставить', 'keep')]))
        return
    if current == Settings.confirm_delete.state and action == 'keep':
        await callback.answer()
        await show_menu(callback.message, state, edit=True)
        return
    if current == Settings.confirm_delete.state and action == 'confirm':
        await callback.answer()
        await service.delete_user_data(callback.from_user.id)
        await state.clear()
        await callback.message.edit_text(
            'Ваши данные из рабочей базы удалены. Срок хранения копий — 30 дней; '
            'очистка выполняется при запуске и каждый час работы бота. '
            'При выключенном боте или ошибке доступа к файлам она может задержаться. '
            'Удаление будет учтено при восстановлении копии.\n\n'
            'Вы можете начать новое расписание через /add.',
            reply_markup=None,
        )
        return
    await callback.answer('Действие недоступно. Откройте /settings заново.')


def create_settings_router():
    router = Router(name='settings')
    router.message.register(settings_handler, Command('settings'))
    router.callback_query.register(settings_callback, F.data.startswith('settings:'))
    return router
