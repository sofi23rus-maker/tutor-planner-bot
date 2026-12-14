"""Combine both completed runs; do not select the faster run."""
import json
import math
import statistics
from pathlib import Path

ROOT = Path(__file__).parent / 'performance'
paths = [ROOT / 'run-20261208-175753-833617' / 'results.json',
         ROOT / 'run-20261208-180047-021528' / 'results.json']
runs = [json.loads(p.read_text(encoding='utf-8')) for p in paths]
production_hashes = lambda d: {k: v for k, v in d['environment']['source_sha256'].items() if k != 'benchmark.py'}
assert production_hashes(runs[0]) == production_hashes(runs[1])
for key in ('sizes', 'owners', 'repeats', 'warmups', 'concurrent_requests',
            'measured_parallel_batches', 'deletion_events', 'lessons_per_day',
            'selected_date', 'fixed_clock', 'free_window', 'requested_duration_minutes'):
    assert runs[0]['conditions'][key] == runs[1]['conditions'][key]
summary = dict(date='08.12.2026', raw_reports=[str(p.relative_to(ROOT)) for p in paths],
               environment=runs[-1]['environment'], conditions=runs[-1]['conditions'],
               runs=2, individual_samples_per_operation=42, parallel_samples_per_size=100,
               description='Both runs combined; application sources and workload identical. '
                           'Only benchmark metadata field names were clarified between runs.',
               results=[])
for first, second in zip(runs[0]['results'], runs[1]['results']):
    assert (first['operation'], first['lessons_per_owner']) == (second['operation'], second['lessons_per_owner'])
    values = first['samples_ms'] + second['samples_ms']
    ordered = sorted(values)
    row = dict(first, samples_ms=values, samples=len(values), median_ms=statistics.median(values),
               p95_ms=ordered[math.ceil(.95 * len(values)) - 1], min_ms=min(values), max_ms=max(values))
    summary['results'].append(row)
(ROOT / 'summary.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')
lines = ['Измерение времени выполнения — 08.12.2026',
         'Два полных запуска; результаты объединены, более быстрый запуск не выбирался.',
         '10 пользователей, по 10/100/1000/10000 занятий. До 100000 записей в базе.',
         'В каждом запуске: 3 разогрева и 21 замер операции; 1 разогрев и 5 серий по 10 одновременных запросов недели.',
         'Итого 42 замера каждой одиночной операции и 100 параллельных запросов на каждый объём.',
         'Медиана и p95 (ближайший ранг) рассчитаны по объединённым исходным измерениям.',
         'Использованы LessonService, PrivacyRepository, LessonStorage; журнал удалений пустой.',
         'Подготовка базы и проверка результата исключены из времени отдельного запроса.',
         'Время полной параллельной серии также включает проверку результатов.',
         'Результаты запросов, число записей и целостность SQLite проверены. Измерения завершены без ошибок.',
         'Рабочая база, резервные копии, журнал и .env не открывались.',
         'Telegram, сеть, доставка сообщений, резервное копирование и длительная нагрузка не измерялись.',
         'Временные базы удалены; исходные JSON и CSV сохранены в двух каталогах run-....',
         '', 'занятий/владелец | операция | медиана, мс | p95, мс | максимум, мс']
for row in summary['results']:
    lines.append(f"{row['lessons_per_owner']} | {row['operation']} | {row['median_ms']:.3f} | {row['p95_ms']:.3f} | {row['max_ms']:.3f}")
(ROOT / 'Протокол измерения скорости.txt').write_text('\n'.join(lines) + '\n', encoding='utf-8')
for row in summary['results']:
    if row['lessons_per_owner'] == 10000:
        print(row['operation'], f"median={row['median_ms']:.2f} p95={row['p95_ms']:.2f} max={row['max_ms']:.2f}")
