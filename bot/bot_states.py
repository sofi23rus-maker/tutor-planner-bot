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
