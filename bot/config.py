"""Paths and explicit runtime configuration. Import does not read .env."""
import os
from pathlib import Path
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DATABASE = PROJECT_ROOT / 'project_materials' / 'data' / 'lessons.sqlite3'
BACKUPS = DATABASE.parent / 'backups'
DELETION_LOG = DATABASE.parent / 'deletions.sqlite3'


def load_token():
    load_dotenv(dotenv_path=PROJECT_ROOT / '.env')
    return os.getenv('BOT_TOKEN')
