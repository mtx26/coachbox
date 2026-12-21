# Sessions

The Pydantic schema `coachbox/session.py` is the source of truth of a session, for Tempo and for
Garmin. The MCP tools take it as it is ([MCP server](mcp.md)).

## Fields

| Field | Content |
|---|---|
| `kind` | `training`, or `race` for a competition. |
| `title` | Short title, in the coach's words. |
| `day` | Its date; `null` only when just its week is known. |
| `week` | Without `day`: a date of the week it is planned for, else `null`. A race needs its day. |
| `start_time` | `HH:MM`, or `null`. |
| `duration_minutes` | The stated total duration, or `null`. |
| `blocks` | The session in order, empty when unknown (below). |
| `notes` | The content in words (the coach's own, verbatim), or empty. |

Each block is repeated `repeat` times (1: once) with its `steps`. A step has:

| Field | Content |
|---|---|
| `type` | `warmup`, `interval`, `recovery`, `rest`, `cooldown` or `other`. |
| `seconds` | Ends after this time, or `null`. |
| `meters` | Ends after this distance, or `null`. Both `null`: ends at the Lap button. |
| `pace` | Target pace, `fastest` and `slowest` in seconds per km, or `null`. |
| `heart_rate` | Target heart rate, `low` and `high` in beats per minute, or `null`. |
| `description` | What the step adds in words, or empty. |

The steps follow the workout models of
[python-garminconnect](https://github.com/cyberjunky/python-garminconnect) 0.3.22, so that the
[Garmin workout](garmin.md#workout) is a mapping: a repeated block is a `RepeatGroup`, a step an
`ExecutableStep` (Garmin's step types and end conditions), the pace a `PaceTarget`, the heart
rate a `CustomHeartRateTarget`. One level of repetition only.

## Duration

The stated duration, else the sum of the steps of each block times `repeat`, a distance counted
at its slowest pace, rounded up to the minute. A step without a known duration (a distance
without pace, the Lap button), or a session without steps: the duration is unknown.

## Readable text

Tempo receives the steps as text, one line per step, a repeated block on one line, then the
notes. For example:

```text
Échauffement 15 min
6 x (Effort 1000 m à 3:45-3:55/km ; Récupération 2 min (trot))
Retour au calme 10 min à 130-145 bpm

Sur piste.
```

## Strict tool use

The schema fits the strict tools of the Claude API (`strict: true`, those the e-mail pass gives
Claude): closed objects (`additionalProperties: false`), no recursive schema, no numeric or
length bound in the schema (Pydantic checks them afterwards), every field required (`null` or
empty when unknown). The tools and the report (`Report`) together stay under the limits of one
request (24 optional parameters, 16 unions). A test checks it.
