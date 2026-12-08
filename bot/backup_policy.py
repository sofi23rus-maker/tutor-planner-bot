"""Bounded retention for snapshots created by this application only."""
import re
from datetime import datetime, timedelta
from pathlib import Path
from bot.sqlite_storage import StorageError

BACKUP_RETENTION_DAYS = 30
SNAPSHOT_NAME = re.compile(r'lessons-(\d{8}-\d{6})-[0-9a-f]{32}\.sqlite3\Z')


def maintain_backups(repository, directory, retention_days=BACKUP_RETENTION_DAYS, now=None):
    """Verify a new snapshot before removing expired, recognized local snapshots.

    Creation time is encoded in the application's filename, not inferred from
    lesson dates. Do not follow links or remove unrelated files or subdirectories.
    """
    if type(retention_days) is not int or retention_days < 1:
        raise ValueError('Invalid retention period')
    directory = Path(directory).resolve()
    created = repository.backup(directory)
    cutoff = (now or datetime.now()) - timedelta(days=retention_days)
    removed = 0
    try:
        for candidate in directory.iterdir():
            match = SNAPSHOT_NAME.fullmatch(candidate.name)
            if not match or candidate.is_symlink() or not candidate.is_file():
                continue
            if candidate.resolve().parent != directory or candidate.resolve() == Path(created).resolve():
                continue
            try:
                timestamp = datetime.strptime(match.group(1), '%Y%m%d-%H%M%S')
            except ValueError:
                continue
            if timestamp < cutoff:
                candidate.unlink()
                removed += 1
    except OSError as exc:
        raise StorageError('Backup cleanup failed; new snapshot was created') from exc
    return created, removed
