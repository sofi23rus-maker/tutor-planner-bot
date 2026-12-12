from decimal import Decimal, InvalidOperation


def parse_duration(text):
    text = text.lower().strip().replace(",", ".")
    text = " ".join(text.split())

    word_variants = {
        "час": "1 час",
        "один час": "1 час",
        "полчаса": "30 минут",
        "полтора часа": "1.5 часа",
    }

    text = word_variants.get(text, text)
    parts = text.split()

    minute_units = ("мин", "минута", "минуты", "минут")
    hour_units = ("ч", "час", "часа", "часов")

    if len(parts) == 1:
        number = parts[0]
        unit = "мин"

    elif len(parts) == 2:
        number, unit = parts

    elif len(parts) == 4:
        hours_text, hours_unit, minutes_text, minutes_unit = parts

        if hours_unit not in hour_units:
            return None

        if minutes_unit not in minute_units:
            return None

        try:
            hours = Decimal(hours_text)
            extra_minutes = Decimal(minutes_text)
        except InvalidOperation:
            return None

        if not hours.is_finite() or not extra_minutes.is_finite():
            return None

        if hours < 0 or hours > 24:
            return None

        if extra_minutes < 0 or extra_minutes >= 60:
            return None

        if hours != hours.to_integral_value():
            return None

        if extra_minutes != extra_minutes.to_integral_value():
            return None

        number = hours * 60 + extra_minutes
        unit = "мин"

    else:
        return None

    try:
        value = Decimal(number)
    except InvalidOperation:
        return None

    if not value.is_finite() or value <= 0 or value > 1440:
        return None

    if unit in minute_units:
        minutes = value
    elif unit in hour_units:
        minutes = value * 60
    else:
        return None

    if minutes > 1440 or minutes != minutes.to_integral_value():
        return None

    return int(minutes)


if __name__ == "__main__":
    examples = [
        ("40 минут", 40),
        ("1.5 часа", 90),
        ("1,5 часа", 90),
        ("60", 60),
        ("60 минут", 60),
        ("час", 60),
        ("один час", 60),
        ("полчаса", 30),
        ("полтора часа", 90),
        ("2 часа 45 минут", 165),
        ("1 ч 30 мин", 90),
        ("1 час 0 минут", 60),
        ("  ОДИН   ЧАС  ", 60),
        ("0 минут", None),
        ("два часа", None),
        ("1 час 75 минут", None),
        ("1.5 часа 30 минут", None),
        ("25 часов", None),
    ]

    failures = 0
    for example, expected in examples:
        result = parse_duration(example)
        if result != expected:
            failures += 1
        status = "OK" if result == expected else "ОШИБКА"

        print(
            f"{status}: {example!r} -> {result} "
            f"(ожидалось: {expected})"
        )
    raise SystemExit(1 if failures else 0)
