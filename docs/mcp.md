# MCP server

coachbox serves an MCP server on `COACHBOX_PORT` (`/mcp`, Streamable HTTP, `Bearer` token) to
the clients named in `COACHBOX_MCP_CLIENTS`, each with its secret `coachbox_<client>_token`.
By default:

- `lia`: Lia, the household assistant ([maison](https://github.com/mtx26/maison)), with the
  secret `coachbox_lia_token`;
- `claude`: claude.ai, through the household MCP gate that holds the secret
  `coachbox_claude_token`.

All have **the same tools and the same rights** (decision of 21/12, #5). Each client has its
own token, revocable alone: two equal tokens stop the service at startup. Without any token,
`/mcp` refuses everything; an unknown token gets 401.

The server's instructions say it: a coach's session is created by `save_session`, never in
Tempo directly. The e-mail pass gives Claude the same tools, except `check_mail`
([How it works](how-it-works.md#claude-and-the-tools)).

## Tools

### `coach_sessions`

The sessions (those of the e-mails and those said in conversation), with their id, their
origin (`origin`: `coach` or `conversation`), their steps, whether the planning has them
(`in_planning`), and whether they were done, from the runs of Garmin
([Garmin](garmin.md#runs-done)):

| Field | Content |
|---|---|
| `done` | `true`: a run of its day is linked; `false`: its day is past without one; `null`: not known, or not yet. |
| `run` | The run linked, else `null`: `id` (Garmin's activity id), `start` (local, with its offset), `minutes`, `km` (`mi` with `COACHBOX_DISTANCE_UNIT=mi`). |

### `save_session`

Saves a [structured session](sessions.md), new, or in place of the session whose `id` is given
(replaced whole). Saved in conversation, a coach's session then has the origin
`conversation`, even unchanged: the coach's next e-mail does not undo the user's change.

The session goes to the planning **at once, without preview**, and to Garmin at the next pass
([Garmin](garmin.md#when)). The result gives:

| Field | Content |
|---|---|
| `id` | The session's id. |
| `tempo` | Tempo's answer: `created`, `updated`, `unchanged`, `proposed` (the user changed it in Tempo), `refused`. |
| `sent` | The element sent to Tempo. |
| `problem` | Tempo's refusal with its reason, or Tempo unreachable (the session goes at the next pass). |

A refusal is told in the conversation, never notified as well. In the e-mail pass, Claude is not
the user: a refusal there is notified. An unknown id, a session whose day (or week) is past,
or the replacement of a past session (even by a day to come) is refused with its reason: a past
session stays in the planning's history, with its run.

### `delete_session`

Deletes the session `id` and removes it from the planning at once (`tempo`: `deleted`, or
`kept` if the user changed it in Tempo, which keeps it and tells them). Its Garmin workout is
removed at the next pass. An unknown id, or a session whose day (or week) is past, is refused
with its reason: a past session stays in the planning's history, with its run.

### `check_mail`

A pass at once, the same as the regular ones (never two at a time): asked during a regular
pass, it runs after it. The result gives the number of new e-mails its own pass read and the
sessions. Claude reads each new e-mail (up to `COACHBOX_CLAUDE_TIMEOUT`
each): Lia's
call (120 s by default) may time out before the pass ends, which goes on; `coach_sessions` then
gives its result.

## Changes and passes

The `_meta` `lia/changed` of a result says whether the call changed something (Lia's convention;
other clients ignore it):

- for `save_session` and `delete_session`: the session, even refused by Tempo or waiting for an
  unreachable Tempo. If Claude then fails, Lia therefore does not say « Rien n'a été modifié ;
  réessayez »: trying again would save it twice;
- for `check_mail`: what Tempo received.

A change and a pass never run at the same time. A change waits for the end of the pass, up to
`COACHBOX_CLAUDE_TIMEOUT` per new e-mail (5 minutes by default), plus the sending to Garmin. Lia's
call may time out before; the change is then made afterwards, and `coach_sessions` shows it.
