# Data model

coachbox keeps one JSON file, `COACHBOX_STATE_FILE` (`/state/state.json`): the Pydantic model
`State` and the models it holds. A session id is the key of `sessions`, `sent`, `garmin` and
`runs`; the last three can outlive the session until coachbox removes them, hence `0..1`.
What each key means: [How it works](../how-it-works.md#state); a session's fields and blocks:
[Sessions](../sessions.md).

```mermaid
classDiagram
    %% sync: json-state coachbox.service.State
    direction TB
    class State {
        read: list~str~
        said: set~str~
        problems: dict~str, str~
        notified: dict~str, str~
        unremoved: dict~str, date~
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
        blocks: list~Block~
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
    note for State "said: ids of sessions said in conversation, a subset of sessions<br>problems: by Message-ID, Message-ID and number,<br>session id, or garmin<br>unremoved: ids of deleted sessions Tempo refused to remove<br>runs: an id maps to null when its day passed without a run"
```

`service` writes `read`, `sessions`, `said`, `sent`, `problems`, `notified` and `unremoved`; `garmin.Sync`
writes `garmin`; `runs.link` writes `runs`.
