import asyncio
import os
import uuid
from contextlib import suppress
from pathlib import Path
from datetime import datetime, timedelta

from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import SimpleEventIsolation
from aiogram.types import BotCommand, MenuButtonCommands, Message
from dotenv import load_dotenv
from duration import parse_duration
from codex_files.sqlite_storage import LessonStorage, StorageError
from codex_files.storage_middleware import StorageErrorsMiddleware

load_dotenv(dotenv_path=".env")

dp = Dispatcher(events_isolation=SimpleEventIsolation())
# Расписание доступно только в личной переписке с ботом.
dp.message.filter(F.chat.type == "private")
dp.message.outer_middleware(StorageErrorsMiddleware())

DATABASE = Path(__file__).resolve().parent / "codex_files" / "data" / "lessons.sqlite3"
storage = LessonStorage(DATABASE)


async def load_user_lessons(user_id):
    return await asyncio.to_thread(storage.list_lessons, user_id)


async def find_overlapping_lessons(user_id, data):
    new_start = datetime.fromisoformat(f"{data['date']}T{data['time']}")
    new_end = new_start + timedelta(minutes=data["duration"])

    lessons = await load_user_lessons(user_id)
    overlapping = []

    for lesson in lessons:
        lesson_start = datetime.fromisoformat(f"{lesson['date']}T{lesson['time']}")
        lesson_end = lesson_start + timedelta(minutes=lesson["duration"])

        if new_start < lesson_end and lesson_start < new_end:
            overlapping.append(lesson)

    return overlapping


class AddLesson(StatesGroup):
    student = State()
    subject = State()
    date = State()
    time = State()
    duration = State()
    confirm_overlap = State()


class ViewSchedule(StatesGroup):
    date = State()


class CancelLesson(StatesGroup):
    lesson_id = State()


@dp.message(CommandStart())
async def start_handler(message: Message):
    await message.answer(
        "Привет! Я бот для расписания индивидуальных занятий.\n"
        "Здесь можно будет добавлять, просматривать и отменять занятия."
    )


@dp.message(Command("add"))
async def add_lesson_handler(message: Message, state: FSMContext):
    await state.clear()
    await state.update_data(operation_id=uuid.uuid4().hex)
    await state.set_state(AddLesson.student)
    await message.answer("Введите имя ученика")


@dp.message(AddLesson.student, ~F.text.startswith("/"))
async def student_handler(message: Message, state: FSMContext):
    if not message.text:
        await message.answer("Введите имя ученика текстом:")
        return

    student = message.text.strip()

    if not student:
        await message.answer("Имя не должно быть пустым. Введите имя ученика:")
        return

    if len(student) > 200:
        await message.answer("Введите имя не длиннее 200 символов:")
        return

    await state.update_data(student=student)
    await state.set_state(AddLesson.subject)
    await message.answer("Введите предмет:")


@dp.message(AddLesson.subject, ~F.text.startswith("/"))
async def subject_handler(message: Message, state: FSMContext):
    if not message.text:
        await message.answer("Введите предмет текстом")
        return
    subject = message.text.strip()
    if not subject:
        await message.answer("Предмет не должет быть пустым. Введите предмет:")
        return
    if len(subject) > 200:
        await message.answer("Введите предмет не длиннее 200 символов:")
        return
    await state.update_data(subject=subject)
    await state.set_state(AddLesson.date)
    await message.answer("Введите дату занятия")


@dp.message(AddLesson.date, ~F.text.startswith("/"))
async def date_handler(message: Message, state: FSMContext):
    if not message.text:
        await message.answer("Введите дату текстом, например 30.12.2026:")
        return

    date_text = message.text.strip()
    if date_text.count(".") == 1:
        date_text = f"{date_text}.{datetime.now().year}"

    try:
        lesson_date = datetime.strptime(date_text, "%d.%m.%Y").date()
    except ValueError:
        await message.answer(
            "Некорректная дата. Введите существующую дату "
            "в формате ДД.ММ.ГГГГ, например 30.12.2026:"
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
    await message.answer("Введите время начала занятия")


@dp.message(AddLesson.time, ~F.text.startswith("/"))
async def time_handler(message: Message, state: FSMContext):
    if not message.text:
        await message.answer("Введите время текстом, например 15:30:")
        return

    time_text = message.text.strip().replace(".", ":")
    if time_text.isdigit():
        time_text += ":00"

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


async def finish_add_lesson(message: Message, state: FSMContext):
    data = await state.get_data()
    # Повторный ответ не должен создавать ещё одну запись после завершения диалога.
    required_fields = {"student", "subject", "date", "time", "duration"}
    if not required_fields.issubset(data):
        return

    lesson_start = datetime.fromisoformat(f"{data['date']}T{data['time']}")
    if lesson_start <= datetime.now():
        await state.set_state(AddLesson.date)
        await message.answer(
            "Пока вы вводили данные, указанное время уже прошло. "
            "Занятие не сохранено. Введите новую дату занятия:"
        )
        return

    operation_id = data.get("operation_id")
    if not operation_id:
        operation_id = uuid.uuid4().hex
        await state.update_data(operation_id=operation_id)
    lesson_id = await asyncio.to_thread(
        storage.add_lesson, message.from_user.id, data, operation_id
    )
    # Запись уже сохранена: сбой отправки ответа не должен повторять добавление.
    await state.clear()

    lesson_date = datetime.fromisoformat(data["date"]).strftime("%d.%m.%Y")

    await message.answer(
        f"Занятие № {lesson_id} сохранено:\n"
        f"Ученик: {data['student']}\n"
        f"Предмет: {data['subject']}\n"
        f"Дата: {lesson_date}\n"
        f"Время: {data['time']}\n"
        f"Продолжительность: {data['duration']} мин."
    )


@dp.message(AddLesson.duration, ~F.text.startswith("/"))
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

    overlapping = await find_overlapping_lessons(
        message.from_user.id,
        data,
    )

    if overlapping:
        await state.set_state(AddLesson.confirm_overlap)

        await message.answer("Новое занятие пересекается с уже сохранёнными:")

        for lesson in overlapping:
            display_date = datetime.fromisoformat(lesson["date"]).strftime("%d.%m.%Y")

            await message.answer(
                f"№ {lesson['id']} · {display_date} · {lesson['time']}\n"
                f"Ученик: {lesson['student']}\n"
                f"Предмет: {lesson['subject']}\n"
                f"Продолжительность: {lesson['duration']} мин."
            )

        await message.answer(
            "Всё равно добавить новое занятие? " "Ответьте «Да» или «Нет»."
        )
        return

    await finish_add_lesson(message, state)


@dp.message(AddLesson.confirm_overlap, ~F.text.startswith("/"))
async def confirm_overlap_handler(message: Message, state: FSMContext):
    if not message.text:
        await message.answer("Ответьте текстом: «Да» или «Нет».")
        return

    answer = message.text.strip().lower()

    if answer == "да":
        await finish_add_lesson(message, state)

    elif answer == "нет":
        await state.set_state(AddLesson.date)
        await message.answer(
            "Занятие не сохранено. Выберем другое время.\n"
            "Введите дату в формате ДД.ММ.ГГГГ:"
        )

    else:
        await message.answer("Не удалось распознать ответ. Напишите «Да» или «Нет».")


@dp.message(Command("day"))
async def day_handler(message: Message, state: FSMContext):
    current_state = await state.get_state()
    return_to_cancel = current_state == CancelLesson.lesson_id.state

    await state.clear()
    await state.update_data(return_to_cancel=return_to_cancel)
    await state.set_state(ViewSchedule.date)

    await message.answer(
        "На какую дату показать расписание? " "Введите дату в формате ДД.ММ.ГГГГ:"
    )


@dp.message(ViewSchedule.date, ~F.text.startswith("/"))
async def schedule_date_handler(message: Message, state: FSMContext):
    if not message.text:
        await message.answer("Введите дату текстом, например 12.12.2026:")
        return

    date_text = message.text.strip()
    if date_text.count(".") == 1:
        date_text = f"{date_text}.{datetime.now().year}"
    try:
        selected_date = datetime.strptime(date_text, "%d.%m.%Y").date()
    except ValueError:
        await message.answer(
            "Некорректная дата. Введите существующую дату " "в формате ДД.ММ.ГГГГ:"
        )
        return

    lessons = await load_user_lessons(message.from_user.id)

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

    data = await state.get_data()
    return_to_cancel = data.get("return_to_cancel", False)

    await state.clear()

    if return_to_cancel:
        await state.set_state(CancelLesson.lesson_id)
        await message.answer("Введите номер занятия, которое хотите отменить:")


@dp.message(Command("week"))
async def week_handler(message: Message, state: FSMContext):
    current_state = await state.get_state()

    if current_state == CancelLesson.lesson_id.state:
        await message.answer(
            "После просмотра расписания отправьте номер "
            "занятия, которое хотите отменить."
        )
    else:
        await state.clear()

    today = datetime.now().date()
    end_date = today + timedelta(days=7)

    lessons = await load_user_lessons(message.from_user.id)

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


@dp.message(Command("cancel"))
async def cancel_handler(message: Message, state: FSMContext):
    await state.clear()
    await state.set_state(CancelLesson.lesson_id)
    await message.answer(
        "Введите номер занятия, которое хотите отменить. "
        "Номер можно посмотреть в расписании через /day, /week или /all."
    )


@dp.message(Command("all"))
async def all_lessons_handler(message: Message, state: FSMContext):
    current_state = await state.get_state()

    if current_state == CancelLesson.lesson_id.state:
        await message.answer(
            "После просмотра расписания отправьте номер "
            "занятия, которое хотите отменить."
        )
    else:
        await state.clear()

    lessons = await load_user_lessons(message.from_user.id)
    lessons.sort(key=lambda lesson: (lesson["date"], lesson["time"]))

    if not lessons:
        await message.answer("Сохранённых занятий пока нет.")
        return

    await message.answer("Все сохранённые занятия:")

    for lesson in lessons:
        display_date = datetime.fromisoformat(lesson["date"]).strftime("%d.%m.%Y")

        await message.answer(
            f"№ {lesson['id']} · {display_date} · {lesson['time']}\n"
            f"Ученик: {lesson['student']}\n"
            f"Предмет: {lesson['subject']}\n"
            f"Продолжительность: {lesson['duration']} мин."
        )


@dp.message(CancelLesson.lesson_id, ~F.text.startswith("/"))
async def cancel_lesson_handler(message: Message, state: FSMContext):
    if not message.text:
        await message.answer("Введите номер занятия текстом:")
        return

    try:
        lesson_id = int(message.text.strip())
    except ValueError:
        await message.answer(
            "Номер должен быть целым положительным числом, например 3:"
        )
        return

    if lesson_id <= 0:
        await message.answer("Введите номер больше нуля:")
        return

    cancelled = await asyncio.to_thread(
        storage.cancel_lesson, message.from_user.id, lesson_id
    )
    if not cancelled:
        await message.answer(
            "Занятие с таким номером не найдено. "
            "Проверьте номер и введите его ещё раз:"
        )
        return

    await state.clear()
    await message.answer(f"Занятие № {lesson_id} отменено.")


async def automatic_backups():
    while True:
        await asyncio.sleep(24 * 60 * 60)
        try:
            await asyncio.to_thread(storage.backup, DATABASE.parent / "backups")
        except StorageError:
            print("Не удалось создать резервную копию. Проверьте доступ к диску.")


async def main():
    if not DATABASE.exists():
        print("Сначала выполните перенос: .\\.venv\\Scripts\\python.exe codex_files\\migrate_to_sqlite.py")
        return
    try:
        await asyncio.to_thread(storage.initialize)
        await asyncio.to_thread(storage.backup, DATABASE.parent / "backups")
    except StorageError:
        print("База или резервная копия недоступна. Бот не запущен; данные не сбрасывались.")
        return
    token = os.getenv("BOT_TOKEN")

    if not token:
        print("Токен не найден. Проверь файл .env.")
        return

    bot = Bot(token=token)
    await bot.set_my_commands(
        [
            BotCommand(command="start", description="Описание бота и помощь"),
            BotCommand(command="add", description="Добавить занятие"),
            BotCommand(command="day", description="Расписание на выбранный день"),
            BotCommand(command="week", description="Расписание на семь дней"),
            BotCommand(command="all", description="Все сохранённые занятия"),
            BotCommand(command="cancel", description="Отменить занятие"),
        ]
    )

    await bot.set_chat_menu_button(menu_button=MenuButtonCommands())

    print("Запускаем бота. Для остановки нажми Ctrl+C.")
    backup_task = asyncio.create_task(automatic_backups())
    try:
        await dp.start_polling(bot)
    finally:
        backup_task.cancel()
        with suppress(asyncio.CancelledError):
            await backup_task


if __name__ == "__main__":
    asyncio.run(main())
