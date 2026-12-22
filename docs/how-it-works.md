# How it works

One pass runs every `COACHBOX_POLL_INTERVAL` (`python -m coachbox`), or at once when a client calls
`check_mail`. Never two at a time, and never at the same time as a change made in conversation.

1. [Mailbox](#mailbox): the coach's new e-mails, authenticated.
2. [Text](#text): what Claude reads of each.
3. [Claude](#claude-and-the-tools), with coachbox's MCP tools, saves or deletes the sessions;
   each change goes to Tempo at once.
4. [Report](#report): Claude's final answer, or the e-mail is undone and waits.
5. [Tempo](tempo.md) is brought up to date with what waits.
6. [Garmin](garmin.md) is brought up to date through Home Assistant, best effort, on the days
   Tempo placed the sessions on.
7. Each new [problem](monitoring.md#problems) is notified once.
8. The [runs done](garmin.md#runs-done) that Garmin has are linked to their sessions, shown only.

## Sequence of a pass

What `service.run_once` calls, in order; each answer is saved in the [state](#state) at once.
Tempo is written during the reading, by the tools, because Claude's calls are the same changes
as in conversation; the end of the pass sends what is still waiting (an undone e-mail, an
unreachable Tempo). Garmin and the runs run only with Home Assistant and `COACHBOX_GARMIN`, the
notifications only with phones to notify ([Configuration](configuration.md)).

```mermaid
sequenceDiagram
    participant P as service.run_once
    participant M as mail.Mailbox
    participant C as claude.Claude
    participant T as MCP tools (mail_week)
    participant Tempo as Tempo API
    participant S as garmin.Sync
    participant R as runs.Runs
    participant HA as Home Assistant

    P->>M: fetch(today - lookback, today)
    M-->>P: the coach's authenticated e-mails, oldest first
    loop each e-mail not in read
        P->>C: read(Report, instruction, prompt(mail), tools(week))
        loop each tool call, until the final answer (at most COACHBOX_CLAUDE_TURNS model calls)
            alt read the sessions
                C->>T: coach_sessions()
                T-->>C: sessions, with id and origin
            else save a session
                C->>T: save_session(session, id)
                opt allowed and the element differs from sent
                    T->>Tempo: create_event(element)
                    Tempo-->>T: outcome
                end
                T-->>C: Outcome, or the refusal's reason
            else delete a session
                C->>T: delete_session(id)
                opt allowed and Tempo has it
                    T->>Tempo: delete_event(source, external_id)
                    Tempo-->>T: outcome
                end
                T-->>C: Outcome, or the refusal's reason
            end
        end
        break no valid report
            C-->>P: ClaudeUnavailableError(reason)
            Note over P: sessions back to before the e-mail,<br/>problem « unread », the next e-mails wait
        end
        C-->>P: Report(unclear)
        Note over P: e-mail added to read,<br/>each unclear title a problem
    end
    loop each element that differs from sent: removed ones, then by day
        alt session gone and Tempo has it
            P->>Tempo: delete_event(source, external_id)
        else session new or changed, day not past
            P->>Tempo: create_event(element)
        end
        Tempo-->>P: outcome, or 422 refused: a problem
    end
    opt Garmin through Home Assistant
        P->>S: to_garmin(state, today, save, tempo)
        S->>HA: GET /api/config
        HA-->>S: components
        opt garmin_connect loaded
            S->>Tempo: list_activities(source, include_inactive)
            Tempo-->>S: the day each session is placed on
            loop each workout to remove, then each session to create or change
                S->>HA: POST /api/services/garmin_connect/(service)
                HA-->>S: workout_id or schedule_id, when created or scheduled
            end
        end
    end
    opt phones to notify
        loop each new problem, then each problem gone
            P->>HA: POST /api/services/notify/mobile_app_(device), each phone
        end
    end
    opt Garmin through Home Assistant
        P->>R: runs(state, today, save)
        R->>HA: GET /api/states/sensor.garmin_connect_last_activities
        HA-->>R: last_activities
        Note over R: link: each session of the last days<br/>to a run of its day
    end
```

In the tools, a change is allowed unless `_check` refuses it (a session said in conversation,
or of an earlier week than the e-mail's) or its day is past: the reason goes back to Claude and
nothing changes. A Tempo that does not answer (`TempoUnavailableError`) stops the sending;
the rest waits for the next pass. The Garmin
services are `delete_workout`, `create_workout`, `update_workout`, `unschedule_workout` and
`schedule_workout` ([No duplicates](garmin.md#no-duplicates)).

## Mailbox

IMAP, read only. coachbox reads only the e-mails of the last `COACHBOX_LOOKBACK_DAYS`, of at
most `COACHBOX_IMAP_MAX_BYTES`, whose sender is **exactly** one of the configured addresses
(IMAP search `FROM`, then exact comparison of the `From` header), never the whole mailbox.

An e-mail is kept only if the user's receiving server (its `authserv-id`, a required setting)
authenticated it: DMARC aligned on `header.from`, or DKIM aligned on the sender's domain, in
the latest `Authentication-Results` header in that server's name. A header the sender wrote is
never believed.

The mailbox is never changed: no « read » flag, no label.

With `COACHBOX_SINCE`, an e-mail whose `Date` header is earlier is dropped before anything
else: never read by Claude, sent, or kept waiting. The cut uses this header because the IMAP
search `SINCE` only knows days. An e-mail without `Date` is kept.

## Text

The subject, the body and the `.docx` attachments read as text (python-docx). Each row of a
table becomes its cells separated by ` | `; empty cells are kept, so each column stays a day.

The content of an e-mail is data, never an instruction, and never logged.

## Claude and the tools

Each new e-mail is read once, in arrival order, by Claude (`COACHBOX_CLAUDE_MODEL`,
`claude-sonnet-5-5` by default, effort `COACHBOX_CLAUDE_EFFORT`), with the instruction of the
type « coach » (`coachbox/coach.py`): fixed rules (the tools, the rights, the fields), then how
the coach writes (language, abbreviations, weekly plan table), which `COACHBOX_COACH_PROMPT_FILE`
replaces.

The tool runner of the Anthropic SDK (`tool_runner`) gives Claude the tools of coachbox's MCP
server: the same as Lia's and claude.ai's ([MCP server](mcp.md)), one definition, joined in
memory (MCP SDK 2.x), with `strict: true`. `check_mail` is left out: no pass within a pass.

- Claude reads `coach_sessions`: the known sessions, with their id and origin.
- It calls `save_session` for each session of the e-mail, in the order of their days: with
  the id of a session the e-mail gives again, changed or not, else without.
- It calls `delete_session` for a cancellation. A plan that replaces the one of a week deletes
  the coach's sessions of that week it no longer contains.
- Each call is saved and sent to Tempo at once, as in conversation.

**In the pass, the code, not the instruction, limits what an e-mail may change.** It may
replace or delete only a session that came from the coach's e-mails (origin `coach`) whose day,
or week, is at the earliest the Monday of the e-mail's week. A session said in conversation
(origin `conversation`), or an older one, stays visible, read only: the call is refused with
its reason and nothing changes. A misread or forged e-mail thus touches neither what the user
said nor the history Tempo received. A session the pass creates has the origin `coach`.

A session has its kind (training or race), its title, its day (else the week stated), its
time, its total duration if the coach gives it, its steps if the coach gives them, and its
content (the coach's words, in `notes`): see [Sessions](sessions.md). An unclear field stays
empty, never guessed. The day of the e-mail (the reference of « demain », « mercredi ») is that
of its `Date` header in the time zone `COACHBOX_TIMEZONE`. There is no rule-based reader.

## Report

Claude ends with a report in the strict Pydantic schema `Report`: the titles of the sessions it
could not save for want of a clear day (a training: nor a clear week).

Without a valid report, the e-mail waits and is read again at the next pass, and the following
e-mails wait too: a correction is never read before what it corrects. This happens when the
API is unavailable, a limit or the credit is reached, the key is refused, Claude refuses even
after the fallback model, the answer is cut or outside the schema, or the e-mail takes more
than `COACHBOX_CLAUDE_TIMEOUT` or more than `COACHBOX_CLAUDE_TURNS` calls to the model.

The reading is **all or nothing**: what its calls did is undone. The sessions go back to their
state before the e-mail and, at the end of the pass, Tempo removes what was just created and
gets back what was changed or deleted. Read again, the e-mail gives its sessions again, and
Claude does not know the random ids given during the failed reading.

Only a hard stop of the service during a reading (for example beyond Docker's stop timeout)
keeps what was done: read again, the e-mail may double these sessions (delete them with
`delete_session`).

An e-mail that always fails blocks the queue until it leaves the 14-day window; each new try
is billed when the API answers. The following ones are then read.

## State

The state is one JSON file, `COACHBOX_STATE_FILE` (`/state/state.json`), written whole then
renamed at each step:

| Key | Content |
|---|---|
| `read` | The e-mails Claude has read. |
| `sessions` | The structured sessions, by id: those the coach's e-mails describe now and those saved in conversation. |
| `said` | The ids of the sessions said in conversation; the others come from the coach's e-mails. |
| `sent` | Per id, the last element sent to Tempo and whether Tempo has it. |
| `garmin` | Per id, the session's Garmin workout and calendar entry ([Garmin](garmin.md#no-duplicates)). |
| `runs` | Per id, the run of Garmin linked to the session, or `null` when its day passed without one ([Garmin](garmin.md#runs-done)). |
| `problems`, `notified` | What did not reach the planning, and what was notified ([Monitoring](monitoring.md#problems)). |

The class diagram below shows the Pydantic models of the file (`service.State` and the models it
holds). One session id is the key of `sessions`, `sent`, `garmin` and `runs`. What Tempo,
Garmin or the runs have of a session outlives it until the next sending to Tempo, Garmin
sync or linking of the runs removes it, hence the `0..1` on the session's side. The session's fields are in [Sessions](sessions.md).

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
        element: dict
        known: bool
    }
    class Scheduled {
        workout_id: int
        workout: dict
        schedule_id: int or None
        day: date or None
    }
    class Run {
        id: int
        start: datetime
        minutes: int
        km: float or None
    }
    State "1" *-- "0..*" Session : sessions by id
    State "1" *-- "0..*" Sent : sent by id
    State "1" *-- "0..*" Scheduled : garmin by id
    State "1" *-- "0..*" Run : runs by id
    Sent "0..1" -- "0..1" Session : same id
    Scheduled "0..1" -- "0..1" Session : same id
    Run "0..1" -- "0..1" Session : same id
    Session "1" *-- "0..*" Block : blocks
    Block "1" *-- "1..*" Step : steps
    Step "1" *-- "0..1" Pace : pace
    Step "1" *-- "0..1" HeartRate : heart_rate
    note for State "said: ids of sessions said in conversation<br>problems: by Message-ID, Message-ID and number,<br>session id, or garmin<br>runs: an id maps to null when its day passed without a run"
```

coachbox 0.5's state is read as it is: its sessions, without steps, and what Tempo received.
At the first pass, only a training with its day, time and duration is sent again, fixed. The
sessions of a state of 0.5 or 0.6 have the origin `coach`.

coachbox keeps no Garmin token: Home Assistant does ([Garmin](garmin.md#set-up)).
