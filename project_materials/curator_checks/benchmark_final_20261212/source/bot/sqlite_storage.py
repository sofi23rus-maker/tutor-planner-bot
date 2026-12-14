"""SQLite repository. No configuration loading or database access on import.

The caller supplies the path explicitly. The existing JSON file is never read.
Times are naive local dates/times, matching the current bot's behaviour.
"""
import hashlib
import json
import os
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from bot.validators import require_future


class StorageError(Exception):
    """Storage failed; the caller must not report a successful change."""


class OperationConflict(StorageError):
    """An operation key was reused with a different payload."""


class MoveChanged(Exception):
    """The selected lesson disappeared or changed since it was displayed."""


class MoveAlreadyApplied(Exception):
    """A completed move was retried after a later change or cancellation."""


class MoveOverlap(Exception):
    """The current conflicts need explicit approval before moving."""
    def __init__(self, lessons):
        super().__init__('Schedule conflicts changed')
        self.lessons = lessons


class EditChanged(Exception):
    """The selected lesson changed or disappeared before confirmation."""


class EditAlreadyApplied(Exception):
    """The edit completed, followed by another change or cancellation."""


class EditOverlap(Exception):
    def __init__(self, lessons):
        super().__init__('Schedule conflicts changed')
        self.lessons = lessons


class LessonStorage:
    def __init__(self, path):
        self.path = Path(path).resolve()

    @contextmanager
    def _connection(self, write=False):
        connection = None
        try:
            # mode=rw prevents silent creation of an empty DB if the file disappears.
            connection = sqlite3.connect(self.path.as_uri() + '?mode=rw', uri=True, timeout=5)
            connection.row_factory = sqlite3.Row
            connection.execute('PRAGMA foreign_keys=ON')
            connection.execute('PRAGMA synchronous=FULL')
            if write:
                connection.execute('BEGIN IMMEDIATE')
            yield connection
            if write:
                connection.commit()
        except (sqlite3.Error, OSError) as exc:
            if connection is not None:
                connection.rollback()
            raise StorageError('Database operation failed') from exc
        except BaseException:
            if connection is not None:
                connection.rollback()
            raise
        finally:
            if connection is not None:
                connection.close()

    def initialize(self):
        """Explicitly create a new DB or verify a repository created by this module."""
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            # Exclusive file creation distinguishes new files from existing corrupt files.
            try:
                with self.path.open('xb'):
                    pass
                created = True
            except FileExistsError:
                created = False
            with self._connection(write=True) as db:
                version = db.execute('PRAGMA user_version').fetchone()[0]
                if not created:
                    if version != 1:
                        raise StorageError('Unrecognized database version; no changes made')
                    if db.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
                        raise StorageError('Database integrity check failed')
                    expected = {'users', 'lessons', 'operations'}
                    actual = {row[0] for row in db.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'")}
                    if not expected.issubset(actual):
                        raise StorageError('Incomplete database schema')
                    return
                db.execute('''CREATE TABLE users (
                    user_id INTEGER PRIMARY KEY CHECK(user_id > 0),
                    last_lesson_id INTEGER NOT NULL DEFAULT 0 CHECK(last_lesson_id >= 0)
                )''')
                db.execute('''CREATE TABLE lessons (
                    user_id INTEGER NOT NULL REFERENCES users(user_id),
                    id INTEGER NOT NULL CHECK(id > 0),
                    student TEXT NOT NULL CHECK(length(trim(student)) > 0),
                    subject TEXT NOT NULL CHECK(length(trim(subject)) > 0),
                    date TEXT NOT NULL,
                    time TEXT NOT NULL,
                    duration INTEGER NOT NULL CHECK(duration BETWEEN 1 AND 1440),
                    PRIMARY KEY(user_id, id)
                )''')
                db.execute('CREATE INDEX lessons_schedule ON lessons(user_id, date, time)')
                db.execute('''CREATE TABLE operations (
                    user_id INTEGER NOT NULL REFERENCES users(user_id),
                    operation_id TEXT NOT NULL,
                    payload_hash TEXT NOT NULL,
                    lesson_id INTEGER NOT NULL,
                    PRIMARY KEY(user_id, operation_id)
                )''')
                db.execute('PRAGMA user_version=1')
        except OSError as exc:
            raise StorageError('Cannot initialize database') from exc

    @staticmethod
    def _user_id(user_id):
        if type(user_id) is not int or user_id <= 0:
            raise ValueError('user_id must be a positive integer')

    @staticmethod
    def _lesson(data):
        clean = {}
        for field in ('student', 'subject'):
            value = data[field]
            if not isinstance(value, str) or not value.strip() or len(value) > 200:
                raise ValueError('Invalid ' + field)
            clean[field] = value.strip()
        start = datetime.strptime(data['date'] + 'T' + data['time'], '%Y-%m-%dT%H:%M')
        if start.strftime('%Y-%m-%d') != data['date'] or start.strftime('%H:%M') != data['time']:
            raise ValueError('Date and time must use canonical formats')
        if type(data['duration']) is not int or not 1 <= data['duration'] <= 1440:
            raise ValueError('Invalid duration')
        # Reject an unrepresentable end before any write or ID allocation.
        start + timedelta(minutes=data['duration'])
        clean.update(date=data['date'], time=data['time'], duration=data['duration'])
        return clean

    def add_lesson(self, user_id, data, operation_id, clock=None):
        """Atomically allocate a personal ID and save once per operation key.

        The same key and payload return the original ID, even after cancellation,
        without restoring the cancelled lesson. Different payloads are rejected.
        When supplied by the service, clock is checked after the write lock is
        acquired. Imports may omit it to preserve historical lesson dates.
        """
        self._user_id(user_id)
        clean = self._lesson(data)
        if not isinstance(operation_id, str) or not operation_id.strip() or len(operation_id) > 200:
            raise ValueError('Invalid operation_id')
        digest = hashlib.sha256(json.dumps(clean, sort_keys=True, ensure_ascii=False).encode('utf-8')).hexdigest()
        with self._connection(write=True) as db:
            previous = db.execute('''SELECT lesson_id, payload_hash FROM operations
                WHERE user_id=? AND operation_id=?''', (user_id, operation_id)).fetchone()
            if previous:
                if previous['payload_hash'] != digest:
                    raise OperationConflict('Operation key already used with different data')
                return previous['lesson_id']
            if clock is not None:
                require_future(clean, clock())
            db.execute('INSERT OR IGNORE INTO users(user_id) VALUES (?)', (user_id,))
            db.execute('UPDATE users SET last_lesson_id=last_lesson_id+1 WHERE user_id=?', (user_id,))
            lesson_id = db.execute('SELECT last_lesson_id FROM users WHERE user_id=?', (user_id,)).fetchone()[0]
            db.execute('''INSERT INTO lessons(user_id,id,student,subject,date,time,duration)
                VALUES (?,?,?,?,?,?,?)''', (user_id, lesson_id, clean['student'], clean['subject'],
                                          clean['date'], clean['time'], clean['duration']))
            db.execute('INSERT INTO operations VALUES (?,?,?,?)', (user_id, operation_id, digest, lesson_id))
            return lesson_id

    def list_lessons(self, user_id):
        self._user_id(user_id)
        with self._connection() as db:
            return [dict(row) for row in db.execute('''SELECT id,user_id,student,subject,date,time,duration
                FROM lessons WHERE user_id=? ORDER BY date,time,id''', (user_id,))]

    def get_lesson(self, user_id, lesson_id):
        self._user_id(user_id)
        if type(lesson_id) is not int or not 0 < lesson_id <= 2**63 - 1:
            raise ValueError('Invalid lesson_id')
        with self._connection() as db:
            row = db.execute('SELECT * FROM lessons WHERE user_id=? AND id=?', (user_id, lesson_id)).fetchone()
            return dict(row) if row else None

    def lesson_page(self, user_id, page=0, page_size=5):
        """Count and select from one read snapshot; fetch only one bounded page."""
        self._user_id(user_id)
        if type(page) is not int or page < 0 or type(page_size) is not int or not 1 <= page_size <= 5:
            raise ValueError('Invalid page')
        with self._connection() as db:
            db.execute('BEGIN')
            total = db.execute('SELECT count(*) FROM lessons WHERE user_id=?', (user_id,)).fetchone()[0]
            pages = max(1, (total + page_size - 1) // page_size)
            page = min(page, pages - 1)
            rows = [dict(row) for row in db.execute('''SELECT * FROM lessons WHERE user_id=?
                ORDER BY date,time,id LIMIT ? OFFSET ?''', (user_id, page_size, page * page_size))]
            return dict(lessons=rows, total=total, page=page, pages=pages)

    def cancel_lesson(self, user_id, lesson_id):
        self._user_id(user_id)
        if type(lesson_id) is not int or lesson_id <= 0:
            raise ValueError('Invalid lesson_id')
        with self._connection(write=True) as db:
            result = db.execute('DELETE FROM lessons WHERE user_id=? AND id=?', (user_id, lesson_id))
            return result.rowcount == 1

    def move_lesson(self, user_id, original, new_date, new_time, operation_id,
                    approved_conflicts=(), clock=None):
        """Compare and update atomically; retries never restore an old position.

        The existing operations table also records moves. Namespaced keys and
        typed payload hashes distinguish them from additions without a migration.
        Check the clock and conflicts AFTER obtaining the SQLite write lock.
        """
        target = dict(original, date=new_date, time=new_time)
        return self._change_lesson(user_id, original, target, operation_id, 'move', approved_conflicts, clock)

    def edit_lesson(self, user_id, original, field, value, operation_id, approved_conflicts=()):
        if field not in ('student', 'subject', 'duration'):
            raise ValueError('Invalid editable field')
        return self._change_lesson(user_id, original, dict(original, **{field: value}),
                                   operation_id, 'edit', approved_conflicts)

    def _change_lesson(self, user_id, original, proposed, operation_id, kind,
                        approved_conflicts=(), clock=None):
        self._user_id(user_id)
        lesson_id = original['id']
        if type(lesson_id) is not int or not 0 < lesson_id <= 2**63 - 1:
            raise ValueError('Invalid lesson_id')
        before = self._lesson(original)
        target = self._lesson(proposed)
        # Reject a calendar overflow before starting a transaction.
        datetime.fromisoformat(f"{target['date']}T{target['time']}") + timedelta(minutes=target['duration'])
        if not isinstance(operation_id, str) or not operation_id.strip() or len(operation_id) > 195:
            raise ValueError('Invalid operation_id')
        key = kind + ':' + operation_id
        payload = dict(kind=kind, id=lesson_id, original=before, target=target)
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode('utf-8')).hexdigest()
        changed = MoveChanged if kind == 'move' else EditChanged
        applied = MoveAlreadyApplied if kind == 'move' else EditAlreadyApplied
        overlap = MoveOverlap if kind == 'move' else EditOverlap

        def signature(rows):
            return sorted((row['id'], json.dumps(self._lesson(row), sort_keys=True, ensure_ascii=False))
                          for row in rows)

        with self._connection(write=True) as db:
            previous = db.execute('SELECT lesson_id,payload_hash FROM operations WHERE user_id=? AND operation_id=?',
                                  (user_id, key)).fetchone()
            if previous:
                if previous['payload_hash'] != digest:
                    raise OperationConflict('Change key already used with different data')
                current = db.execute('SELECT * FROM lessons WHERE user_id=? AND id=?',
                                     (user_id, lesson_id)).fetchone()
                if current is None or self._lesson(dict(current)) != target:
                    raise applied()
                return previous['lesson_id']
            row = db.execute('SELECT * FROM lessons WHERE user_id=? AND id=?', (user_id, lesson_id)).fetchone()
            if row is None or self._lesson(dict(row)) != before:
                raise changed()
            start = datetime.fromisoformat(f"{target['date']}T{target['time']}")
            if kind == 'move':
                require_future(target, (clock or datetime.now)())
            end = start + timedelta(minutes=target['duration'])
            conflicts = []
            if kind == 'move' or target['duration'] != before['duration']:
                for other in db.execute('SELECT * FROM lessons WHERE user_id=? AND id<>? ORDER BY date,time,id',
                                        (user_id, lesson_id)):
                    other_start = datetime.fromisoformat(f"{other['date']}T{other['time']}")
                    if start < other_start + timedelta(minutes=other['duration']) and other_start < end:
                        conflicts.append(dict(other))
            # A stale approval cannot silently allow newly added/changed conflicts.
            if conflicts and signature(conflicts) != signature(approved_conflicts):
                raise overlap(conflicts)
            db.execute('UPDATE lessons SET student=?,subject=?,date=?,time=?,duration=? WHERE user_id=? AND id=?',
                       (target['student'], target['subject'], target['date'], target['time'],
                        target['duration'], user_id, lesson_id))
            db.execute('INSERT INTO operations VALUES (?,?,?,?)', (user_id, key, digest, lesson_id))
            return lesson_id

    def delete_user_data(self, user_id):
        """Forget this owner's active data atomically. External copies are separate."""
        self._user_id(user_id)
        with self._connection(write=True) as db:
            db.execute('PRAGMA secure_delete=ON')
            deleted = db.execute('DELETE FROM lessons WHERE user_id=?', (user_id,)).rowcount
            db.execute('DELETE FROM operations WHERE user_id=?', (user_id,))
            db.execute('DELETE FROM users WHERE user_id=?', (user_id,))
            return deleted

    def import_records(self, records, source_hash):
        """Import validated legacy rows into an empty repository in one transaction."""
        if not isinstance(records, list):
            raise ValueError('Expected a list of lessons')
        validated = []
        seen = set()
        for index, record in enumerate(records, 1):
            try:
                self._user_id(record['user_id'])
                lesson_id = record['id']
                if type(lesson_id) is not int or lesson_id <= 0:
                    raise ValueError()
                key = (record['user_id'], lesson_id)
                if key in seen:
                    raise ValueError()
                seen.add(key)
                clean = self._lesson(record)
                validated.append((record['user_id'], lesson_id, clean))
            except (KeyError, TypeError, ValueError, OverflowError):
                # Do not put personal data in exceptions or terminal output.
                raise ValueError('Invalid or duplicate record at position ' + str(index)) from None
        with self._connection(write=True) as db:
            if db.execute('SELECT count(*) FROM users').fetchone()[0]:
                raise StorageError('Import requires a new empty database')
            db.execute('CREATE TABLE migration_info (source_hash TEXT NOT NULL, record_count INTEGER NOT NULL)')
            for user_id, lesson_id, clean in validated:
                db.execute('INSERT OR IGNORE INTO users(user_id) VALUES (?)', (user_id,))
                db.execute('UPDATE users SET last_lesson_id=max(last_lesson_id,?) WHERE user_id=?',
                           (lesson_id, user_id))
                db.execute('INSERT INTO lessons VALUES (?,?,?,?,?,?,?)',
                           (user_id, lesson_id, clean['student'], clean['subject'],
                            clean['date'], clean['time'], clean['duration']))
            db.execute('INSERT INTO migration_info VALUES (?,?)', (source_hash, len(validated)))
            return len(validated)

    def migration_matches(self, source_hash):
        with self._connection() as db:
            exists = db.execute("SELECT 1 FROM sqlite_master WHERE name='migration_info'").fetchone()
            if not exists:
                return False
            row = db.execute('SELECT source_hash FROM migration_info').fetchone()
            return row is not None and row[0] == source_hash

    def backup(self, directory):
        """Create and verify a consistent snapshot without replacing any existing file."""
        directory = Path(directory).resolve()
        temporary = None
        try:
            directory.mkdir(parents=True, exist_ok=True)
            name = 'lessons-' + datetime.now().strftime('%Y%m%d-%H%M%S') + '-' + uuid.uuid4().hex
            temporary = directory / (name + '.tmp')
            destination = directory / (name + '.sqlite3')
            with self._connection() as source:
                target = sqlite3.connect(str(temporary))
                try:
                    source.backup(target)
                    if target.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                        raise StorageError('Backup integrity check failed')
                finally:
                    target.close()
            os.replace(str(temporary), str(destination))
            return destination
        except (OSError, sqlite3.Error) as exc:
            raise StorageError('Cannot create backup') from exc
        finally:
            if temporary is not None and temporary.exists():
                try:
                    temporary.unlink()
                except OSError as exc:
                    raise StorageError('Temporary backup cleanup failed') from exc
