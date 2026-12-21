"""Durations in the French texts coachbox emits (``/health``, notifications): they follow the
settings instead of repeating their defaults."""


def more_than(seconds: float) -> str:
    """« plus de <duration> » in the largest unit that divides it: 3600 -> « plus d'une
    heure », 300 -> « plus de 5 minutes », 90 -> « plus de 90 secondes »."""
    size, unit = next(
        ((size, unit) for size, unit in ((3600, "heure"), (60, "minute")) if seconds % size == 0),
        (1, "seconde"),
    )
    count = seconds / size
    if count == 1:
        return f"plus d'une {unit}"
    return f"plus de {count:g} {unit}s"
