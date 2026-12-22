import pytest

from coachbox import texts


@pytest.fixture
def english_miles(monkeypatch: pytest.MonkeyPatch) -> None:
    """``COACHBOX_LANGUAGE=en`` and ``COACHBOX_DISTANCE_UNIT=mi`` (``texts.use``)."""
    monkeypatch.setattr(texts, "LANGUAGE", "en")
    monkeypatch.setattr(texts, "UNIT", "mi")
