"""Independent deletion history with a synchronously updated SQLite mirror.

Both files use rollback journals (not WAL). ATTACH lets SQLite commit a deletion
event to both files atomically. This is local redundancy, not protection against
loss of the whole disk. Import does not open files.
"""
import hashlib
import os
import sqlite3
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
        self.mirror = self.path.with_name(self.path.stem + '.mirror.sqlite3')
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

    @staticmethod
    def _inspect(path):
        if not path.exists():
            return None
        db = None
        try:
            db = sqlite3.connect(path.as_uri() + '?mode=rw', uri=True, timeout=5)
            if db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                return None
            identity = db.execute('SELECT log_id FROM identity').fetchall()
            if len(identity) != 1:
                return None
            log_id = identity[0][0]
            if not isinstance(log_id, str) or len(log_id) != 32 or any(ch not in '0123456789abcdef' for ch in log_id):
                return None
            rows = db.execute('SELECT event_id,owner_hash,created_at FROM deletions ORDER BY event_id').fetchall()
            for event_id, digest, created_at in rows:
                if (type(event_id) is not int or event_id < 1 or not isinstance(digest, str)
                        or len(digest) != 64 or any(ch not in '0123456789abcdef' for ch in digest)
                        or not isinstance(created_at, str)):
                    return None
            return log_id, rows
        except sqlite3.Error as exc:
            if getattr(exc, 'sqlite_errorcode', None) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED, sqlite3.SQLITE_CANTOPEN):
                raise StorageError('Deletion log cannot be inspected safely') from exc
            return None
        finally:
            if db is not None:
                db.close()

    def _temporary(self):
        return self.path.with_name('.deletion-init-' + uuid.uuid4().hex + '.tmp')

    def _create_primary(self):
        temporary = self._temporary()
        db = None
        try:
            db = sqlite3.connect(str(temporary))
            db.execute('PRAGMA synchronous=FULL')
            db.execute('BEGIN IMMEDIATE')
            db.execute('CREATE TABLE identity (log_id TEXT NOT NULL)')
            db.execute('INSERT INTO identity VALUES (?)', (uuid.uuid4().hex,))
            db.execute('''CREATE TABLE deletions (
                event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                owner_hash TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )''')
            db.commit()
            db.close()
            db = None
            if self._inspect(temporary) is None:
                raise StorageError('New deletion log verification failed')
            # Publish only a complete DB; later steps can be resumed from it.
            os.replace(str(temporary), str(self.path))
        finally:
            if db is not None:
                db.close()
            if temporary.exists():
                temporary.unlink()

    def _copy_verified(self, source, destination):
        temporary = self._temporary()
        src = target = None
        try:
            src = sqlite3.connect(source.as_uri() + '?mode=rw', uri=True, timeout=5)
            target = sqlite3.connect(str(temporary))
            src.backup(target)
            target.close()
            target = None
            src.close()
            src = None
            copied = self._inspect(temporary)
            if copied is None or copied != self._inspect(source):
                raise StorageError('Deletion log recovery verification failed')
            os.replace(str(temporary), str(destination))
        finally:
            if target is not None:
                target.close()
            if src is not None:
                src.close()
            if temporary.exists():
                temporary.unlink()

    def _write_identity(self, log_id):
        temporary = self._temporary()
        try:
            with temporary.open('x', encoding='ascii') as marker:
                marker.write(log_id)
                marker.flush()
                os.fsync(marker.fileno())
            os.replace(str(temporary), str(self.identity))
        finally:
            if temporary.exists():
                temporary.unlink()

    def initialize(self, expected_state=None):
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if not any(path.exists() for path in (self.path, self.mirror, self.identity)):
                if expected_state is not None:
                    raise StorageError('Both deletion logs are missing; refusing a reset')
                self._create_primary()
            primary, mirror = self._inspect(self.path), self._inspect(self.mirror)
            if primary is not None and mirror is not None and primary != mirror:
                raise StorageError('Deletion logs disagree; do not choose an older copy automatically')
            valid = primary or mirror
            if valid is None:
                raise StorageError('No valid deletion log remains')
            log_id, events = valid
            maximum = events[-1][0] if events else 0
            if expected_state is not None and (expected_state[0] != log_id or expected_state[1] > maximum):
                raise StorageError('Deletion log is older than the schedule state')
            if self.identity.exists() and self.identity.read_text(encoding='ascii') != log_id:
                raise StorageError('Deletion log identity mismatch')
            if primary is None:
                self._copy_verified(self.mirror, self.path)
            if mirror is None:
                self._copy_verified(self.path, self.mirror)
            if not self.identity.exists():
                self._write_identity(log_id)
            self.log_id = log_id
        except (sqlite3.Error, OSError, UnicodeError) as exc:
            raise StorageError('Deletion history cannot be initialized or recovered') from exc

    def record(self, user_id):
        if self.log_id is None:
            raise StorageError('Deletion history is not initialized')
        with self.connection() as db:
            db.execute('PRAGMA journal_mode=DELETE')
            db.execute('ATTACH DATABASE ? AS mirror', (self.mirror.as_uri() + '?mode=rw',))
            db.execute('PRAGMA mirror.journal_mode=DELETE')
            db.execute('PRAGMA mirror.synchronous=FULL')
            db.execute('BEGIN IMMEDIATE')
            first = db.execute('SELECT log_id FROM main.identity').fetchall()
            second = db.execute('SELECT log_id FROM mirror.identity').fetchall()
            if first != [(self.log_id,)] or first != second:
                raise StorageError('Deletion log identity changed')
            rows = db.execute('SELECT * FROM main.deletions ORDER BY event_id').fetchall()
            if rows != db.execute('SELECT * FROM mirror.deletions ORDER BY event_id').fetchall():
                raise StorageError('Deletion mirror is not current')
            event_id = db.execute('INSERT INTO main.deletions(owner_hash) VALUES (?)',
                                  (owner_hash(user_id),)).lastrowid
            db.execute('INSERT INTO mirror.deletions SELECT * FROM main.deletions WHERE event_id=?', (event_id,))
        return event_id

    def events(self):
        if self.log_id is None or not self.identity.exists():
            raise StorageError('Deletion history is not available')
        with self.connection() as db:
            identity = db.execute('SELECT log_id FROM identity').fetchone()
            if identity is None or identity[0] != self.log_id:
                raise StorageError('Deletion history changed')
            return db.execute('SELECT event_id,owner_hash FROM deletions ORDER BY event_id').fetchall()
