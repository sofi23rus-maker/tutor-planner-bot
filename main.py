import json
import asyncio
import os
from datetime import datetime, timedelta

from aiogram import Bot, Dispatcher
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import Message
from dotenv import load_dotenv
from duration import parse_duration

load_dotenv(dotenv_path=".env")

dp = Dispatcher()

LESSONS_FILE = os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    "lessons.json",
)


def load_lessons():
    try:
        with open(LESSONS_FILE, "r", encoding="utf-8") as file:
            lessons = json.load(file)
    except FileNotFoundError:
        return []

    return lessons


def save_lessons(lessons):
    with open(LESSONS_FILE, "w", encoding="utf-8") as file:
        json.dump(
            lessons,
            file,
            ensure_ascii=False,
            indent=4,
        )


class AddLesson(StatesGroup):
    student = State()
    subject = State()
    date = State()
    time = State()
    duration = State()


class ViewSchedule(StatesGroup):
    date = State()


@dp.message(CommandStart())
async def start_handler(message: Message):
    await message.answer(
        "Привет! Я бот для расписания индивидуальных занятий.\n"
        "Здесь можно будет добавлять, просматривать и отменять занятия."
    )


@dp.message(Command("add"))
async def add_lesson_handler(message: Message, state: FSMContext):
    await state.clear()
    await state.set_state(AddLesson.student)
    await message.answer("Введите имя ученика")


@dp.message(AddLesson.student)
async def student_handler(message: Message, state: FSMContext):
    if not message.text:
        await message.answer("Введите имя ученика текстом:")
        return

    student = message.text.strip()

    if not student:
        await message.answer("Имя не должно быть пустым. Введите имя ученика:")
        return

    await state.update_data(student=student)
    await state.set_state(AddLesson.subject)
    await message.answer("Введите предмет:")


@dp.message(AddLesson.subject)
async def subject_handler(message: Message, state: FSMContext):
    if not message.text:
        await message.answer("Введите предмет текстом")
        return
    subject = message.text.strip()
    if not subject:
        await message.answer("Предмет не должет быть пустым. Введите предмет:")
        return
    await state.update_data(subject=subject)
    await state.set_state(AddLesson.date)
    await message.answer(
        "Введите дату занятия в формате ДД.ММ.ГГГГ, например 21.11.2026"
    )


@dp.message(AddLesson.date)
async def date_handler(message: Message, state: FSMContext):
    if not message.text:
        await message.answer("Введите дату текстом, например 21.11.2026:")
        return

    date_text = message.text.strip()

    try:
        lesson_date = datetime.strptime(date_text, "%d.%m.%Y").date()
    except ValueError:
        await message.answer(
            "Некорректная дата. Введите существующую дату "
            "в формате ДД.ММ.ГГГГ, например 21.11.2026:"
        )
        return
    if lesson_date < datetime.now().date():
        await message.answer(
            "Нельзя добавить занятие на прошедшую дату. "
            "Введите сегодняшнюю или будущую дату в формате ДД.ММ.ГГГГ:"
        )
        return

    await state.update_data(date=lesson_date.isoformat())
    await state.set_state(AddLesson.time)
    await message.answer(
        "Введите время начала занятия в формате ЧЧ:ММ, например 15:30:"
    )


@dp.message(AddLesson.time)
async def time_handler(message: Message, state: FSMContext):
    if not message.text:
        await message.answer("Введите время текстом, например 15:30:")
        return

    time_text = message.text.strip()

    try:
        lesson_time = datetime.strptime(time_text, "%H:%M").time()
    except ValueError:
        await message.answer(
            "Некорректное время. Введите время " "в формате ЧЧ:ММ, например 15:30:"
        )
        return

    data = await state.get_data()
    lesson_date = datetime.fromisoformat(data["date"]).date()
    lesson_start = datetime.combine(lesson_date, lesson_time)

    if lesson_start <= datetime.now():
        await state.set_state(AddLesson.date)
        await message.answer(
            "Указанное начало занятия уже прошло. "
            "Введите дату заново в формате ДД.ММ.ГГГГ, "
            "затем укажите будущее время:"
        )
        return

    await state.update_data(time=lesson_time.strftime("%H:%M"))
    await state.set_state(AddLesson.duration)
    await message.answer(
        "Введите продолжительность занятия, " "например 60 минут или 1,5 часа:"
    )


@dp.message(AddLesson.duration)
async def duration_handler(message: Message, state: FSMContext):
    if not message.text:
        await message.answer(
            "Введите продолжительность текстом, " "например 60 минут или 1,5 часа:"
        )
        return

    minutes = parse_duration(message.text)

    if minutes is None:
        await message.answer(
            "Не удалось распознать продолжительность. "
            "Введите положительную продолжительность "
            "не больше 24 часов, например 60 минут или 1,5 часа:"
        )
        return

    await state.update_data(duration=minutes)
    data = await state.get_data()
    lessons = load_lessons()

    lesson_id = (
        max(
            (lesson["id"] for lesson in lessons),
            default=0,
        )
        + 1
    )

    lesson = {
        "id": lesson_id,
        "student": data["student"],
        "subject": data["subject"],
        "date": data["date"],
        "time": data["time"],
        "duration": data["duration"],
    }

    lessons.append(lesson)
    save_lessons(lessons)

    lesson_date = datetime.fromisoformat(data["date"]).strftime("%d.%m.%Y")

    await message.answer(
        f"Занятие № {lesson_id} сохранено:\n"
        f"Ученик: {data['student']}\n"
        f"Предмет: {data['subject']}\n"
        f"Дата: {lesson_date}\n"
        f"Время: {data['time']}\n"
        f"Продолжительность: {data['duration']} мин.\n\n"
    )

    await state.clear()


@dp.message(Command("day"))
async def day_handler(message: Message, state: FSMContext):
    await state.clear()
    await state.set_state(ViewSchedule.date)
    await message.answer(
        "На какую дату показать расписание? " "Введите дату в формате ДД.ММ.ГГГГ:"
    )


@dp.message(ViewSchedule.date)
async def schedule_date_handler(message: Message, state: FSMContext):
    if not message.text:
        await message.answer("Введите дату текстом, например 12.12.2026:")
        return

    date_text = message.text.strip()

    try:
        selected_date = datetime.strptime(date_text, "%d.%m.%Y").date()
    except ValueError:
        await message.answer(
            "Некорректная дата. Введите существующую дату " "в формате ДД.ММ.ГГГГ:"
        )
        return

    lessons = load_lessons()

    day_lessons = [
        lesson for lesson in lessons if lesson["date"] == selected_date.isoformat()
    ]

    day_lessons.sort(key=lambda lesson: lesson["time"])

    display_date = selected_date.strftime("%d.%m.%Y")

    if not day_lessons:
        await message.answer(f"На {display_date} занятий нет.")
    else:
        await message.answer(f"Расписание на {display_date}:")

        for lesson in day_lessons:
            await message.answer(
                f"№ {lesson['id']} · {lesson['time']}\n"
                f"Ученик: {lesson['student']}\n"
                f"Предмет: {lesson['subject']}\n"
                f"Продолжительность: {lesson['duration']} мин."
            )

    await state.clear()


@dp.message(Command("week"))
async def week_handler(message: Message, state: FSMContext):
    await state.clear()

    today = datetime.now().date()
    end_date = today + timedelta(days=7)

    lessons = load_lessons()

    week_lessons = [
        lesson
        for lesson in lessons
        if today.isoformat() <= lesson["date"] < end_date.isoformat()
    ]

    week_lessons.sort(key=lambda lesson: (lesson["date"], lesson["time"]))

    last_day = end_date - timedelta(days=1)

    if not week_lessons:
        await message.answer("На ближайшие семь дней занятий нет.")
        return

    await message.answer(
        f"Расписание с {today.strftime('%d.%m.%Y')} "
        f"по {last_day.strftime('%d.%m.%Y')}:"
    )

    for lesson in week_lessons:
        display_date = datetime.fromisoformat(lesson["date"]).strftime("%d.%m.%Y")

        await message.answer(
            f"№ {lesson['id']} · {display_date} · {lesson['time']}\n"
            f"Ученик: {lesson['student']}\n"
            f"Предмет: {lesson['subject']}\n"
            f"Продолжительность: {lesson['duration']} мин."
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
