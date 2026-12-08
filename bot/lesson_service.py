"""Scheduling rules independent of Telegram. Repository is injected explicitly."""
import asyncio
from datetime import datetime, timedelta
from bot.validators import require_future


class LessonService:
    def __init__(self, repository, clock=None):
        self.repository = repository
        self.now = clock or datetime.now

    async def list_lessons(self, user_id):
        return await asyncio.to_thread(self.repository.list_lessons, user_id)

    async def add_lesson(self, user_id, data, operation_id):
        require_future(data, self.now())
        return await asyncio.to_thread(self.repository.add_lesson, user_id, data, operation_id)

    async def cancel_lesson(self, user_id, lesson_id):
        return await asyncio.to_thread(self.repository.cancel_lesson, user_id, lesson_id)

    async def delete_user_data(self, user_id):
        return await asyncio.to_thread(self.repository.delete_user_data, user_id)

    async def find_overlapping_lessons(self, user_id, data):
        start = datetime.fromisoformat(f"{data['date']}T{data['time']}")
        end = start + timedelta(minutes=data['duration'])
        overlapping = []
        for lesson in await self.list_lessons(user_id):
            other_start = datetime.fromisoformat(f"{lesson['date']}T{lesson['time']}")
            other_end = other_start + timedelta(minutes=lesson['duration'])
            if start < other_end and other_start < end:
                overlapping.append(lesson)
        return overlapping

    async def day_lessons(self, user_id, selected_date):
        return [row for row in await self.list_lessons(user_id)
                if row['date'] == selected_date.isoformat()]

    async def week_lessons(self, user_id, today):
        end = today + timedelta(days=7)
        return [row for row in await self.list_lessons(user_id)
                if today.isoformat() <= row['date'] < end.isoformat()]
