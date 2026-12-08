"""Read-only search for free lesson intervals in a personal schedule."""
from datetime import date, datetime, timedelta
from aiogram import Router, F
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import Message
from bot.bot_states import FindFreeTime
from bot.duration import parse_duration
from bot.lesson_service import LessonService
from bot.message_utils import schedule_messages
from bot.validators import parse_date, parse_time, StartInPast


def minute_of_day(text, allow_midnight=False):
    if allow_midnight and text.strip() in ('24', '24:00', '24.00'):
        return 1440
    value = parse_time(text)
    return value.hour * 60 + value.minute


def busy_lesson_text(lesson, selected_date):
    start = datetime.fromisoformat(f"{lesson['date']}T{lesson['time']}")
    end = start + timedelta(minutes=lesson['duration'])

    def endpoint(value):
        if value.date() == selected_date:
            return value.strftime('%H:%M')
        return value.strftime('%d.%m.%Y %H:%M')

    end_text = '24:00' if (end.date() - selected_date).days == 1 and end.time() == datetime.min.time() else endpoint(end)
    student = ' '.join(lesson['student'].split())
    return f'{endpoint(start)}–{end_text} · {student}'


async def free_handler(message: Message, state: FSMContext):
    await state.clear()
    await state.set_state(FindFreeTime.date)
    await message.answer('На какую дату найти свободное время? Введите дату в формате ДД.ММ.ГГГГ:')


async def free_date_handler(message: Message, state: FSMContext, service: LessonService):
    try:
        if not message.text:
            raise ValueError()
        selected = parse_date(message.text, service.now().year)
        if selected < service.now().date():
            raise ValueError()
    except ValueError:
        await message.answer('Введите сегодняшнюю или будущую дату в формате ДД.ММ.ГГГГ:')
        return
    await state.update_data(date=selected.isoformat())
    await state.set_state(FindFreeTime.duration)
    await message.answer('Сколько времени нужно для занятия? Например, 60 минут или 1,5 часа:')


async def free_duration_handler(message: Message, state: FSMContext):
    minutes = parse_duration(message.text) if message.text else None
    if minutes is None:
        await message.answer('Введите продолжительность от 1 минуты до 24 часов, например 60 минут:')
        return
    await state.update_data(duration=minutes)
    await state.set_state(FindFreeTime.start)
    await message.answer('С какого времени искать? Например, 09:00:')


async def free_start_handler(message: Message, state: FSMContext):
    try:
        if not message.text:
            raise ValueError()
        minutes = minute_of_day(message.text)
    except ValueError:
        await message.answer('Введите время начала поиска в формате ЧЧ:ММ, например 09:00:')
        return
    await state.update_data(start_minute=minutes)
    await state.set_state(FindFreeTime.end)
    await message.answer('До какого времени должно закончиться занятие? Например, 18:00. Конец суток — 24:00:')


async def free_end_handler(message: Message, state: FSMContext, service: LessonService):
    data = await state.get_data()
    try:
        if not message.text:
            raise ValueError()
        end_minute = minute_of_day(message.text, allow_midnight=True)
        if end_minute <= data['start_minute']:
            raise ValueError()
    except ValueError:
        await message.answer('Введите время окончания позже начала поиска, в пределах этих суток. Например, 18:00:')
        return
    selected_date = date.fromisoformat(data['date'])
    try:
        intervals, busy_lessons = await service.free_time_details(
            message.from_user.id, selected_date, data['duration'], data['start_minute'], end_minute)
    except StartInPast:
        await state.set_state(FindFreeTime.date)
        await message.answer('Выбранная дата уже прошла. Введите новую дату:')
        return
    except OverflowError:
        await message.answer('Эта граница выходит за поддерживаемый календарь. Введите время до 24:00:')
        return
    blocks = [f"Свободное время на {selected_date:%d.%m.%Y} для занятия на {data['duration']} мин.:"]
    if busy_lessons:
        blocks.append('Занятые интервалы:')
        blocks.extend(busy_lesson_text(lesson, selected_date) for lesson in busy_lessons)
    else:
        blocks.append('В выбранное время занятий нет.')
    if not intervals:
        blocks.append('В указанных границах подходящих промежутков нет.')
    else:
        blocks.append('Свободные промежутки:')
        for interval in intervals:
            end = '24:00' if interval.end.date() > selected_date else interval.end.strftime('%H:%M')
            starts = interval.start.strftime('%H:%M')
            if interval.latest_start != interval.start:
                starts += '–' + interval.latest_start.strftime('%H:%M')
            blocks.append(f'Свободно: {interval.start:%H:%M}–{end}\nМожно начать: {starts}')
    blocks.append('Занятие не записано. Для добавления используйте /add.')
    await state.clear()
    for text in schedule_messages(blocks):
        await message.answer(text)


def create_free_time_router():
    router = Router(name='free_time')
    router.message.register(free_handler, Command('free'))
    for callback, step in ((free_date_handler, FindFreeTime.date),
                           (free_duration_handler, FindFreeTime.duration),
                           (free_start_handler, FindFreeTime.start),
                           (free_end_handler, FindFreeTime.end)):
        router.message.register(callback, step, ~F.text.startswith('/'))
    return router
