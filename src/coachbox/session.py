"""A structured running session: what the MCP tools save (Lia, claude.ai, the e-mail pass), what
Tempo receives as readable text, and the Garmin workout (``coachbox.garmin``).

The steps follow the workout models of python-garminconnect 0.3.22 (``garminconnect.workout``),
so that the Garmin conversion stays a mapping: a block repeated once is its steps
(``ExecutableStep``), more is a ``RepeatGroup`` (``numberOfIterations``); a step's ``type`` is
Garmin's ``stepTypeKey``; it ends after ``seconds`` (``time``), ``meters`` (``distance``) or at
the lap button (``lap.button``); its pace (``PaceTarget``, m/s from ``pace_to_mps``) and heart
rate (``CustomHeartRateTarget``) are its targets, its description Garmin's.

The schema fits strict tool use of the Claude API: no recursion (one level of repetition), no
numeric or length constraint in the schema (checked here after validation), every field
required (``null`` or empty when unknown).
"""

import math
from datetime import date, time
from typing import Annotated, Literal, Self

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator


def _positive(value: int) -> int:
    if value <= 0:
        raise ValueError("must be positive")
    return value


Positive = Annotated[int, AfterValidator(_positive)]


class Pace(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fastest: Positive = Field(description="Fastest pace, in seconds per km (4:30/km -> 270)")
    slowest: Positive = Field(description="Slowest pace, in seconds per km; one pace: the same")

    @model_validator(mode="after")
    def _range(self) -> Self:
        if self.fastest > self.slowest:
            raise ValueError("the fastest pace is at most the slowest (seconds per km)")
        return self


class HeartRate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    low: Positive = Field(description="Lowest heart rate, in beats per minute")
    high: Positive = Field(description="Highest heart rate, in beats per minute")

    @model_validator(mode="after")
    def _range(self) -> Self:
        if self.low > self.high:
            raise ValueError("the low heart rate is at most the high one")
        return self


class Step(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["warmup", "interval", "recovery", "rest", "cooldown", "other"] = Field(
        description="warmup (échauffement), interval (effort), recovery (récupération), rest "
        "(repos), cooldown (retour au calme), other"
    )
    seconds: Positive | None = Field(description="Ends after this time, else null")
    meters: Positive | None = Field(
        description="Ends after this distance, else null; with seconds null too: ends at the "
        "lap button"
    )
    pace: Pace | None = Field(description="Target pace, else null")
    heart_rate: HeartRate | None = Field(description="Target heart rate, else null")
    description: str = Field(description="What the step adds in words, else empty")

    @model_validator(mode="after")
    def _one_end(self) -> Self:
        if self.seconds is not None and self.meters is not None:
            raise ValueError("a step ends after a time or a distance, not both")
        return self


def _steps(steps: list[Step]) -> list[Step]:
    if not steps:
        raise ValueError("a block has at least one step")
    return steps


class Block(BaseModel):
    model_config = ConfigDict(extra="forbid")

    repeat: Positive = Field(description="How many times its steps follow each other (1: once)")
    steps: Annotated[list[Step], AfterValidator(_steps)] = Field(
        description="Its steps, in order (6 x (1000 m, 2 min recovery): repeat 6, two steps)"
    )


class Session(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["training", "race"] = Field(description="race: a competition")
    title: str = Field(description="Short title, e.g. Fractionné")
    day: date | None = Field(description="Its day; null only when just its week is known")
    week: date | None = Field(
        description="When day is null: a date of the week it is planned for, else null"
    )
    start_time: time | None = Field(
        description="Its time (HH:MM), else null. With its day and a duration (stated or from "
        "its steps), it is fixed in the planning at that time; otherwise the planning places it "
        "on its day, or in its week preferably on its day, as coachbox is set"
    )
    duration_minutes: Positive | None = Field(
        description="Total duration in minutes when stated, else null (computed from the steps)"
    )
    blocks: list[Block] = Field(
        description="Its structure in order: warm-up, blocks, cool-down; empty when unknown"
    )
    notes: str = Field(description="Content in words (the coach's own, verbatim), else empty")

    @model_validator(mode="after")
    def _when(self) -> Self:
        if self.day is None and (self.week is None or self.kind == "race"):
            raise ValueError("a session needs its day (a training: its day or its week)")
        return self


def _seconds(step: Step) -> float | None:
    """How long the step lasts: its time, else its distance at its slowest pace."""
    if step.seconds is not None:
        return step.seconds
    if step.meters is not None and step.pace is not None:
        return step.meters * step.pace.slowest / 1000
    return None


def minutes(session: Session) -> int | None:
    """Its total duration: the stated one, else the sum of its steps rounded up to the minute (a
    distance at its slowest pace: the planning keeps enough time). None without steps or when a
    step has no known duration (a distance without pace, the lap button)."""
    if session.duration_minutes is not None:
        return session.duration_minutes
    total = 0.0
    for block in session.blocks:
        for step in block.steps:
            if (seconds := _seconds(step)) is None:
                return None
            total += block.repeat * seconds
    return math.ceil(total / 60) or None


LABELS = {
    "warmup": "Échauffement",
    "interval": "Effort",
    "recovery": "Récupération",
    "rest": "Repos",
    "cooldown": "Retour au calme",
    "other": "Autre",
}


def _clock(seconds: int) -> str:
    hours, rest = divmod(seconds, 3600)
    parts = [f"{hours} h"] if hours else []
    parts += [f"{rest // 60} min"] if rest // 60 else []
    return " ".join(parts + ([f"{rest % 60} s"] if rest % 60 else []))


def _range(low: str, high: str, unit: str) -> str:
    return f"à {low}{unit}" if low == high else f"à {low}-{high}{unit}"


def _step(step: Step) -> str:
    if step.seconds is not None:
        end = _clock(step.seconds)
    elif step.meters is not None:
        whole = step.meters > 1000 and step.meters % 1000 == 0  # 1000 m, but 5 km
        end = f"{step.meters // 1000} km" if whole else f"{step.meters} m"
    else:
        end = "jusqu'au bouton Lap"
    parts = [LABELS[step.type], end]
    if step.pace is not None:
        fastest, slowest = (
            f"{s // 60}:{s % 60:02d}" for s in (step.pace.fastest, step.pace.slowest)
        )
        parts.append(_range(fastest, slowest, "/km"))
    if step.heart_rate is not None:
        parts.append(_range(str(step.heart_rate.low), str(step.heart_rate.high), " bpm"))
    line = " ".join(parts)
    return f"{line} ({step.description})" if step.description else line


def text(session: Session) -> str:
    """The session as the planning shows it (French): one line per step, a repeated block on one
    line (``6 x (…)``), then its notes."""
    lines: list[str] = []
    for block in session.blocks:
        steps = [_step(step) for step in block.steps]
        lines += steps if block.repeat == 1 else [f"{block.repeat} x ({' ; '.join(steps)})"]
    return "\n\n".join(part for part in ("\n".join(lines), session.notes) if part)
