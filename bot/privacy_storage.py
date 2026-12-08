"""Replay deletions after restoring a snapshot, keeping new user data intact.

The independent log is not part of schedule snapshots or their retention folder.
It stores a pseudonymous owner hash and sequence, never lesson contents. Keep the
log and identity file together when moving or restoring this application.
"""
import hashlib
import os
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from pathlib import Path
from bot.sqlite_storage import StorageError


def owner_hash(user_id):
    return hashlib.sha256(str(user_id).encode('ascii')).hexdigest()


class DeletionLedger:
    def __init__(self, path):
        self.path = Path(path).resolve()
        self.identity = self.path.with_suffix('.identity')
        self.log_id = None

    @contextmanager
    def connection(self):
        db = None
        try:
            db = sqlite3.connect(self.path.as_uri() + '?mode=rw', uri=True, timeout=5)
            db.execute('PRAGMA synchronous=FULL')
            yield db
            db.commit()
        except (sqlite3.Error, OSError) as exc:
            if db is not None:
                db.rollback()
            raise StorageError('Deletion log unavailable') from exc
        except BaseException:
            if db is not None:
                db.rollback()
            raise
        finally:
            if db is not None:
                db.close()

    def initialize(self):
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if not self.path.exists() and not self.identity.exists():
                log_id = uuid.uuid4().hex
                # The marker is durable before the DB: an interrupted setup fails
                # closed, never silently substitutes a new empty deletion history.
                with self.identity.open('x', encoding='ascii') as marker:
                    marker.write(log_id)
                    marker.flush()
                    os.fsync(marker.fileno())
                with self.path.open('xb'):
                    pass
                with self.connection() as db:
                    db.execute('CREATE TABLE identity (log_id TEXT NOT NULL)')
                    db.execute('INSERT INTO identity VALUES (?)', (log_id,))
                    db.execute('''CREATE TABLE deletions (
                        event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                        owner_hash TEXT NOT NULL,
                        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                    )''')
            if not self.path.exists() or not self.identity.exists():
                raise StorageError('Incomplete deletion history; restore it before startup')
            marker = self.identity.read_text(encoding='ascii')
            if len(marker) != 32 or any(ch not in '0123456789abcdef' for ch in marker):
                raise StorageError('Invalid deletion history identity')
            with self.connection() as db:
                if db.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
                    raise StorageError('Deletion history integrity check failed')
                row = db.execute('SELECT log_id FROM identity').fetchone()
                if row is None or row[0] != marker:
                    raise StorageError('Deletion history identity mismatch')
                db.execute('SELECT event_id,owner_hash FROM deletions LIMIT 1').fetchall()
            self.log_id = marker
        except (OSError, UnicodeError) as exc:
            raise StorageError('Deletion history cannot be initialized') from exc

    def record(self, user_id):
        if self.log_id is None:
            raise StorageError('Deletion history is not initialized')
        with self.connection() as db:
            return db.execute('INSERT INTO deletions(owner_hash) VALUES (?)',
                              (owner_hash(user_id),)).lastrowid

    def events(self):
        if self.log_id is None or not self.identity.exists():
            raise StorageError('Deletion history is not available')
        with self.connection() as db:
            identity = db.execute('SELECT log_id FROM identity').fetchone()
            if identity is None or identity[0] != self.log_id:
                raise StorageError('Deletion history changed')
            return db.execute('SELECT event_id,owner_hash FROM deletions ORDER BY event_id').fetchall()


class PrivacyRepository:
    """Serialize schedule operations and replay pending deletions before access."""
    def __init__(self, repository, ledger):
        self.repository = repository
        self.ledger = ledger
        self.lock = threading.RLock()

    def initialize(self):
        with self.lock:
            self.repository.initialize()
            # A DB that already knows a log may never start with a fresh empty log.
            with self.repository._connection() as db:
                has_state = db.execute("SELECT 1 FROM sqlite_master WHERE name='privacy_state'").fetchone()
                if has_state and (not self.ledger.path.exists() or not self.ledger.identity.exists()):
                    raise StorageError('Deletion history missing; do not reset it')
            self.ledger.initialize()
            self._apply_deletions()

    def _apply_deletions(self):
        events = self.ledger.events()
        maximum = events[-1][0] if events else 0
        with self.repository._connection(write=True) as db:
            db.execute('''CREATE TABLE IF NOT EXISTS privacy_state (
                singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                log_id TEXT NOT NULL, last_event INTEGER NOT NULL
            )''')
            state = db.execute('SELECT log_id,last_event FROM privacy_state WHERE singleton=1').fetchone()
            if state is not None and (state[0] != self.ledger.log_id or state[1] > maximum):
                raise StorageError('Deletion history does not match the database')
            last_event = state[1] if state else 0
            deleted_owners = {digest for event_id, digest in events if event_id > last_event}
            if deleted_owners:
                db.execute('PRAGMA secure_delete=ON')
                users = [row[0] for row in db.execute('SELECT user_id FROM users')]
                for user_id in users:
                    if owner_hash(user_id) in deleted_owners:
                        db.execute('DELETE FROM lessons WHERE user_id=?', (user_id,))
                        db.execute('DELETE FROM operations WHERE user_id=?', (user_id,))
                        db.execute('DELETE FROM users WHERE user_id=?', (user_id,))
            db.execute('INSERT OR REPLACE INTO privacy_state VALUES (1,?,?)',
                       (self.ledger.log_id, maximum))

    def list_lessons(self, user_id):
        with self.lock:
            self._apply_deletions()
            return self.repository.list_lessons(user_id)

    def add_lesson(self, user_id, data, operation_id):
        with self.lock:
            self._apply_deletions()
            return self.repository.add_lesson(user_id, data, operation_id)

    def cancel_lesson(self, user_id, lesson_id):
        with self.lock:
            self._apply_deletions()
            return self.repository.cancel_lesson(user_id, lesson_id)

    def delete_user_data(self, user_id):
        self.repository._user_id(user_id)
        with self.lock:
            self._apply_deletions()
            count = len(self.repository.list_lessons(user_id))
            # Commit the request independently BEFORE deleting schedule rows.
            # If schedule deletion fails, replay it before any subsequent access.
            self.ledger.record(user_id)
            self._apply_deletions()
            return count

    def backup(self, directory):
        with self.lock:
            self._apply_deletions()
            return self.repository.backup(directory)
