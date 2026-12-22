# Data model

coachbox keeps one JSON file, `COACHBOX_STATE_FILE` (`/state/state.json` in the `/state`
volume): the Pydantic model `service.State` and the models it holds. It is written whole to
`state.tmp`, then renamed, after each answer of Claude's tools, Tempo, Garmin or Home Assistant,
so a stop never leaves half a file. What each key means: [How it works](../how-it-works.md#state).

## State file

The keys of the dictionaries are drawn as `{PK}` attributes. One session id is the key of
`sessions`, `sent`, `garmin` and `runs`; what Tempo, Garmin or the runs have of a session
outlives it until the next sending to Tempo, Garmin sync or linking of the runs removes it,
hence the `0..1` on the session's side and no foreign key. The session's fields are described in
[Sessions](../sessions.md).

```mermaid
classDiagram
    direction TB
    class State {
        read: list~str~
        said: set~str~
        problems: dict~str, str~
        notified: dict~str, str~
        load(path)$ State
        save(path)
    }
    class Session {
        id: str #123;PK#125;
        kind: training or race
        title: str
        day: date or None
        week: date or None
        start_time: time or None
        duration_minutes: int or None
        notes: str
    }
    class Block {
        repeat: int
    }
    class Step {
        type: warmup, interval, recovery, rest, cooldown or other
        seconds: int or None
        meters: int or None
        description: str
    }
    class Pace {
        fastest: int
        slowest: int
    }
    class HeartRate {
        low: int
        high: int
    }
    class Sent {
        session id: str #123;PK#125;
        element: dict
        known: bool
    }
    class Scheduled {
        session id: str #123;PK#125;
        workout_id: int
        workout: dict
        schedule_id: int or None
        day: date or None
    }
    class Run {
        session id: str #123;PK#125;
        id: int #123;unique#125;
        start: datetime
        minutes: int
        km: float or None
    }
    State "1" *-- "0..*" Session : sessions
    State "1" *-- "0..*" Sent : sent
    State "1" *-- "0..*" Scheduled : garmin
    State "1" *-- "0..*" Run : runs
    Sent "0..1" -- "0..1" Session : same id
    Scheduled "0..1" -- "0..1" Session : same id
    Run "0..1" -- "0..1" Session : same id
    Session "1" *-- "0..*" Block : blocks
    Block "1" *-- "1..*" Step : steps
    Step "1" *-- "0..1" Pace : pace
    Step "1" *-- "0..1" HeartRate : heart_rate
    note for State "said: ids of sessions said in conversation, a subset of sessions<br>problems: by Message-ID, Message-ID and number,<br>session id, or garmin<br>runs: an id maps to null when its day passed without a run"
```

`read` holds Message-IDs, each once. `Run.id` is Garmin's activity id: a run is linked to one
session at most.

## Writers and readers

| Key | Written by | Read by |
|---|---|---|
| `read` | `service.run_once` | `service.run_once`, `check_mail` |
| `sessions`, `said` | `service.save`, `service.delete` (the MCP tools, in a pass or a conversation); `service.run_once` puts the sessions back after an undone e-mail | `service.deliver`, `garmin.Sync`, `runs.link`, `coach_sessions` |
| `sent` | `service.deliver` | `service.deliver`, `coach_sessions`, `check_mail` |
| `garmin` | `garmin.Sync` | `garmin.Sync`, `runs.day` |
| `runs` | `runs.link` | `runs.link`, `coach_sessions` |
| `problems` | `service.run_once` (e-mails), `service.deliver` (sessions), `garmin.Sync` (`garmin`) | `service.notify_problems`, the MCP tools' result |
| `notified` | `service.notify_problems`, `service.run_once`, the MCP tools | `service.notify_problems` |

coachbox keeps no other data: Home Assistant keeps the Garmin tokens, Tempo its own planning.
