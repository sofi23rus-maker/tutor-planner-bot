"""Apply independently mirrored deletion history before serving schedule data."""
import threading
from bot.sqlite_storage import StorageError
from bot.deletion_ledger import DeletionLedger, owner_hash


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
                state = db.execute('SELECT log_id,last_event FROM privacy_state WHERE singleton=1').fetchone() if has_state else None
                if has_state and state is None:
                    raise StorageError('Deletion history state is incomplete')
            self.ledger.initialize(expected_state=tuple(state) if state else None)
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

    def add_lesson(self, user_id, data, operation_id, clock=None):
        with self.lock:
            self._apply_deletions()
            return self.repository.add_lesson(user_id, data, operation_id, clock=clock)

    def get_lesson(self, user_id, lesson_id):
        with self.lock:
            self._apply_deletions()
            return self.repository.get_lesson(user_id, lesson_id)

    def lesson_page(self, user_id, page=0, page_size=5):
        with self.lock:
            self._apply_deletions()
            return self.repository.lesson_page(user_id, page, page_size)

    def edit_lesson(self, user_id, original, field, value, operation_id, approved_conflicts=()):
        with self.lock:
            self._apply_deletions()
            return self.repository.edit_lesson(user_id, original, field, value, operation_id, approved_conflicts)

    def cancel_lesson(self, user_id, lesson_id):
        with self.lock:
            self._apply_deletions()
            return self.repository.cancel_lesson(user_id, lesson_id)

    def move_lesson(self, user_id, original, new_date, new_time, operation_id,
                    approved_conflicts=(), clock=None):
        with self.lock:
            self._apply_deletions()
            return self.repository.move_lesson(user_id, original, new_date, new_time,
                                               operation_id, approved_conflicts, clock)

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
