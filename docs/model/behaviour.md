# Behaviour

The dynamic model: what the actors ask of coachbox (scenarios, the "+1" view), then how a pass
runs, the life of a coach's e-mail and the decision of a change (process view).

coachbox runs two threads in one process (`coachbox.__main__`): the passes, every
`COACHBOX_POLL_INTERVAL`, and the HTTP server (`/health`, `/mcp`). One lock lets one pass or one
change run at a time, so Claude's reading of an e-mail and a conversation never write the state
together.

## Use cases

The user acts through Lia or claude.ai, which call the MCP tools with their own token, and
learns of problems on the phones. The coach only writes e-mails: coachbox reads them on a timer.

```mermaid
flowchart LR
    coach([Coach])
    user([User, through Lia or claude.ai])
    probe([Monitoring probe])
    subgraph coachbox
        uc1([Read the coach's e-mails])
        uc10([Check the last pass])
        uc2([Read the e-mails now])
        uc3([See the sessions])
        uc4([Save a session])
        uc5([Delete a session])
        uc6([Bring Tempo up to date])
        uc7([Bring Garmin up to date])
        uc8([Notify the problems])
        uc9([Link the runs done])
    end
    imap([Mail server])
    claude([Claude API])
    tempo([Tempo])
    ha([Home Assistant])
    coach --- uc1
    probe --- uc10
    user --- uc2
    user --- uc3
    user --- uc4
    user --- uc5
    uc2 -. "«include»" .-> uc1
    uc1 -. "«include»" .-> uc6
    uc4 -. "«include»" .-> uc6
    uc5 -. "«include»" .-> uc6
    uc7 -. "«extend» [Garmin set]" .-> uc1
    uc8 -. "«extend» [phones set]" .-> uc1
    uc9 -. "«extend» [Garmin set]" .-> uc1
    uc1 --- imap
    uc1 --- claude
    uc6 --- tempo
    uc7 --- ha
    uc8 --- ha
    uc9 --- ha
```

The tools of "See the sessions", "Save a session", "Delete a session" and "Read the e-mails now"
are `coach_sessions`, `save_session`, `delete_session` and `check_mail`
([MCP server](../mcp.md)); "Check the last pass" is `GET /health`
([Monitoring](../monitoring.md#get-health)). "Garmin set" means Home Assistant and
`COACHBOX_GARMIN`; "phones set", `COACHBOX_HA_NOTIFY_PHONES`. In "Read the coach's e-mails",
Claude uses the same save and delete, limited to the coach's sessions.

### UC1: Read the coach's e-mails

| | |
|---|---|
| ID | UC1 |
| Name | Read the coach's e-mails |
| Description | Turn the coach's new e-mails into sessions, then bring the planning and the watch up to date. |
| Primary actor | Coach |
| Preconditions | No other pass or change runs (the lock). |
| Postconditions | Each e-mail read is in `read` and its sessions are saved; Tempo has them, or a problem says why. |
| Main scenario | 1. coachbox fetches the authenticated e-mails of the coach's addresses of the last `COACHBOX_LOOKBACK_DAYS`.<br>2. For the oldest e-mail not read, Claude reads its text with the MCP tools.<br>3. Claude saves or deletes the e-mail's sessions; each change goes to Tempo at once.<br>4. Claude ends with its report: the e-mail is read, each session without a clear day a problem. Steps 2 to 4 repeat for each e-mail.<br>5. coachbox sends Tempo what still waits.<br>6. Garmin, the notifications and the runs are brought up to date (UC1 extensions). |
| Alternate scenarios | 1a. The mailbox fails: the pass fails, `/health` says so; it is tried again at the next pass.<br>3a. The change touches a session said in conversation or of an earlier week: Claude gets the refusal; back to 3.<br>4a. No valid report: the e-mail's changes are undone, a problem « unread » is set, the next e-mails wait; go to 5.<br>5a. Tempo does not answer: the rest waits, `/health` says so; go to 6.<br>5b. Tempo refuses a session (422): a problem with its reason; back to 5 for the next one. |
| Trigger | Every `COACHBOX_POLL_INTERVAL`, or UC2 (`check_mail`). |

### UC4: Save a session

| | |
|---|---|
| ID | UC4 |
| Name | Save a session |
| Description | Create a session, or replace one whole by its id, and send it to Tempo at once, without preview. |
| Primary actor | User, through Lia or claude.ai |
| Preconditions | The client calls `/mcp` with its own token. |
| Postconditions | The session is saved, with the origin `conversation`; Tempo has it, or the result says why. Garmin gets it at the next pass. |
| Main scenario | 1. The client calls `save_session` with the session and, to replace one, its id.<br>2. coachbox waits for the lock.<br>3. coachbox checks the id and that the day (or week) is not past.<br>4. coachbox saves the session and marks it said in conversation.<br>5. coachbox brings Tempo up to date (`create_event`).<br>6. coachbox answers the id, Tempo's answer, what Tempo received and the problem, if any. |
| Alternate scenarios | 3a. Unknown id: the call is refused with its reason; end.<br>3b. Past day: the call is refused with its reason; end.<br>5a. Tempo does not answer: the session stays saved and the problem says it waits; go to 6.<br>5b. Tempo refuses it: the problem gives Tempo's reason, marked notified (never sent to the phones as well); go to 6. |
| Trigger | A `save_session` call. |

## Sequence of a pass

What `service.run_once` calls, in order; each answer is saved in the [state](data.md) at once.
Tempo is written during the reading, by the tools, because Claude's calls are the same changes
as in conversation; the end of the pass sends what is still waiting (an undone e-mail, an
unreachable Tempo). Garmin and the runs run only with Home Assistant and `COACHBOX_GARMIN`, the
notifications only with phones to notify ([Configuration](../configuration.md)).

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
`schedule_workout` ([No duplicates](../garmin.md#no-duplicates)).

## Life of a coach's e-mail

An e-mail is known only by its Message-ID: in `read` once Claude has read it, and in `problems`
while it waits. coachbox never changes the mailbox.

```mermaid
stateDiagram-v2
    [*] --> New : fetched (exact sender, authenticated, in the window)
    New --> Reading : pass reaches it [earlier e-mails read]
    Reading --> Read : valid Report / added to read, its problem removed
    Reading --> Unread : ClaudeUnavailableError / changes undone, problem « unread »
    Unread --> Reading : next pass
    New --> [*] : leaves the COACHBOX_LOOKBACK_DAYS window
    Unread --> [*] : leaves the COACHBOX_LOOKBACK_DAYS window
```

`Read` has no way out: `read` is never pruned, so an e-mail is never read twice. An e-mail that
stays `Unread` keeps the next ones `New` until it leaves the window
([Report](../how-it-works.md#report)).

## Decision of a change

What `service.save` and `service._check` decide for `save_session`; `delete_session` makes the
same checks on its id, without the day. A refusal (`ChangeError`) reaches the client with its
reason and changes nothing. In the pass, the tools carry the Monday of the e-mail's week
(`mail_week`); in a conversation, none: every right.

```mermaid
flowchart TD
    start((start)) --> hasid{id given?}
    hasid -- "[no]" --> merge1{" "}
    hasid -- "[yes]" --> known{session known?}
    known -- "[no]" --> unknown[refuse: unknown id]
    known -- "[yes]" --> pass{in the e-mail pass?}
    pass -- "[no]" --> merge1
    pass -- "[yes]" --> said{said in conversation?}
    said -- "[yes]" --> refsaid[refuse: said in conversation]
    said -- "[no]" --> earlier{its saved day or week before mail_week?}
    earlier -- "[yes]" --> refearly[refuse: earlier week]
    earlier -- "[no]" --> merge1
    merge1 --> past{day, or week, past?}
    past -- "[yes]" --> refpast[refuse: past]
    past -- "[no]" --> save[save the session, a new id if none]
    save --> conv{in a conversation?}
    conv -- "[yes]" --> mark[mark it said]
    conv -- "[no]" --> merge2{" "}
    mark --> merge2
    merge2 --> deliver[bring Tempo up to date: deliver]
    deliver --> stop((end))
    unknown --> stop
    refsaid --> stop
    refearly --> stop
    refpast --> stop
```
