"""Composition and lifecycle. Importing this module does not read configuration."""
import asyncio
import time
from contextlib import suppress
from aiogram import Bot, Dispatcher, F
from aiogram.fsm.storage.memory import SimpleEventIsolation
from aiogram.types import BotCommand, MenuButtonCommands
from bot import config
from bot.bot_handlers import create_router
from bot.lesson_service import LessonService
from bot.sqlite_storage import LessonStorage, StorageError
from bot.storage_middleware import StorageErrorsMiddleware
from bot.settings_handlers import create_settings_router
from bot.free_time_handlers import create_free_time_router
from bot.move_handlers import create_move_router
from bot.edit_handlers import create_edit_router
from bot.schedule_pages import create_pages_router
from bot.backup_policy import maintain_backups, cleanup_backups
from bot.privacy_storage import DeletionLedger, PrivacyRepository


def create_dispatcher(service):
    dp = Dispatcher(events_isolation=SimpleEventIsolation())
    dp['service'] = service
    dp.message.filter(F.chat.type == 'private')
    dp.message.outer_middleware(StorageErrorsMiddleware())
    dp.callback_query.filter(F.message.chat.type == 'private')
    dp.callback_query.outer_middleware(StorageErrorsMiddleware())
    dp.include_router(create_settings_router())
    dp.include_router(create_free_time_router())
    dp.include_router(create_move_router())
    dp.include_router(create_edit_router())
    dp.include_router(create_pages_router())
    dp.include_router(create_router())
    return dp


async def automatic_backups(repository, directory, clock=None):
    clock = clock or time.monotonic
    next_snapshot = clock() + 24 * 60 * 60
    while True:
        await asyncio.sleep(60 * 60)
        try:
            if clock() >= next_snapshot:
                await asyncio.to_thread(maintain_backups, repository, directory)
                next_snapshot = clock() + 24 * 60 * 60
            else:
                await asyncio.to_thread(cleanup_backups, directory)
        except StorageError:
            print('Не удалось создать или очистить резервные копии. Проверьте доступ к диску.')


async def run():
    if not config.DATABASE.exists():
        print('Сначала выполните перенос: .\\.venv\\Scripts\\python.exe bot\\migrate_to_sqlite.py')
        return
    repository = PrivacyRepository(LessonStorage(config.DATABASE), DeletionLedger(config.DELETION_LOG))
    try:
        await asyncio.to_thread(repository.initialize)
        await asyncio.to_thread(maintain_backups, repository, config.BACKUPS)
    except StorageError:
        print('База, журнал удалений или резервные копии недоступны. Бот не запущен; данные не сбрасывались.')
        return
    token = config.load_token()
    if not token:
        print('Токен не найден. Проверь файл .env.')
        return
    dp = create_dispatcher(LessonService(repository))
    async with Bot(token=token) as bot:
        await bot.set_my_commands([
            BotCommand(command='start', description='Описание бота и помощь'),
            BotCommand(command='add', description='Добавить занятие'),
            BotCommand(command='day', description='Расписание на выбранный день'),
            BotCommand(command='week', description='Расписание на семь дней'),
            BotCommand(command='all', description='Все сохранённые занятия'),
            BotCommand(command='cancel', description='Отменить занятие'),
            BotCommand(command='free', description='Найти свободное время'),
            BotCommand(command='move', description='Перенести занятие'),
            BotCommand(command='edit', description='Изменить занятие'),
            BotCommand(command='settings', description='Настройки'),
        ])
        await bot.set_chat_menu_button(menu_button=MenuButtonCommands())
        print('Запускаем бота. Для остановки нажми Ctrl+C.')
        backup_task = asyncio.create_task(automatic_backups(repository, config.BACKUPS))
        try:
            await dp.start_polling(bot)
        finally:
            backup_task.cancel()
            with suppress(asyncio.CancelledError):
                await backup_task
