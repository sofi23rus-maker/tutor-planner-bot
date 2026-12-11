"""Pack plain text blocks for Telegram, including long entries and emoji."""
from datetime import datetime, timedelta


def lesson_time_label(lesson, include_date=False):
    """Show actual dates on both ends when a lesson crosses midnight."""
    start = datetime.fromisoformat(f"{lesson['date']}T{lesson['time']}")
    end = start + timedelta(minutes=lesson['duration'])
    if start.date() != end.date():
        return f"{start:%d.%m.%Y %H:%M} — {end:%d.%m.%Y %H:%M}"
    if include_date:
        return f"{start:%d.%m.%Y} · {start:%H:%M}"
    return start.strftime('%H:%M')


def schedule_messages(blocks):
    """Pack entries, keeping each message within 4000 UTF-16 code units."""
    current = ""
    for block in blocks:
        candidate = current + ("\n\n" if current else "") + block
        if len(candidate.encode("utf-16-le")) // 2 <= 4000:
            current = candidate
            continue
        if current:
            yield current
        current = ""
        units = 0
        for char in block:
            width = 2 if ord(char) > 0xFFFF else 1
            if units + width > 4000:
                yield current
                current = ""
                units = 0
            current += char
            units += width
    if current:
        yield current
