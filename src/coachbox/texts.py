"""The texts coachbox emits for the person: the problems (notified, in the MCP tools' results),
``/health``, the MCP tools' refusals and the sessions' text in Tempo, in ``COACHBOX_LANGUAGE``,
with their distances and paces in ``COACHBOX_DISTANCE_UNIT``. Both are set once at startup
(``use``), before any text is written.

Inside, a distance stays in meters and a pace in seconds per km: the unit is applied only
here and to the runs ``coach_sessions`` shows. Garmin takes the sessions as they are. What
models read (Claude's instruction, the schemas, the MCP tools' descriptions) is not
translated: a model reads any language."""

from dataclasses import dataclass
from typing import Literal

Language = Literal["fr", "en"]
Unit = Literal["km", "mi"]
MILE = 1609.344
"""Meters."""

LANGUAGE: Language = "fr"
UNIT: Unit = "km"


def use(language: Language, unit: Unit) -> None:
    """Set the language and distance unit of every text, once, at startup."""
    global LANGUAGE, UNIT  # one setting of the process: never changed after startup
    LANGUAGE, UNIT = language, unit


@dataclass(frozen=True)
class Text:
    """A text in each language, its fields in ``str.format`` syntax (a date may carry its
    format: ``{day:%d/%m}``)."""

    fr: str
    en: str

    def __call__(self, **fields: object) -> str:
        return (self.en if LANGUAGE == "en" else self.fr).format(**fields)


def more_than(seconds: float) -> str:
    """« plus de <duration> » in the largest unit that divides it: 3600 -> « plus d'une
    heure », 300 -> « plus de 5 minutes », 90 -> « plus de 90 secondes »; in English « more
    than one hour »… The durations follow the settings instead of repeating their defaults."""
    size, unit = next(
        ((size, unit) for size, unit in _DURATIONS if seconds % size == 0), _DURATIONS[-1]
    )
    count = seconds / size
    if count == 1:
        return MORE_THAN_ONE(unit=unit())
    return MORE_THAN(count=f"{count:g}", unit=unit())


def pace(seconds_per_km: int) -> str:
    """``m:ss`` per unit: 270 -> ``4:30`` (per km), ``7:15`` (per mile)."""
    seconds = seconds_per_km if UNIT == "km" else round(seconds_per_km * MILE / 1000)
    return f"{seconds // 60}:{seconds % 60:02d}"


def distance(meters: int) -> str:
    """In meters, except whole kilometers from 2 km (``1000 m``, ``5 km``); with miles, from
    a mile, to the hundredth (``1 mi``, ``3.11 mi``): track distances stay in meters."""
    if UNIT == "km":
        whole = meters > 1000 and meters % 1000 == 0
        return f"{meters // 1000} km" if whole else f"{meters} m"
    miles = round(meters / MILE, 2)
    return f"{miles:g} mi" if miles >= 1 else f"{meters} m"


def from_km(km: float) -> float:
    """A distance in kilometers in the unit, to the hundredth."""
    return km if UNIT == "km" else round(km * 1000 / MILE, 2)


# Durations (``more_than``).
_DURATIONS = (
    (3600, Text(fr="heure", en="hour")),
    (60, Text(fr="minute", en="minute")),
    (1, Text(fr="seconde", en="second")),
)
MORE_THAN_ONE = Text(fr="plus d'une {unit}", en="more than one {unit}")
MORE_THAN = Text(fr="plus de {count} {unit}s", en="more than {count} {unit}s")

# A session in Tempo (``coachbox.session.text``).
STEPS = {
    "warmup": Text(fr="Échauffement", en="Warm-up"),
    "interval": Text(fr="Effort", en="Interval"),
    "recovery": Text(fr="Récupération", en="Recovery"),
    "rest": Text(fr="Repos", en="Rest"),
    "cooldown": Text(fr="Retour au calme", en="Cool-down"),
    "other": Text(fr="Autre", en="Other"),
}
LAP = Text(fr="jusqu'au bouton Lap", en="until the lap button")
AT = Text(fr="à {target}", en="at {target}")
THEN = Text(fr=" ; ", en="; ")
"""Between the steps of a repeated block."""

# Problems (notified, and in the MCP tools' results) and the MCP tools' refusals.
MAIL = Text(
    fr="E-mail du coach du {sent:%d/%m} « {subject} »",
    en='Coach\'s e-mail of {sent:%d %b} "{subject}"',
)
SESSION = Text(
    fr="Séance du coach « {title} » ({day:%d/%m})", en='Coach\'s session "{title}" ({day:%d %b})'
)
SESSION_OF_WEEK = Text(
    fr="Séance du coach « {title} » (semaine du {day:%d/%m})",
    en='Coach\'s session "{title}" (week of {day:%d %b})',
)
UNREAD = Text(
    fr="{mail} : Claude n'a pas pu le lire. Il sera relu à la prochaine passe (tant qu'il a moins "
    "de {days} jours) ; les e-mails suivants attendent.",
    en="{mail}: Claude could not read it. It is read again at the next pass (while it is less "
    "than {days} days old); the following e-mails wait.",
)
UNCLEAR = Text(
    fr="{mail} : la séance « {title} » n'a pas de jour clair ; elle n'est pas envoyée au planning.",
    en='{mail}: the session "{title}" has no clear day; it is not sent to the planner.',
)
REFUSED = Text(
    fr="{session} : le planning l'a refusée ({reason}).",
    en="{session}: the planner refused it ({reason}).",
)
REFUSED_CHANGE = Text(
    fr="{session} : le planning a refusé sa modification ({reason}) ; il garde la version d'avant.",
    en="{session}: the planner refused its change ({reason}); it keeps the former version.",
)
REFUSED_REMOVAL = Text(
    fr="Séance du coach « {title} » : le planning a refusé de la retirer ({reason}).",
    en='Coach\'s session "{title}": the planner refused to remove it ({reason}).',
)
TEMPO_LATER = Text(
    fr="Le planning est injoignable ({reason}) : la séance part à la prochaine passe.",
    en="The planner is unreachable ({reason}): the session goes at the next pass.",
)
PAST = Text(
    fr="Le jour de cette séance est passé : elle n'irait pas au planning.",
    en="This session's day is past: it would never reach the planner.",
)
PAST_KEPT = Text(
    fr="Le jour de cette séance est passé : elle reste dans l'historique du planning.",
    en="This session's day is past: it stays in the planner's history.",
)
UNKNOWN = Text(fr="Séance inconnue : {ref}.", en="Unknown session: {ref}.")
SAID = Text(
    fr="Séance dite en conversation : un e-mail du coach ne peut ni la remplacer ni la supprimer.",
    en="Session said in conversation: a coach's e-mail can neither replace nor delete it.",
)
EARLIER_WEEK = Text(
    fr="Séance d'une semaine antérieure à celle de l'e-mail : un e-mail du coach ne peut ni la "
    "remplacer ni la supprimer.",
    en="Session of a week before the e-mail's: a coach's e-mail can neither replace nor delete it.",
)
GARMIN_SETUP = Text(
    fr="L'intégration Garmin Connect de Home Assistant demande une action (compte à reconnecter, "
    "ou intégration non configurée ou non chargée) : Paramètres > Appareils et services > "
    "Garmin Connect. Les séances partent ensuite vers Garmin à la passe suivante.",
    en="Home Assistant's Garmin Connect integration needs an action (account to reconnect, or "
    "integration not set up or not loaded): Settings > Devices & services > Garmin Connect. "
    "The sessions then go to Garmin at the next pass.",
)

# /health: the last pass (``problem``) and Garmin (``garmin.error``).
PASS_FAILED = Text(fr="La passe a échoué ({error}).", en="The pass failed ({error}).")
NO_PASS = Text(fr="Aucune passe terminée depuis {duration}.", en="No pass finished for {duration}.")
CLAUDE_FAILED = Text(
    fr="Claude n'a pas pu lire un e-mail du coach : {reason}.",
    en="Claude could not read a coach's e-mail: {reason}.",
)
TEMPO_UNREACHABLE = Text(
    fr="Le planning est injoignable ({reason}).", en="The planner is unreachable ({reason})."
)
HA_UNAVAILABLE = Text(
    fr="Appel à Home Assistant impossible ({reason}) : nouvel essai à la prochaine passe.",
    en="Home Assistant could not be called ({reason}): tried again at the next pass.",
)
GARMIN_REMOVAL_FAILED = Text(
    fr="Retrait d'une séance de Garmin impossible ({reason}) : nouvel essai à la prochaine "
    "passe ; la séance est dans le journal.",
    en="A session could not be removed from Garmin ({reason}): tried again at the next pass; "
    "the session is in the log.",
)
GARMIN_SENDING_FAILED = Text(
    fr="Envoi d'une séance à Garmin impossible ({reason}) : nouvel essai à la prochaine passe ; "
    "la séance est dans le journal.",
    en="A session could not be sent to Garmin ({reason}): tried again at the next pass; the "
    "session is in the log.",
)

# Why Claude gave no answer (``CLAUDE_FAILED``).
CLAUDE_KEY = Text(fr="accès à l'API Claude refusé (clé)", en="Claude API access refused (key)")
CLAUDE_CREDIT = Text(
    fr="crédit ou plafond de l'API Claude épuisé", en="Claude API credit or spend limit used up"
)
CLAUDE_RATE = Text(fr="limite de l'API Claude atteinte", en="Claude API rate limit reached")
CLAUDE_ERROR = Text(fr="erreur de l'API Claude {status}", en="Claude API error {status}")
CLAUDE_UNREACHABLE = Text(fr="API Claude injoignable", en="Claude API unreachable")
CLAUDE_TOO_LONG = Text(fr="lecture de {duration}", en="reading for {duration}")
CLAUDE_OFF_SCHEMA = Text(fr="réponse hors du schéma", en="answer outside the schema")
CLAUDE_REFUSAL = Text(fr="refus de Claude", en="Claude refused")
CLAUDE_CUT = Text(fr="réponse coupée", en="answer cut short")
CLAUDE_NO_ANSWER = Text(fr="aucune réponse finale", en="no final answer")
