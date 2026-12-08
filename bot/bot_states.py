"""States of the Telegram dialogues."""
from aiogram.fsm.state import State, StatesGroup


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


class Settings(StatesGroup):
    menu = State()
    confirm_delete = State()


class FindFreeTime(StatesGroup):
    date = State()
    duration = State()
    start = State()
    end = State()


class MoveLesson(StatesGroup):
    lesson_id = State()
    date = State()
    time = State()
    confirm = State()


class EditLesson(StatesGroup):
    lesson_id = State()
    field = State()
    value = State()
    confirm = State()
