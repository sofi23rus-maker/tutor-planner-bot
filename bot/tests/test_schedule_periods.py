"""Day/week boundary checks using temporary owner-scoped SQLite schedules."""
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

from bot.lesson_service import LessonService
from bot.sqlite_storage import LessonStorage


class SchedulePeriodTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.storage = LessonStorage(Path(self.temp.name) / 'synthetic.sqlite3')
        self.storage.initialize()
        self.service = LessonService(self.storage, clock=lambda: datetime(2030, 1, 1))

    def add(self, day, time, duration, owner=101):
        number = self.storage.add_lesson(owner, dict(student='Synthetic', subject='Math',
            date=day, time=time, duration=duration), f'{day}-{time}-{duration}')
        return number

    async def test_night_lesson_is_visible_on_both_days_and_week_lower_boundary(self):
        number = self.add('2030-01-09', '23:30', 90)
        for day in (date(2030, 1, 9), date(2030, 1, 10)):
            self.assertEqual([x['id'] for x in await self.service.day_lessons(101, day)], [number])
        self.assertEqual([x['id'] for x in await self.service.week_lessons(101, date(2030, 1, 10))], [number])

    async def test_midnight_end_is_excluded_from_next_day_and_week(self):
        number = self.add('2030-01-09', '23:30', 30)
        self.assertEqual([x['id'] for x in await self.service.day_lessons(101, date(2030, 1, 9))], [number])
        self.assertEqual(await self.service.day_lessons(101, date(2030, 1, 10)), [])
        self.assertEqual(await self.service.week_lessons(101, date(2030, 1, 10)), [])

    async def test_period_upper_boundary_and_lesson_crossing_it(self):
        inside = self.add('2030-01-16', '23:30', 90)
        self.add('2030-01-17', '00:00', 60)
        self.assertEqual([x['id'] for x in await self.service.week_lessons(101, date(2030, 1, 10))], [inside])
        self.assertEqual([x['id'] for x in await self.service.day_lessons(101, date(2030, 1, 16))], [inside])

    async def test_24_hour_lesson_starting_at_midnight_occupies_only_that_day(self):
        number = self.add('2030-01-10', '00:00', 1440)
        self.assertEqual([x['id'] for x in await self.service.day_lessons(101, date(2030, 1, 10))], [number])
        self.assertEqual(await self.service.day_lessons(101, date(2030, 1, 11)), [])

    async def test_owner_isolation_and_chronological_order(self):
        daytime = self.add('2030-01-10', '12:00', 60)
        night = self.add('2030-01-09', '23:30', 90)
        self.add('2030-01-09', '23:45', 120, owner=202)
        for rows in (await self.service.day_lessons(101, date(2030, 1, 10)),
                     await self.service.week_lessons(101, date(2030, 1, 10))):
            self.assertEqual([x['id'] for x in rows], [night, daytime])
            self.assertTrue(all(x['user_id'] == 101 for x in rows))

    async def test_day_and_free_agree_on_previous_night_and_touching_start(self):
        number = self.add('2030-01-09', '23:30', 90)
        self.add('2030-01-09', '23:00', 60)  # Ends exactly at the day boundary.
        rows = await self.service.day_lessons(101, date(2030, 1, 10))
        free, busy = await self.service.free_time_details(101, date(2030, 1, 10), 30, 0, 120)
        self.assertEqual([x['id'] for x in rows], [number])
        self.assertEqual([x['id'] for x in busy], [number])
        self.assertEqual([(x.start, x.end) for x in free],
                         [(datetime(2030, 1, 10, 1), datetime(2030, 1, 10, 2))])

    async def test_last_supported_day_and_week_do_not_overflow(self):
        number = self.add('9999-12-31', '23:00', 59)
        for rows in (await self.service.day_lessons(101, date.max),
                     await self.service.week_lessons(101, date.max)):
            self.assertEqual([x['id'] for x in rows], [number])
