# Tempo

coachbox sends each session to Tempo by its API (`POST /v1/operations/create_event` and
`delete_event`, bearer token), and reads where Tempo placed them (`list_activities`), with the
source `coach` and a stable external id: the one `save_session` gave the session (12
hexadecimal characters: [how it is chosen](how-it-works.md#session-ids)), or `<Message-ID>#<number of the session in the e-mail>` for a session
read by coachbox 0.5. Tempo keeps the planning rules; coachbox only chooses what to send.

## The element

- `notes`: the steps as [readable text](sessions.md#readable-text), then the content.
- The duration: the stated one, else the one [computed from the steps](sessions.md#duration).

Then, by case:

- **With its day, its time and a duration**, training or race: a **fixed** activity at that
  time for that duration (`scheduling: fixed`, `start`, `duration_minutes`). Tempo never moves
  it, and it closes its day to flexible trainings (owner's rule of 21/12, #7).
- **Another training:** a flexible activity. Its window depends on `COACHBOX_COACH_DAYS`
  ([Configuration](configuration.md#environment-variables)):
  - `flexible` (the default): its week (Monday to the next Monday). Its day is a preference:
    Tempo may place it on another day of the week.
  - `fixed`: its day (0:00 to 0:00 the next day). Tempo chooses only its time. Tempo places at
    most one training a day: a second training on the same day, or on the day of a fixed one,
    cannot be placed.

  Its day goes as the suggested day `suggested_day` and its time, if any, as the suggested time
  `suggested_time`, a preference in both modes. The duration `duration_minutes` if known;
  otherwise Tempo keeps the training « to confirm » (it refuses a fixed training without
  duration). The order `after`: the sessions of the same week on earlier days that Tempo
  already has.
- **A training without its day but with its week:** flexible in that week, without suggested
  day nor time (Tempo takes a suggested time only with a day), and without `after`.
- **A race without its time or its duration:** sent on the window of its day (`window_start` at
  0:00, `window_end` at 0:00 the next day), without `start` nor `duration_minutes` (the time or
  duration known stays in the content). Tempo keeps it « to confirm » on that day and tells the
  user.

Times are local to Tempo, without offset: Tempo reads them in its time zone.

## Changes

- A correction sends the same external id again: Tempo updates it in place.
- A cancellation sends `delete_event`.
- Tempo never overwrites an element the user locked, changed, finished or cancelled: it makes a
  proposal instead, and coachbox has nothing more to handle.

Only what changed is sent; a new `COACHBOX_COACH_DAYS` changes the window of the trainings
still to come, a new `COACHBOX_LANGUAGE` or `COACHBOX_DISTANCE_UNIT` their notes: they are sent
again at the next pass. Tempo unavailable: the rest waits for the next
pass, without reading the e-mail again. A refusal (422) is logged with the reason Tempo gives
and not sent again until the session changes. A session whose day (or, without day, week) is
past is not sent. A session without day nor week, or a race without day, is not saved.

## Where Tempo placed a session

For [Garmin](garmin.md#the-day-sent-to-garmin), each pass reads where Tempo placed the
sessions, in one call:

```http
POST /v1/operations/list_activities
{"source": "coach", "include_inactive": true}
```

coachbox reads `result.activities`. For each activity of the source `coach`: its `external_id`,
then the day of its `planned_start` (a fixed one: its own start), else of the `start` of its
first session in `sessions` (done or missed: no longer planned). Times with an offset are read
in `COACHBOX_TIMEZONE`; without one, as Tempo's local time. An activity without either is not
placed yet.

This needs [Tempo#42](https://github.com/mtx26/Tempo/issues/42): until then, Tempo refuses the
`source` (422) and coachbox sends Garmin the sessions' own days
([Garmin](garmin.md#the-day-sent-to-garmin)).
