"""Edit one field of an owner-scoped lesson, preserving its personal number."""
import uuid
from datetime import datetime, timedelta
from aiogram import Router, F
from aiogram.filters import Command
from bot.bot_states import EditLesson
from bot.duration import parse_duration
from bot.message_utils import schedule_messages
from bot.move_handlers import begin_move
from bot.sqlite_storage import EditChanged, EditAlreadyApplied, EditOverlap


FIELDS = {'1': 'student', 'ученик': 'student', 'имя': 'student',
          '2': 'subject', 'предмет': 'subject',
          '3': 'duration', 'продолжительность': 'duration',
          '4': 'schedule', 'дата и время': 'schedule'}
LABELS = {'student': 'Ученик', 'subject': 'Предмет', 'duration': 'Продолжительность'}


async def edit_handler(message, state):
    await state.clear()
    await state.set_state(EditLesson.lesson_id)
    await message.answer('Введите номер занятия, которое хотите изменить. '
                         'Номер можно посмотреть через /day, /week или /all. '
                         'Для выхода без изменений используйте /start.')


async def edit_number_handler(message, state, service):
    try:
        number = int(message.text.strip()) if message.text else 0
        if not 0 < number <= 2**63 - 1:
            raise ValueError()
    except ValueError:
        await message.answer('Введите целый положительный номер занятия, например 3:')
        return
    original = await service.get_lesson(message.from_user.id, number)
    if original is None:
        await message.answer('Занятие с таким номером не найдено. Проверьте номер и введите его ещё раз:')
        return
    await state.update_data(edit_original=original, edit_operation_id=uuid.uuid4().hex)
    await state.set_state(EditLesson.field)
    date = datetime.fromisoformat(original['date']).strftime('%d.%m.%Y')
    await message.answer(f"Занятие № {number} · {date} · {original['time']}\n"
                         f"Ученик: {original['student']}\nПредмет: {original['subject']}\n"
                         f"Продолжительность: {original['duration']} мин.\n\n"
                         'Что изменить?\n1 — ученик\n2 — предмет\n3 — продолжительность\n'
                         '4 — дата и время\nОтправьте номер поля.')


async def edit_field_handler(message, state):
    field = FIELDS.get(message.text.strip().lower()) if message.text else None
    if field is None:
        await message.answer('Выберите поле: 1 — ученик, 2 — предмет, '
                             '3 — продолжительность, 4 — дата и время.')
        return
    if field == 'schedule':
        data = await state.get_data()
        await begin_move(message, state, data['edit_original'])
        return
    await state.update_data(edit_field=field)
    await state.set_state(EditLesson.value)
    prompts = {'student': 'Введите новое имя ученика:', 'subject': 'Введите новый предмет:',
               'duration': 'Введите новую продолжительность, например 60 минут или 1,5 часа:'}
    await message.answer(prompts[field])


async def show_edit_confirmation(message, state, data, conflicts):
    await state.update_data(edit_conflicts=conflicts)
    await state.set_state(EditLesson.confirm)
    original, field, value = data['edit_original'], data['edit_field'], data['edit_value']
    suffix = ' мин.' if field == 'duration' else ''
    blocks = [f"Изменить занятие № {original['id']}?\n"
              f"{LABELS[field]}: {original[field]}{suffix} → {value}{suffix}\n"
              'Номер, дата, время и остальные сведения сохранятся.']
    if conflicts:
        blocks.append('Новая продолжительность вызывает пересечение с занятиями:')
        for lesson in conflicts:
            date = datetime.fromisoformat(lesson['date']).strftime('%d.%m.%Y')
            blocks.append(f"№ {lesson['id']} · {date} · {lesson['time']}\n"
                          f"Ученик: {lesson['student']}\nПродолжительность: {lesson['duration']} мин.")
        blocks.append('Всё равно изменить? Ответьте «Да» или «Нет».')
    else:
        blocks.append('Ответьте «Да» или «Нет».')
    for text in schedule_messages(blocks):
        await message.answer(text)


async def edit_value_handler(message, state, service):
    data = await state.get_data()
    field = data['edit_field']
    if field == 'duration':
        value = parse_duration(message.text) if message.text else None
        if value is None:
            await message.answer('Введите продолжительность от 1 минуты до 24 часов, например 60 минут:')
            return
        original = data['edit_original']
        try:
            datetime.fromisoformat(f"{original['date']}T{original['time']}") + timedelta(minutes=value)
        except OverflowError:
            await message.answer('Конец занятия выходит за поддерживаемый календарь. Введите меньшую продолжительность:')
            return
    else:
        value = message.text.strip() if message.text else ''
        if not value or len(value) > 200:
            await message.answer('Введите непустой текст длиной не больше 200 символов:')
            return
    if value == data['edit_original'][field]:
        await message.answer('Это значение уже сохранено. Введите другое или /start для выхода:')
        return
    await state.update_data(edit_value=value)
    data['edit_value'] = value
    conflicts = []
    if field == 'duration':
        target = dict(data['edit_original'], duration=value)
        conflicts = await service.find_overlapping_lessons(message.from_user.id, target,
                                                           exclude_id=target['id'])
    await show_edit_confirmation(message, state, data, conflicts)


async def edit_confirm_handler(message, state, service):
    data = await state.get_data()
    if not {'edit_original', 'edit_field', 'edit_value', 'edit_operation_id'}.issubset(data):
        return
    answer = message.text.strip().lower() if message.text else ''
    if answer == 'нет':
        await state.clear()
        await message.answer('Редактирование отменено. Изменения не сохранены.')
        return
    if answer != 'да':
        await message.answer('Ответьте «Да» или «Нет».')
        return
    try:
        number = await service.edit_lesson(message.from_user.id, data['edit_original'],
            data['edit_field'], data['edit_value'], data['edit_operation_id'], data.get('edit_conflicts', []))
    except EditChanged:
        await state.clear()
        await message.answer('Занятие уже изменено или удалено. Новые изменения не сохранены. '
                             'Проверьте /all и начните заново через /edit.')
        return
    except EditAlreadyApplied:
        await state.clear()
        await message.answer('Эти изменения уже были сохранены, но затем занятие изменено или удалено. '
                             'Повторный ответ ничего не изменил. Проверьте /all.')
        return
    except EditOverlap as exc:
        await message.answer('Расписание изменилось. Проверьте актуальные пересечения:')
        await show_edit_confirmation(message, state, data, exc.lessons)
        return
    await state.clear()
    suffix = ' мин.' if data['edit_field'] == 'duration' else ''
    await message.answer(f"Занятие № {number} изменено.\n"
                         f"{LABELS[data['edit_field']]}: {data['edit_value']}{suffix}")


def create_edit_router():
    router = Router(name='edit')
    router.message.register(edit_handler, Command('edit'))
    for handler, step in ((edit_number_handler, EditLesson.lesson_id),
                           (edit_field_handler, EditLesson.field),
                           (edit_value_handler, EditLesson.value),
                           (edit_confirm_handler, EditLesson.confirm)):
        router.message.register(handler, step, ~F.text.startswith('/'))
    return router
