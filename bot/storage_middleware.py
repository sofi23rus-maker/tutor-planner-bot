"""Storage failures are reported without exposing database contents."""
import logging
from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery
from bot.sqlite_storage import StorageError


class StorageErrorsMiddleware(BaseMiddleware):
    async def __call__(self, handler, event, data):
        try:
            return await handler(event, data)
        except StorageError:
            logging.error('Storage operation failed; no success confirmation sent')
            text = (
                'Не удалось обратиться к хранилищу. '
                'Подтверждения изменения нет. Повторите попытку позже '
                'или проверьте расписание через /all.'
            )
            if isinstance(event, CallbackQuery):
                if event.message is not None:
                    await event.message.answer(text)
                await event.answer()
            else:
                await event.answer(text)
