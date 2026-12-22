# Structure

The structural model (logical view): the main classes of `src/coachbox`. `service` and
`server` hold module functions, drawn as «utility» classes. The persistent models (`State`,
`Session` and the others) are detailed in the [Data model](data.md); the classes that only
carry an error (`ClaudeUnavailableError`, `TempoUnavailableError`, `RefusedError`,
`ChangeError`, `OwnerNeededError`) are left out.

```mermaid
classDiagram
    direction TB
    class server {
        <<utility>>
        build(state_file, write, run_pass, mail_week) MCPServer
        app(server, tokens, health, every) ASGIApp
    }
    class service {
        <<utility>>
        run_once(mailbox, claude, tools, tempo, path, today, notify, to_garmin, lookback, instruction, runs) str
        save(path, tempo, today, session, ref, mail_week) Outcome
        delete(path, tempo, today, ref, mail_week) Outcome
        deliver(state, tempo, today, save) dict
        notify_problems(state, notify)
    }
    class Health {
        failure: str or None
        finished: datetime
        problem(every) str
    }
    class Outcome {
        id: str
        tempo: str or None
        sent: dict or None
        problem: str or None
        changed: bool
    }
    class Mailbox {
        fetch(since, today) list~Mail~
    }
    class Mail {
        id: str
        sent: date
        text: str
        subject: str
    }
    class Claude {
        read(schema, instruction, text, tools) BaseModel
    }
    class Report {
        unclear: list~str~
    }
    class Tempo {
        days: flexible or fixed
        create(element) str
        delete(ref) str
        placed(tz) dict
    }
    class Sync {
        #95;#95;call#95;#95;(state, today, save, tempo)
    }
    class Status {
        synced: datetime or None
        error: str or None
        error_at: datetime or None
        failed(message, now)
    }
    class Runs {
        #95;#95;call#95;#95;(state, today, save)
    }
    class Notifier {
        #95;#95;call#95;#95;(message, tag, url)
        clear(tag)
    }
    class State {
        load(path)$ State
        save(path)
    }
    server ..> service : the tools call
    server ..> Outcome
    server ..> Health
    Health "1" --> "0..1" Status : garmin
    Sync "1" --> "0..1" Status : status
    service ..> Mailbox
    Mailbox ..> Mail : «create»
    service ..> Claude
    service ..> Report
    service ..> Tempo
    service ..> Sync
    service ..> Runs
    service ..> Notifier
    service ..> State
    service ..> Outcome : «create»
    Sync ..> Tempo : placed
```

`service` types its mailbox and phones by the protocols `service.Mailbox` and `service.Notify`,
which `mail.Mailbox` and `notify.Notifier` meet; `coachbox.__main__` builds every object once,
from the settings, and passes them to `service.run_once` and `server.build`. `Sync` and `Runs`
also receive the state, at each pass.
