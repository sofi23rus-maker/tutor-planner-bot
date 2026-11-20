import asyncio
import os

from aiogram import Bot, Dispatcher
from aiogram.filters import CommandStart
from aiogram.types import Message
from dotenv import load_dotenv

load_dotenv(dotenv_path=".env")

dp = Dispatcher()


@dp.message(CommandStart())
async def start_handler(message: Message):
    await message.answer(
        "Привет! Я бот для расписания индивидуальных занятий.\n"
        "Здесь можно будет добавлять, просматривать и отменять занятия."
    )


async def main():
    token = os.getenv("BOT_TOKEN")

    if not token:
        print("Токен не найден. Проверь файл .env.")
        return

    bot = Bot(token=token)

    print("Запускаем бота. Для остановки нажми Ctrl+C.")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
