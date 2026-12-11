"""Scheduling rules independent of Telegram. Repository is injected explicitly."""
import asyncio
from datetime import datetime, timedelta
from bot.validators import require_future
from bot.validators import StartInPast
from bot.free_intervals import find_free_intervals


class LessonService:
    def __init__(self, repository, clock=None):
        self.repository = repository
        self.now = clock or datetime.now

    async def list_lessons(self, user_id):
        return await asyncio.to_thread(self.repository.list_lessons, user_id)

    async def get_lesson(self, user_id, lesson_id):
        return await asyncio.to_thread(self.repository.get_lesson, user_id, lesson_id)

    async def lesson_page(self, user_id, page=0):
        return await asyncio.to_thread(self.repository.lesson_page, user_id, page, 5)

    async def edit_lesson(self, user_id, original, field, value, operation_id, approved_conflicts=()):
        return await asyncio.to_thread(self.repository.edit_lesson, user_id, original,
                                       field, value, operation_id, approved_conflicts)

    async def add_lesson(self, user_id, data, operation_id):
        require_future(data, self.now())
        return await asyncio.to_thread(self.repository.add_lesson, user_id, data, operation_id,
                                       clock=self.now)

    async def cancel_lesson(self, user_id, lesson_id):
        return await asyncio.to_thread(self.repository.cancel_lesson, user_id, lesson_id)

    async def move_lesson(self, user_id, original, new_date, new_time, operation_id,
                          approved_conflicts=()):
        return await asyncio.to_thread(self.repository.move_lesson, user_id, original,
                                       new_date, new_time, operation_id, approved_conflicts, self.now)

    async def delete_user_data(self, user_id):
        return await asyncio.to_thread(self.repository.delete_user_data, user_id)

    async def find_overlapping_lessons(self, user_id, data, exclude_id=None):
        start = datetime.fromisoformat(f"{data['date']}T{data['time']}")
        end = start + timedelta(minutes=data['duration'])
        overlapping = []
        for lesson in await self.list_lessons(user_id):
            if lesson['id'] == exclude_id:
                continue
            other_start = datetime.fromisoformat(f"{lesson['date']}T{lesson['time']}")
            other_end = other_start + timedelta(minutes=lesson['duration'])
            if start < other_end and other_start < end:
                overlapping.append(lesson)
        return overlapping

    async def day_lessons(self, user_id, selected_date):
        return await self._period_lessons(user_id, selected_date, 1)

    async def week_lessons(self, user_id, today):
        return await self._period_lessons(user_id, today, 7)

    async def _period_lessons(self, user_id, first_date, days):
        """Include every lesson intersecting the half-open viewing period."""
        period_start = datetime.combine(first_date, datetime.min.time())
        try:
            period_end = period_start + timedelta(days=days)
        except OverflowError:
            period_end = datetime.max
        result = []
        for row in await self.list_lessons(user_id):
            start = datetime.fromisoformat(f"{row['date']}T{row['time']}")
            end = start + timedelta(minutes=row['duration'])
            if start < period_end and period_start < end:
                result.append(row)
        return sorted(result, key=lambda row: (row['date'], row['time'], row['id']))

    async def free_intervals(self, user_id, selected_date, duration, start_minute, end_minute):
        intervals, _ = await self.free_time_details(
            user_id, selected_date, duration, start_minute, end_minute)
        return intervals

    async def free_time_details(self, user_id, selected_date, duration, start_minute, end_minute):
        """Return free intervals and matching lessons from one owner-scoped read."""
        if (type(start_minute) is not int or type(end_minute) is not int
                or not 0 <= start_minute < end_minute <= 1440):
            raise ValueError('Invalid work window')
        midnight = datetime.combine(selected_date, datetime.min.time())
        window_start = midnight + timedelta(minutes=start_minute)
        window_end = midnight + timedelta(minutes=end_minute)
        lessons = await self.list_lessons(user_id)
        # Refresh the clock after reading: time can pass during a slow operation.
        now = self.now()
        if selected_date < now.date():
            raise StartInPast()
        intervals = find_free_intervals(lessons, window_start, window_end, duration, now)
        busy = []
        for lesson in lessons:
            begin = datetime.fromisoformat(f"{lesson['date']}T{lesson['time']}")
            finish = begin + timedelta(minutes=lesson['duration'])
            if begin < window_end and finish > window_start:
                busy.append(lesson)
        busy.sort(key=lambda lesson: (lesson['date'], lesson['time']))
        return intervals, busy
