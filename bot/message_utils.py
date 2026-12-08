"""Pack plain text blocks for Telegram, including long entries and emoji."""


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
