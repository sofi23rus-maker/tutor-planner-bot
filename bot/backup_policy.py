"""Bounded retention for snapshots created by this application only."""
import re
from datetime import datetime, timedelta
from pathlib import Path
from bot.sqlite_storage import StorageError

BACKUP_RETENTION_DAYS = 30
SNAPSHOT_NAME = re.compile(r'lessons-(\d{8}-\d{6})-[0-9a-f]{32}\.sqlite3\Z')
EXPIRABLE_NAME = re.compile(r'lessons-(\d{8}-\d{6})-[0-9a-f]{32}\.(?:sqlite3|tmp)(?:-journal|-wal|-shm)?\Z')


def cleanup_backups(directory, retention_days=BACKUP_RETENTION_DAYS, now=None, exclude=()):
    """Remove expired recognized snapshots and orphan temporary files.

    Creation time is encoded in the application's filename, not inferred from
    lesson dates. Do not follow links or remove unrelated files or subdirectories.
    """
    if type(retention_days) is not int or retention_days < 1:
        raise ValueError('Invalid retention period')
    directory = Path(directory).resolve()
    excluded = {Path(path).resolve() for path in exclude}
    cutoff = (now or datetime.now()) - timedelta(days=retention_days)
    removed = 0
    failures = 0
    try:
        if not directory.exists():
            return 0
        for candidate in directory.iterdir():
            match = EXPIRABLE_NAME.fullmatch(candidate.name)
            if not match or candidate.is_symlink() or not candidate.is_file():
                continue
            if candidate.resolve().parent != directory or candidate.resolve() in excluded:
                continue
            try:
                timestamp = datetime.strptime(match.group(1), '%Y%m%d-%H%M%S')
            except ValueError:
                continue
            if timestamp < cutoff:
                try:
                    candidate.unlink()
                    removed += 1
                except OSError:
                    failures += 1
    except OSError as exc:
        raise StorageError('Backup cleanup failed') from exc
    if failures:
        raise StorageError('Some expired backup files could not be removed')
    return removed


def maintain_backups(repository, directory, retention_days=BACKUP_RETENTION_DAYS, now=None):
    """Attempt a snapshot, but do not suspend expiration when snapshot creation fails."""
    if type(retention_days) is not int or retention_days < 1:
        raise ValueError('Invalid retention period')
    created = None
    try:
        created = repository.backup(Path(directory).resolve())
    finally:
        removed = cleanup_backups(directory, retention_days, now,
                                  exclude=(created,) if created is not None else ())
    return created, removed
