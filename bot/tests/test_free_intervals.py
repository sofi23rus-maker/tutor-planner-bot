"""Interval search checked against an independent minute-by-minute oracle."""
import random
import unittest
from datetime import datetime, timedelta, date
from unittest.mock import Mock
from bot.free_intervals import find_free_intervals
from bot.lesson_service import LessonService
from bot.validators import StartInPast


BASE = datetime(2030, 1, 11)
NOW = datetime(2030, 1, 10, 12)


def lesson(start, duration):
    value = BASE + timedelta(minutes=start)
    return dict(date=value.strftime('%Y-%m-%d'), time=value.strftime('%H:%M'), duration=duration)


class FreeIntervalTests(unittest.TestCase):
    def search(self, entries, start=540, end=840, duration=60, now=NOW):
        return find_free_intervals(entries, BASE + timedelta(minutes=start),
                                   BASE + timedelta(minutes=end), duration, now)

    def values(self, result):
        return [(int((x.start-BASE).total_seconds()/60), int((x.end-BASE).total_seconds()/60),
                 int((x.latest_start-BASE).total_seconds()/60)) for x in result]

    def test_empty_day_returns_whole_window_and_last_possible_start(self):
        self.assertEqual(self.values(self.search([])), [(540,840,780)])

    def test_overlapping_nested_duplicate_and_touching_lessons_merge(self):
        entries = [lesson(660,60),lesson(600,60),lesson(630,60),lesson(620,10),lesson(600,60)]
        self.assertEqual(self.values(self.search(entries)), [(540,600,540),(720,840,780)])

    def test_exact_duration_fits_and_one_minute_short_does_not(self):
        self.assertEqual(self.values(self.search([],end=600)), [(540,600,540)])
        self.assertEqual(self.search([],end=599), [])

    def test_full_work_window_is_busy(self):
        self.assertEqual(self.search([lesson(500,400)]), [])

    def test_lessons_outside_window_and_touching_edges_do_not_block(self):
        self.assertEqual(self.values(self.search([lesson(480,60),lesson(840,60),lesson(-500,30)])),
                         [(540,840,780)])

    def test_previous_day_lesson_blocks_time_after_midnight(self):
        self.assertEqual(self.values(self.search([lesson(-30,90)],start=0,end=180,duration=30)),
                         [(60,180,150)])

    def test_lesson_extending_beyond_window_is_clipped(self):
        self.assertEqual(self.values(self.search([lesson(780,240)])), [(540,780,720)])

    def test_today_starts_strictly_after_now_rounded_to_next_minute(self):
        for now in (BASE.replace(hour=10), BASE.replace(hour=10,second=59,microsecond=999)):
            self.assertEqual(self.values(self.search([],now=now)), [(601,840,780)])

    def test_past_window_returns_no_intervals(self):
        self.assertEqual(self.search([], now=BASE.replace(hour=14)), [])

    def test_end_of_day_and_full_day_duration(self):
        self.assertEqual(self.values(self.search([],start=0,end=1440,duration=1440)), [(0,1440,0)])

    def test_invalid_duration_and_boundaries_are_rejected(self):
        for duration in (0,-1,1441,True,1.5):
            with self.subTest(duration=duration), self.assertRaises(ValueError):
                self.search([],duration=duration)
        for start,end in ((600,600),(700,600),(0,1441)):
            with self.subTest(start=start,end=end),self.assertRaises(ValueError):
                self.search([],start=start,end=end)

    def test_input_order_and_input_records_are_not_changed(self):
        entries=[lesson(730,30),lesson(600,60)]
        original=[dict(x) for x in entries]
        self.search(entries)
        self.assertEqual(entries,original)

    def test_random_schedules_match_independent_exhaustive_search(self):
        rng=random.Random(813)
        for case in range(150):
            # Include entries on both sides of midnight and across the window.
            occupied=[(rng.randrange(-180,1600),rng.randrange(1,241)) for _ in range(rng.randrange(25))]
            duration=rng.randrange(1,121)
            result=self.search([lesson(s,d) for s,d in occupied],start=0,end=240,duration=duration)
            actual={minute for interval in result for minute in range(
                int((interval.start-BASE).total_seconds()/60),
                int((interval.latest_start-BASE).total_seconds()/60)+1)}
            expected={minute for minute in range(241-duration)
                      if all(minute+duration <= start or minute >= start+length for start,length in occupied)}
            self.assertEqual(actual,expected,f'case {case}')


class FreeTimeServiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_requested_owners_lessons_are_loaded(self):
        repository=Mock()
        repository.list_lessons.return_value=[lesson(600,60)]
        service=LessonService(repository,clock=lambda:NOW)
        result=await service.free_intervals(101,date(2030,1,11),60,540,840)
        repository.list_lessons.assert_called_once_with(101)
        repository.add_lesson.assert_not_called()
        self.assertEqual([x.start.hour for x in result],[9,11])

    async def test_clock_is_refreshed_after_repository_read(self):
        repository=Mock();repository.list_lessons.return_value=[]
        clock=Mock(return_value=BASE.replace(hour=9))
        repository.list_lessons.side_effect=lambda user: clock.configure_mock(return_value=BASE.replace(hour=10)) or []
        service=LessonService(repository,clock=clock)
        result=await service.free_intervals(101,date(2030,1,11),30,540,840)
        self.assertEqual(result[0].start,BASE.replace(hour=10,minute=1))

    async def test_past_date_and_invalid_window_are_rejected(self):
        repository=Mock();repository.list_lessons.return_value=[]
        service=LessonService(repository,clock=lambda:NOW)
        with self.assertRaises(StartInPast):
            await service.free_intervals(101,date(2030,1,9),30,540,840)
        for start,end in ((600,600),(-1,600),(0,1441),(True,600)):
            with self.subTest(start=start,end=end), self.assertRaises(ValueError):
                await service.free_intervals(101,date(2030,1,11),30,start,end)
