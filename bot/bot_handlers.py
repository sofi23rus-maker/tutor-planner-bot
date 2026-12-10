"""Telegram presentation and FSM transitions; repository access lives in the service."""
import uuid
from datetime import datetime, timedelta
from aiogram import Router, F
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import Message
from bot.duration import parse_duration
from bot.bot_states import AddLesson, ViewSchedule, CancelLesson, MoveLesson, EditLesson
from bot.lesson_service import LessonService
from bot.validators import parse_date, parse_time, StartInPast
from bot.message_utils import schedule_messages
from bot.schedule_pages import show_all_page


async def start_handler(message: Message, state: FSMContext):
    await state.clear()
    await message.answer(
        "Привет! Я бот для расписания индивидуальных занятий.\n"
        "Здесь можно добавлять, просматривать, редактировать, переносить и отменять занятия, "
        "а также находить свободное время."
    )


async def add_lesson_handler(message: Message, state: FSMContext):
    await state.clear()
    await state.update_data(operation_id=uuid.uuid4().hex)
    await state.set_state(AddLesson.student)
    await message.answer("Введите имя ученика")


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


async def subject_handler(message: Message, state: FSMContext):
    if not message.text:
        await message.answer("Введите предмет текстом")
        return
    subject = message.text.strip()
    if not subject:
        await message.answer("Предмет не должен быть пустым. Введите предмет:")
        return
    if len(subject) > 200:
        await message.answer("Введите предмет не длиннее 200 символов:")
        return
    await state.update_data(subject=subject)
    await state.set_state(AddLesson.date)
    await message.answer("Введите дату занятия")


async def date_handler(message: Message, state: FSMContext, service: LessonService):
    if not message.text:
        await message.answer("Введите дату текстом, например 30.12.2026:")
        return

    try:
        lesson_date = parse_date(message.text, service.now().year)
    except ValueError:
        await message.answer(
            "Некорректная дата. Введите существующую дату "
            "в формате ДД.ММ.ГГГГ, например 30.12.2026:"
        )
        return
    if lesson_date < service.now().date():
        await message.answer(
            "Нельзя добавить занятие на прошедшую дату. "
            "Введите сегодняшнюю или будущую дату в формате ДД.ММ.ГГГГ:"
        )
        return

    await state.update_data(date=lesson_date.isoformat())
    await state.set_state(AddLesson.time)
    await message.answer("Введите время начала занятия")


async def time_handler(message: Message, state: FSMContext, service: LessonService):
    if not message.text:
        await message.answer("Введите время текстом, например 15:30:")
        return

    try:
        lesson_time = parse_time(message.text)
    except ValueError:
        await message.answer(
            "Некорректное время. Введите время " "в формате ЧЧ:ММ, например 15:30:"
        )
        return

    data = await state.get_data()
    lesson_date = datetime.fromisoformat(data["date"]).date()
    lesson_start = datetime.combine(lesson_date, lesson_time)

    if lesson_start <= service.now():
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


async def finish_add_lesson(message: Message, state: FSMContext, service: LessonService):
    data = await state.get_data()
    # Повторный ответ не должен создавать ещё одну запись после завершения диалога.
    required_fields = {"student", "subject", "date", "time", "duration"}
    if not required_fields.issubset(data):
        return

    operation_id = data.get("operation_id")
    if not operation_id:
        operation_id = uuid.uuid4().hex
        await state.update_data(operation_id=operation_id)
    try:
        lesson_id = await service.add_lesson(message.from_user.id, data, operation_id)
    except StartInPast:
        await state.set_state(AddLesson.date)
        await message.answer(
            "Пока вы вводили данные, указанное время уже прошло. "
            "Занятие не сохранено. Введите новую дату занятия:"
        )
        return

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


async def duration_handler(message: Message, state: FSMContext, service: LessonService):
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

    try:
        datetime.fromisoformat(f"{data['date']}T{data['time']}") + timedelta(minutes=minutes)
    except OverflowError:
        await state.set_state(AddLesson.date)
        await message.answer(
            "Окончание занятия выходит за поддерживаемый диапазон дат. "
            "Занятие не сохранено. Введите другую дату занятия:"
        )
        return

    overlapping = await service.find_overlapping_lessons(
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

    await finish_add_lesson(message, state, service)


async def confirm_overlap_handler(message: Message, state: FSMContext, service: LessonService):
    if not message.text:
        await message.answer("Ответьте текстом: «Да» или «Нет».")
        return

    answer = message.text.strip().lower()

    if answer == "да":
        await finish_add_lesson(message, state, service)

    elif answer == "нет":
        await state.set_state(AddLesson.date)
        await message.answer(
            "Занятие не сохранено. Выберем другое время.\n"
            "Введите дату в формате ДД.ММ.ГГГГ:"
        )

    else:
        await message.answer("Не удалось распознать ответ. Напишите «Да» или «Нет».")


async def day_handler(message: Message, state: FSMContext):
    current_state = await state.get_state()
    return_to_cancel = current_state == CancelLesson.lesson_id.state
    return_to_move = current_state == MoveLesson.lesson_id.state
    return_to_edit = current_state == EditLesson.lesson_id.state

    await state.clear()
    await state.update_data(return_to_cancel=return_to_cancel, return_to_move=return_to_move,
                            return_to_edit=return_to_edit)
    await state.set_state(ViewSchedule.date)

    await message.answer(
        "На какую дату показать расписание? " "Введите дату в формате ДД.ММ.ГГГГ:"
    )


async def schedule_date_handler(message: Message, state: FSMContext, service: LessonService):
    if not message.text:
        await message.answer("Введите дату текстом, например 12.12.2026:")
        return

    try:
        selected_date = parse_date(message.text, service.now().year)
    except ValueError:
        await message.answer(
            "Некорректная дата. Введите существующую дату " "в формате ДД.ММ.ГГГГ:"
        )
        return

    day_lessons = await service.day_lessons(message.from_user.id, selected_date)

    display_date = selected_date.strftime("%d.%m.%Y")
    data = await state.get_data()
    return_to_cancel = data.get("return_to_cancel", False)
    return_to_move = data.get("return_to_move", False)
    return_to_edit = data.get("return_to_edit", False)

    await state.clear()
    if return_to_cancel:
        await state.set_state(CancelLesson.lesson_id)
    elif return_to_move:
        await state.set_state(MoveLesson.lesson_id)
    elif return_to_edit:
        await state.set_state(EditLesson.lesson_id)

    if not day_lessons:
        suggestion = (
            "\nВыберите другую дату через /day или найдите занятие через /week или /all."
            if return_to_cancel or return_to_move or return_to_edit else ""
        )
        await message.answer(f"На {display_date} занятий нет.{suggestion}")
    else:
        if return_to_cancel:
            await message.answer(
                "После просмотра расписания отправьте номер "
                "занятия, которое хотите отменить."
            )
        elif return_to_move:
            await message.answer('После просмотра расписания отправьте номер занятия, которое хотите перенести.')
        elif return_to_edit:
            await message.answer('После просмотра расписания отправьте номер занятия, которое хотите изменить.')
        blocks = [f"Расписание на {display_date}:"]
        for lesson in day_lessons:
            blocks.append(
                f"№ {lesson['id']} · {lesson['time']}\n"
                f"Ученик: {lesson['student']}\n"
                f"Предмет: {lesson['subject']}\n"
                f"Продолжительность: {lesson['duration']} мин."
            )
        for text in schedule_messages(blocks):
            await message.answer(text)


async def week_handler(message: Message, state: FSMContext, service: LessonService):
    current_state = await state.get_state()

    if current_state == CancelLesson.lesson_id.state:
        await message.answer(
            "После просмотра расписания отправьте номер "
            "занятия, которое хотите отменить."
        )
    elif current_state == MoveLesson.lesson_id.state:
        await message.answer('После просмотра расписания отправьте номер занятия, которое хотите перенести.')
    elif current_state == EditLesson.lesson_id.state:
        await message.answer('После просмотра расписания отправьте номер занятия, которое хотите изменить.')
    else:
        await state.clear()

    today = service.now().date()
    end_date = today + timedelta(days=7)

    week_lessons = await service.week_lessons(message.from_user.id, today)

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


async def cancel_handler(message: Message, state: FSMContext):
    await state.clear()
    await state.set_state(CancelLesson.lesson_id)
    await message.answer(
        "Введите номер занятия, которое хотите отменить. "
        "Номер можно посмотреть в расписании через /day, /week или /all."
    )


async def all_lessons_handler(message: Message, state: FSMContext, service: LessonService):
    current_state = await state.get_state()

    if current_state == CancelLesson.lesson_id.state:
        await message.answer(
            "После просмотра расписания отправьте номер "
            "занятия, которое хотите отменить."
        )
    elif current_state == MoveLesson.lesson_id.state:
        await message.answer('После просмотра расписания отправьте номер занятия, которое хотите перенести.')
    elif current_state == EditLesson.lesson_id.state:
        await message.answer('После просмотра расписания отправьте номер занятия, которое хотите изменить.')
    else:
        await state.clear()

    await show_all_page(message, state, service)


async def cancel_lesson_handler(message: Message, state: FSMContext, service: LessonService):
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

    cancelled = await service.cancel_lesson(message.from_user.id, lesson_id)
    if not cancelled:
        await message.answer(
            "Занятие с таким номером не найдено. "
            "Проверьте номер и введите его ещё раз:"
        )
        return

    await state.clear()
    await message.answer(f"Занятие № {lesson_id} отменено.")


def create_router():
    router = Router(name="lessons")
    router.message.register(start_handler, CommandStart())
    router.message.register(add_lesson_handler, Command("add"))
    for callback, state in (
        (student_handler, AddLesson.student), (subject_handler, AddLesson.subject),
        (date_handler, AddLesson.date), (time_handler, AddLesson.time),
        (duration_handler, AddLesson.duration), (confirm_overlap_handler, AddLesson.confirm_overlap),
    ):
        router.message.register(callback, state, ~F.text.startswith("/"))
    router.message.register(day_handler, Command("day"))
    router.message.register(schedule_date_handler, ViewSchedule.date, ~F.text.startswith("/"))
    router.message.register(week_handler, Command("week"))
    router.message.register(cancel_handler, Command("cancel"))
    router.message.register(all_lessons_handler, Command("all"))
    router.message.register(cancel_lesson_handler, CancelLesson.lesson_id, ~F.text.startswith("/"))
    return router
