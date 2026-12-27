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

The [sequence of a pass](model/behaviour.md) shows these calls in order.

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
Whoever asks, a session whose day (or week) is past is never deleted nor replaced, even by a
day to come: it stays in Tempo's history, with its run ([MCP server](mcp.md#save_session)).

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
gets back what was changed or deleted.

Only a hard stop of the service during a reading (for example beyond Docker's stop timeout)
keeps what was done: read again, the e-mail replaces these sessions.

An e-mail that always fails blocks the queue until it leaves the 14-day window; each new try
is billed when the API answers. The following ones are then read.

## Session ids

A session said in conversation gets a random id. A new session of an e-mail gets an id computed
from the e-mail's `Message-ID`, the session's day (else its week) and its number among the new
sessions the e-mail gives that day. The same e-mail read again thus gives the same ids, even
once the state is lost: Tempo updates the elements it already has, and keeps those the user
moved or cancelled ([Tempo](tempo.md#changes)). A correction then finds the sessions it
corrects, as long as the e-mail that first gave them is still read.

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
| `unremoved` | Per id, the day of a deleted session Tempo refused to remove: its problem goes once that day is past. |

Their structure, keys and multiplicities: [Data model](model/data.md).

coachbox 0.5's state is read as it is: its sessions, without steps, and what Tempo received.
At the first pass, only a training with its day, time and duration is sent again, fixed. The
sessions of a state of 0.5 or 0.6 have the origin `coach`.

coachbox keeps no Garmin token: Home Assistant does ([Garmin](garmin.md#set-up)).
