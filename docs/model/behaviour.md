# Behaviour

What one pass does, in order: `service.run_once`, every `COACHBOX_POLL_INTERVAL` or at once by
`check_mail`. One lock lets one pass or one change from Lia or claude.ai run at a time, so they
never write the state together; `check_mail` reads the state before and after its pass under
that lock. Each answer is saved in the [state](data.md) at once.

```mermaid
sequenceDiagram
    %% sync: calls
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
        P->>C: read(Report, instruction, prompt(mail), tools(week, mail_id))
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
    Note over P: the problems of the e-mails no longer fetched go
    loop each element that differs from sent: removed ones, then by day
        alt session gone and Tempo has it
            P->>Tempo: delete_event(source, external_id)
        else session new or changed, day not past
            P->>Tempo: create_event(element)
        end
        Tempo-->>P: outcome, or 422 refused: a problem
    end
    Note over P: the problems of past sessions go,<br/>refused removals (unremoved) included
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

`_check` refuses a change to a session said in conversation or of a week before the e-mail's;
whoever asks, it refuses to delete or replace a session whose day is past, and `save_session`
a past day;
`(service)` is `delete_workout`, `create_workout`, `update_workout`, `unschedule_workout` or
`schedule_workout` ([Garmin](../garmin.md#no-duplicates)).
