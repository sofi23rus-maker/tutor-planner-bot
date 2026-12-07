"""Run manually with the bot stopped. Does not read .env or print lesson data."""
import hashlib
import argparse
import json
import os
import sys
import uuid
from pathlib import Path

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from codex_files.sqlite_storage import LessonStorage, StorageError


ROOT = Path(__file__).resolve().parents[1]
DATABASE = ROOT / 'codex_files' / 'data' / 'lessons.sqlite3'


def check_records(records):
    """Return aggregate validation counts only, without identifying any owner."""
    if not isinstance(records, list):
        raise ValueError('Expected list')
    report = dict(total=len(records), missing_owner=0, invalid_owner=0,
                  invalid_id=0, duplicate_id=0, invalid_lesson=0)
    seen = set()
    for row in records:
        if not isinstance(row, dict):
            report['invalid_lesson'] += 1
            continue
        owner = row.get('user_id')
        if owner is None:
            report['missing_owner'] += 1
            continue
        if type(owner) is not int or not 0 < owner <= 9223372036854775807:
            report['invalid_owner'] += 1
            continue
        number = row.get('id')
        if type(number) is not int or not 0 < number <= 9223372036854775807:
            report['invalid_id'] += 1
            continue
        key = (owner, number)
        if key in seen:
            report['duplicate_id'] += 1
            continue
        seen.add(key)
        try:
            LessonStorage._lesson(row)
        except (KeyError, TypeError, ValueError, OverflowError):
            report['invalid_lesson'] += 1
    return report


def print_report(report):
    print('Всего записей:', report['total'])
    for key, title in [('missing_owner', 'Без user_id'),
                       ('invalid_owner', 'Некорректный формат user_id'),
                       ('invalid_id', 'Некорректный номер занятия'),
                       ('duplicate_id', 'Повторные номера одного владельца'),
                       ('invalid_lesson', 'Некорректные поля занятия')]:
        print(title + ':', report[key])


def safe_error(exc):
    if isinstance(exc, FileNotFoundError):
        return 'Не найден исходный lessons.json. Команда должна выполняться из проекта с этим файлом.'
    if isinstance(exc, PermissionError):
        return 'Нет доступа к файлу или каталогу. Остановите бот и проверьте права доступа.'
    if isinstance(exc, (json.JSONDecodeError, UnicodeDecodeError)):
        return 'Исходный файл не является корректным JSON в кодировке UTF-8.'
    if isinstance(exc, ValueError):
        return 'Некорректная структура или записи JSON. Выполните проверку с параметром --check.'
    if isinstance(exc, StorageError):
        return 'База уже существует с другим источником либо не прошла проверку. Она не перезаписывалась.'
    return 'Ошибка файловой системы при создании базы. Код ошибки ОС: ' + str(getattr(exc, 'errno', None))


def migrate(source, destination, skip_unowned=False):
    return _migrate_bytes(Path(source).read_bytes(), Path(destination), skip_unowned=skip_unowned)


def _migrate_bytes(raw, destination, skip_unowned=False):
    # Bind the import marker to both the original file and the selected policy.
    digest = hashlib.sha256(raw + (b'\x00skip-unowned-v1' if skip_unowned else b'')).hexdigest()
    if destination.exists():
        existing = LessonStorage(destination)
        existing.initialize()
        if existing.migration_matches(digest):
            return None
        raise StorageError('Destination already exists; it was not overwritten')
    records = json.loads(raw.decode('utf-8-sig'))
    if skip_unowned and isinstance(records, list):
        records = [row for row in records
                   if not (isinstance(row, dict) and row.get('user_id') is None)]
    report = check_records(records)
    if any(value for key, value in report.items() if key != 'total'):
        raise ValueError('Source records require review; run --check')
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name('migration-' + uuid.uuid4().hex + '.sqlite3')
    try:
        storage = LessonStorage(temporary)
        storage.initialize()
        count = storage.import_records(records, digest)
        storage.initialize()  # Verify committed database before publishing it.
        # A hard link publishes a complete file and refuses to replace an existing DB.
        os.link(str(temporary), str(destination))
        return count
    finally:
        if temporary.exists():
            temporary.unlink()


def main():
    parser = argparse.ArgumentParser(description='Перенос JSON в SQLite без вывода пользовательских данных')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--empty', action='store_true', help='создать пустую базу для новой установки без JSON')
    mode.add_argument('--check', action='store_true', help='только проверить JSON и показать числа, без переноса')
    mode.add_argument('--skip-unowned', action='store_true',
                      help='оставить записи без user_id только в исходном JSON; остальные перенести')
    args = parser.parse_args()
    if args.check:
        try:
            raw = (ROOT / 'lessons.json').read_bytes()
            report = check_records(json.loads(raw.decode('utf-8-sig')))
            print_report(report)
            print('Проверка завершена. Файлы не изменялись; содержимое записей не выводилось.')
            return int(any(value for key, value in report.items() if key != 'total'))
        except (OSError, ValueError) as exc:
            print('Проверка не завершена. ' + safe_error(exc))
            return 1
    try:
        raw = b'[]' if args.empty else (ROOT / 'lessons.json').read_bytes()
        count = _migrate_bytes(raw, DATABASE, skip_unowned=args.skip_unowned)
        if count is None:
            print('Перенос уже выполнен. Существующая база не изменена.')
        else:
            print(f'Перенос завершён. Записей перенесено: {count}.')
            if args.skip_unowned:
                skipped = sum(isinstance(row, dict) and row.get('user_id') is None
                              for row in json.loads(raw.decode('utf-8-sig')))
                print(f'Записей без владельца оставлено только в исходном JSON: {skipped}.')
    except (OSError, ValueError, StorageError) as exc:
        print('Перенос не завершён. ' + safe_error(exc) + ' '
              'Существующие файлы не перезаписывались. Не удаляйте их; сообщите об ошибке.')
        return 1
    try:
        LessonStorage(DATABASE).backup(DATABASE.parent / 'backups')
    except StorageError:
        print('База подготовлена, но резервную копию создать не удалось. '
              'Проверьте доступ к диску и повторите ту же команду.')
        return 1
    print('Резервная копия SQLite создана. Исходный lessons.json сохранён без изменений.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
