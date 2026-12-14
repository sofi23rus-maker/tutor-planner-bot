"""Pure input parsers; no Telegram, configuration or database access."""
from datetime import datetime


def parse_date(text, current_year):
    value = text.strip()
    if value.count('.') == 1:
        value = f'{value}.{current_year}'
    return datetime.strptime(value, '%d.%m.%Y').date()


def parse_time(text):
    value = text.strip().replace('.', ':')
    if value.isdigit():
        value += ':00'
    return datetime.strptime(value, '%H:%M').time()


class StartInPast(ValueError):
    """The lesson must start in the future."""


def require_future(data, now):
    start = datetime.fromisoformat(f"{data['date']}T{data['time']}")
    if start <= now:
        raise StartInPast()
    return start
