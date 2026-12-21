# Tempo

coachbox sends each session to Tempo by its API (`POST /v1/operations/create_event` and
`delete_event`, bearer token), with the source `coach` and a stable external id: the one
`save_session` gave the session (12 hexadecimal characters), or `<Message-ID>#<number of the
session in the e-mail>` for a session read by coachbox 0.5. Tempo keeps the planning rules;
coachbox only chooses what to send.

## The element

- `notes`: the steps as [readable text](sessions.md#readable-text), then the content.
- The duration: the stated one, else the one [computed from the steps](sessions.md#duration).

Then, by case:

- **With its day, its time and a duration**, training or race: a **fixed** activity at that
  time for that duration (`scheduling: fixed`, `start`, `duration_minutes`). Tempo never moves
  it, and it closes its day to flexible trainings (owner's rule of 21/12, #7).
- **Another training:** a flexible activity in its week (Monday to the next Monday). Its day is
  the suggested day `suggested_day` and its time the suggested time `suggested_time`
  (preferences). The duration `duration_minutes` if known; otherwise Tempo keeps the training
  « to confirm » (it refuses a fixed training without duration). The order `after`: the
  sessions of the same week on earlier days that Tempo already has.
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

Only what changed is sent. Tempo unavailable: the rest waits for the next pass, without reading
the e-mail again. A refusal (422) is logged with the reason Tempo gives and not sent again until
the session changes. A session whose day (or, without day, week) is past is not sent. A session
without day nor week, or a race without day, is not saved.
