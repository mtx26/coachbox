import pytest

from coachbox.french import more_than


@pytest.mark.parametrize(
    ("seconds", "words"),
    [
        (3600, "plus d'une heure"),  # /health with passes every 30 minutes
        (7200, "plus de 2 heures"),
        (300, "plus de 5 minutes"),  # an e-mail read by Claude for too long
        (60, "plus d'une minute"),
        (5400, "plus de 90 minutes"),
        (90, "plus de 90 secondes"),
        (1, "plus d'une seconde"),
        (0.5, "plus de 0.5 secondes"),
    ],
)
def test_a_duration_in_the_largest_unit_that_divides_it(seconds: float, words: str) -> None:
    assert more_than(seconds) == words
