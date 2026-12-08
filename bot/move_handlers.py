"""Move an existing lesson only after an explicit, current confirmation."""
import uuid
from datetime import datetime, timedelta
from aiogram import Router, F
from aiogram.filters import Command
from bot.bot_states import MoveLesson
from bot.message_utils import schedule_messages
from bot.sqlite_storage import MoveChanged, MoveOverlap, MoveAlreadyApplied
from bot.validators import parse_date, parse_time, require_future, StartInPast


async def move_handler(message, state):
    await state.clear()
    await state.set_state(MoveLesson.lesson_id)
    await message.answer('Введите номер занятия, которое хотите перенести. '
                         'Номер можно посмотреть через /day, /week или /all. '
                         'Для выхода без переноса используйте /start.')


async def move_number_handler(message, state, service):
    try:
        number = int(message.text.strip()) if message.text else 0
        if not 0 < number <= 2**63 - 1:
            raise ValueError()
    except ValueError:
        await message.answer('Введите целый положительный номер занятия, например 3:')
        return
    original = next((row for row in await service.list_lessons(message.from_user.id)
                     if row['id'] == number), None)
    if original is None:
        await message.answer('Занятие с таким номером не найдено. Проверьте номер и введите его ещё раз:')
        return
    await begin_move(message, state, original)


async def begin_move(message, state, original):
    """Use the same move flow for /move and the date/time choice in /edit."""
    await state.clear()
    await state.update_data(original=original, move_operation_id=uuid.uuid4().hex)
    await state.set_state(MoveLesson.date)
    date = datetime.fromisoformat(original['date']).strftime('%d.%m.%Y')
    await message.answer(f"Занятие № {original['id']}: {original['student']} · {original['subject']}\n"
                         f"Сейчас: {date} · {original['time']} · {original['duration']} мин.\n"
                         'Введите новую дату в формате ДД.ММ.ГГГГ:')


async def move_date_handler(message, state, service):
    try:
        if not message.text:
            raise ValueError()
        now = service.now()
        selected = parse_date(message.text, now.year)
        if selected < now.date():
            raise ValueError()
    except ValueError:
        await message.answer('Введите сегодняшнюю или будущую дату в формате ДД.ММ.ГГГГ:')
        return
    await state.update_data(new_date=selected.isoformat(), approved_conflicts=[])
    await state.set_state(MoveLesson.time)
    await message.answer('Введите новое время начала в формате ЧЧ:ММ:')


async def show_confirmation(message, state, data, conflicts):
    await state.update_data(approved_conflicts=conflicts)
    await state.set_state(MoveLesson.confirm)
    original = data['original']
    date = datetime.fromisoformat(data['new_date']).strftime('%d.%m.%Y')
    blocks = [f"Перенести занятие № {original['id']}?\n"
              f"Ученик: {original['student']}\nПредмет: {original['subject']}\n"
              f"Новая дата: {date}\nНовое время: {data['new_time']}\n"
              f"Продолжительность: {original['duration']} мин."]
    if conflicts:
        blocks.append('Внимание: новое время пересекается с занятиями:')
        for lesson in conflicts:
            shown_date = datetime.fromisoformat(lesson['date']).strftime('%d.%m.%Y')
            blocks.append(f"№ {lesson['id']} · {shown_date} · {lesson['time']}\n"
                          f"Ученик: {lesson['student']}\nПродолжительность: {lesson['duration']} мин.")
        blocks.append('Всё равно перенести? Ответьте «Да» или «Нет».')
    else:
        blocks.append('Ответьте «Да» или «Нет».')
    for text in schedule_messages(blocks):
        await message.answer(text)


async def move_time_handler(message, state, service):
    data = await state.get_data()
    try:
        if not message.text:
            raise ValueError()
        new_time = parse_time(message.text).strftime('%H:%M')
        target = dict(data['original'], date=data['new_date'], time=new_time)
        start = require_future(target, service.now())
        start + timedelta(minutes=target['duration'])
    except StartInPast:
        await state.set_state(MoveLesson.date)
        await message.answer('Указанное начало уже прошло. Введите новую дату:')
        return
    except (ValueError, OverflowError):
        await message.answer('Введите корректное время в формате ЧЧ:ММ. Занятие должно помещаться в поддерживаемый календарь:')
        return
    if (target['date'], target['time']) == (data['original']['date'], data['original']['time']):
        await message.answer('Занятие уже назначено на это время. Введите другое время или /start для выхода:')
        return
    await state.update_data(new_time=new_time)
    data['new_time'] = new_time
    conflicts = await service.find_overlapping_lessons(message.from_user.id, target,
                                                      exclude_id=data['original']['id'])
    await show_confirmation(message, state, data, conflicts)


async def move_confirm_handler(message, state, service):
    data = await state.get_data()
    # A repeated delivery after clearing the FSM must never move again.
    if not {'original', 'new_date', 'new_time', 'move_operation_id'}.issubset(data):
        return
    answer = message.text.strip().lower() if message.text else ''
    if answer == 'нет':
        await state.clear()
        await message.answer('Перенос отменён. Прежняя дата и время сохранены.')
        return
    if answer != 'да':
        await message.answer('Ответьте «Да» или «Нет».')
        return
    try:
        number = await service.move_lesson(message.from_user.id, data['original'],
            data['new_date'], data['new_time'], data['move_operation_id'], data.get('approved_conflicts', []))
    except StartInPast:
        await state.set_state(MoveLesson.date)
        await message.answer('Пока вы подтверждали перенос, новое время уже прошло. '
                             'Прежняя запись сохранена. Введите новую дату:')
        return
    except MoveChanged:
        await state.clear()
        await message.answer('Выбранное занятие уже изменено или удалено. '
                             'Перенос не выполнен. Проверьте /all и начните заново через /move.')
        return
    except MoveAlreadyApplied:
        await state.clear()
        await message.answer('Этот перенос уже был сохранён, но затем занятие изменено или удалено. '
                             'Повторный ответ ничего не изменил. Проверьте расписание через /all.')
        return
    except MoveOverlap as exc:
        await message.answer('Расписание изменилось: появились другие пересечения. Проверьте их перед переносом.')
        await show_confirmation(message, state, data, exc.lessons)
        return
    await state.clear()
    date = datetime.fromisoformat(data['new_date']).strftime('%d.%m.%Y')
    await message.answer(f"Занятие № {number} перенесено на {date} в {data['new_time']}.\n"
                         'Номер, ученик, предмет и продолжительность сохранены.')


def create_move_router():
    router = Router(name='move')
    router.message.register(move_handler, Command('move'))
    for callback, step in ((move_number_handler, MoveLesson.lesson_id),
                           (move_date_handler, MoveLesson.date),
                           (move_time_handler, MoveLesson.time),
                           (move_confirm_handler, MoveLesson.confirm)):
        router.message.register(callback, step, ~F.text.startswith('/'))
    return router
