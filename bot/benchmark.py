"""Reproducible service timings on synthetic, disposable SQLite only.

Run explicitly: python -m bot.benchmark
Never imports application/main/config or reads a configured database/token.
No timing thresholds: these are measurements, not pass/fail speed tests.
"""
import argparse
import asyncio
import csv
import hashlib
import json
import math
import platform
import sqlite3
import statistics
import subprocess
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path
from time import get_clock_info, perf_counter_ns

from bot.deletion_ledger import DeletionLedger
from bot.lesson_service import LessonService
from bot.privacy_storage import PrivacyRepository
from bot.sqlite_storage import LessonStorage


OWNERS = tuple(range(101, 111))
DAY = date(2030, 1, 2)
CLOCK = datetime(2030, 1, 1)


def records(per_owner):
    result = []
    for owner in OWNERS:
        for index in range(per_owner):
            result.append(dict(user_id=owner, id=index + 1,
                student='Synthetic student', subject='Synthetic subject',
                date=(DAY + timedelta(days=index // 5)).isoformat(),
                time=f'{9 + 2 * (index % 5):02d}:00', duration=60))
    return result


def summary(operation, count, samples):
    ordered = sorted(samples)
    return dict(operation=operation, lessons_per_owner=count, total_lessons=count * len(OWNERS),
                samples=len(samples), median_ms=statistics.median(samples),
                p95_ms=ordered[math.ceil(.95 * len(samples)) - 1],
                min_ms=ordered[0], max_ms=ordered[-1], samples_ms=samples)


async def measure(operation, count, invoke, verify, repeats, warmups):
    samples = []
    for index in range(warmups + repeats):
        start = perf_counter_ns()
        result = await invoke(index)
        elapsed = (perf_counter_ns() - start) / 1_000_000
        # Result validation is outside the timing, but failure aborts the run.
        verify(result)
        if index >= warmups:
            samples.append(elapsed)
    return summary(operation, count, samples)


def ensure(value, message):
    if not value:
        raise AssertionError(message)


async def run_size(folder, count, repeats, warmups, batches):
    raw = LessonStorage(folder / 'synthetic.sqlite3')
    raw.initialize()
    raw.import_records(records(count), 'synthetic-benchmark')
    repository = PrivacyRepository(raw, DeletionLedger(folder / 'synthetic-deletions.sqlite3'))
    repository.initialize()
    service = LessonService(repository, clock=lambda: CLOCK)
    rows = []
    rows.append(await measure('list_all', count, lambda _: service.list_lessons(101),
        lambda value: ensure(len(value) == count and all(x['user_id'] == 101 for x in value),
                             'Owner-scoped list mismatch'), repeats, warmups))
    rows.append(await measure('view_day', count, lambda _: service.day_lessons(101, DAY),
        lambda value: ensure([x['id'] for x in value] == list(range(1, 6)),
                             'Day result mismatch'), repeats, warmups))
    rows.append(await measure('view_week', count, lambda _: service.week_lessons(101, DAY),
        lambda value: ensure([x['id'] for x in value] == list(range(1, min(count, 35) + 1)),
                             'Week result mismatch'), repeats, warmups))

    def verify_free(value):
        gaps, busy = value
        ensure([x['id'] for x in busy] == list(range(1, 6)), 'Busy result mismatch')
        expected = [(h, h + 1) for h in (10, 12, 14, 16, 18)]
        ensure([(x.start.hour, x.end.hour) for x in gaps] == expected, 'Free gaps mismatch')
        ensure(all(x.latest_start == x.end - timedelta(minutes=30) for x in gaps),
               'Latest start mismatch')

    rows.append(await measure('find_free', count,
        lambda _: service.free_time_details(101, DAY, 30, 9 * 60, 19 * 60),
        verify_free, repeats, warmups))
    original = repository.list_lessons(101)[0]
    expected_time = None

    async def move(index):
        nonlocal original, expected_time
        expected_time = '19:00' if index % 2 == 0 else '20:00'
        number = await service.move_lesson(101, original, DAY.isoformat(), expected_time,
                                           f'benchmark-move-{index}')
        original = dict(original, time=expected_time)
        return number

    def verify_move(number):
        ensure(number == 1, 'Move number changed')
        current = repository.list_lessons(101)
        ensure(len(current) == count and next(x for x in current if x['id'] == 1) == original,
               'Move changed fields/count unexpectedly')

    rows.append(await measure('move_lesson', count, move, verify_move, repeats, warmups))

    # One request per owner per batch: queueing at the real shared repository lock
    # is included. This does not bypass the production serialization policy.
    parallel_samples = []
    batch_samples = []
    for batch in range(batches + 1):
        async def request(owner):
            start = perf_counter_ns()
            result = await service.week_lessons(owner, DAY)
            elapsed = (perf_counter_ns() - start) / 1_000_000
            ensure(len(result) == min(count, 35) and all(x['user_id'] == owner for x in result),
                   'Parallel request mismatch')
            return elapsed
        start = perf_counter_ns()
        values = await asyncio.gather(*(request(owner) for owner in OWNERS))
        elapsed = (perf_counter_ns() - start) / 1_000_000
        if batch:
            parallel_samples.extend(values)
            batch_samples.append(elapsed)
    rows.append(summary('parallel_week_request_10', count, parallel_samples))
    rows.append(summary('parallel_week_batch_10', count, batch_samples))
    with raw._connection() as db:
        ensure(db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok', 'Integrity check failed')
        ensure(db.execute('SELECT count(*) FROM lessons').fetchone()[0] == count * len(OWNERS),
               'Total record count changed')
        ensure(db.execute('SELECT count(*) FROM users').fetchone()[0] == len(OWNERS),
               'Owner count changed')
    return rows


def metadata(root):
    try:
        commit = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=root,
                                         text=True, stderr=subprocess.DEVNULL).strip()
    except (OSError, subprocess.SubprocessError):
        commit = None
    files = ('lesson_service.py', 'sqlite_storage.py', 'privacy_storage.py',
             'deletion_ledger.py', 'free_intervals.py', 'validators.py', 'benchmark.py')
    return dict(python=platform.python_version(), system=platform.system(),
                os_release=platform.release(), machine=platform.machine(),
                processor=platform.processor(), sqlite=sqlite3.sqlite_version,
                timer='perf_counter_ns', timer_resolution_s=get_clock_info('perf_counter').resolution,
                commit=commit, source_sha256={f: hashlib.sha256((root / 'bot' / f).read_bytes()).hexdigest()
                                             for f in files})


async def benchmark(args):
    root = Path(__file__).resolve().parents[1]
    destination = args.output.resolve() / datetime.now().strftime('run-%Y%m%d-%H%M%S-%f')
    destination.mkdir(parents=True, exist_ok=False)
    report = dict(environment=metadata(root),
                  conditions=dict(sizes=args.sizes, owners=len(OWNERS), repeats=args.repeats,
                                  warmups=args.warmups, concurrent_requests=len(OWNERS),
                                  measured_parallel_batches=args.batches, deletion_events=0,
                                  lessons_per_day=5, lesson_duration_minutes=60,
                                  selected_date=DAY.isoformat(), fixed_clock=CLOCK.isoformat(),
                                  free_window='09:00-19:00', requested_duration_minutes=30,
                                  p95_method='nearest rank', telegram=False,
                                  preparation_timed=False, individual_request_validation_timed=False,
                                  parallel_batch_includes_validation=True), results=[])
    for count in args.sizes:
        # Only the freshly created private temporary directory is removed.
        with tempfile.TemporaryDirectory(prefix='synthetic-', dir=destination) as temp:
            temp_path = Path(temp).resolve()
            ensure(temp_path.is_relative_to(destination), 'Temporary path escaped run directory')
            report['results'].extend(await run_size(temp_path, count, args.repeats,
                                                    args.warmups, args.batches))
        print(f'Completed {count} lessons per owner ({count * len(OWNERS)} total)', flush=True)
    (destination / 'results.json').write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding='utf-8')
    columns = ('operation', 'lessons_per_owner', 'total_lessons', 'samples', 'median_ms', 'p95_ms', 'min_ms', 'max_ms')
    with (destination / 'results.csv').open('w', newline='', encoding='utf-8-sig') as file:
        writer = csv.DictWriter(file, fieldnames=columns, extrasaction='ignore')
        writer.writeheader(); writer.writerows(report['results'])
    print(destination, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=Path(__file__).resolve().parents[1] / 'project_materials' / 'performance')
    parser.add_argument('--sizes', type=int, nargs='+', default=[10, 100, 1000, 10000])
    parser.add_argument('--repeats', type=int, default=21)
    parser.add_argument('--warmups', type=int, default=3)
    parser.add_argument('--batches', type=int, default=5)
    args = parser.parse_args()
    if any(n < 5 or n > 100000 for n in args.sizes) or args.repeats < 1 or args.warmups < 0 or args.batches < 1:
        parser.error('Invalid size or repetition count')
    asyncio.run(benchmark(args))


if __name__ == '__main__':
    main()
