# Configuration

Reference of every setting, file and port.

## Environment variables

| Variable | Default | Role |
|---|---|---|
| `COACHBOX_IMAP_HOST`, `COACHBOX_IMAP_USER` | required | IMAP server (verified TLS) and account. |
| `COACHBOX_IMAP_PORT` | `993` | The IMAP server's port (implicit TLS), 1 to 65535. |
| `COACHBOX_IMAP_MAILBOX` | `INBOX` | The folder read. |
| `COACHBOX_IMAP_TIMEOUT` | `60` | Seconds the IMAP server may take to answer. |
| `COACHBOX_IMAP_MAX_BYTES` | `1000000` | Larger e-mails are never downloaded. |
| `COACHBOX_SENDERS` | required | The coach's exact addresses, separated by commas, e.g. `coach@club.be,assistant@club.be`: the only senders read. `COACHBOX_SENDER`, its former name, is still read. |
| `COACHBOX_LOOKBACK_DAYS` | `14` | The e-mails received during the last days are searched; one Claude could not read is read again until then. |
| `COACHBOX_POLL_INTERVAL` | `30` | Minutes between two passes. `/health` reports a problem after twice this without a finished pass. Each pass also reads the runs done ([Garmin](garmin.md#runs-done)). |
| `COACHBOX_AUTHSERV_ID` | required | The `authserv-id` of the user's receiving server, the first word of its `Authentication-Results` header (`mx.google.com` for Gmail): only its verdict is believed. |
| `COACHBOX_TEMPO_URL` | required | Tempo's API, e.g. `http://api:8000` in Tempo's stack. |
| `COACHBOX_TEMPO_TIMEOUT` | `60` | Seconds Tempo's API may take to answer. |
| `COACHBOX_CLAUDE_MODEL` | `claude-sonnet-5-5` | The Claude model. |
| `COACHBOX_COACH_DAYS` | `flexible` | How the coach's day of a training without a fixed time reaches Tempo ([Tempo](tempo.md#the-element)). `flexible`: a preference, Tempo places the training in its week, preferably that day. `fixed`: a constraint, Tempo places it that day and chooses only its time. A change is sent to Tempo at the next pass. |
| `COACHBOX_TIMEZONE` | `Europe/Brussels` | Tempo's time zone: the day that is « today », the day of an e-mail, and the day Tempo placed a session on ([Garmin](garmin.md#the-day-sent-to-garmin)). |
| `COACHBOX_STATE_FILE` | `/state/state.json` | The state file. |
| `COACHBOX_HA_URL` | none | Home Assistant, e.g. `http://homeassistant:8123`. With the secret `coachbox_ha_notify_token`, the problems are notified to `COACHBOX_HA_NOTIFY_PHONES` ([Monitoring](monitoring.md#notifications)) and the sessions go to Garmin through its Garmin Connect integration, whose runs are linked back to them ([Garmin](garmin.md)). |
| `COACHBOX_HA_NOTIFY_PHONES` | none | The phones notified of each problem ([Monitoring](monitoring.md#notifications)): their Home Assistant services `notify.mobile_app_<device>` (Developer tools > Actions), separated by commas, e.g. `notify.mobile_app_phone_a,notify.mobile_app_phone_b`. None: nothing is notified. |
| `COACHBOX_HA_NOTIFY_TITLE` | `coachbox` | The title of the notifications. |
| `COACHBOX_HA_TIMEOUT` | `30` | Seconds Home Assistant may take to answer a notification, or the question whether the Garmin integration is loaded. |
| `COACHBOX_GARMIN` | `true` | `false`: never send to Garmin nor read the runs done, even when Home Assistant has the integration. |
| `COACHBOX_GARMIN_TIMEOUT` | `180` | Seconds a Garmin service call may take in Home Assistant, which calls Garmin, then refreshes its own data (up to 60 s), before it answers ([Garmin](garmin.md#no-duplicates)). |
| `COACHBOX_GARMIN_RUNS_DAYS` | `7` | The sessions of the last days, today included, linked to the runs of their day ([Garmin](garmin.md#runs-done)). An older session not linked yet stays « not known ». Keep it within what the integration's latest 10 activities cover. |
| `COACHBOX_SINCE` | none | An ISO 8601 date-time with its offset, e.g. `2026-12-04T10:00:00+01:00`. An e-mail sent before (its `Date` header) is never read, e.g. e-mails another reader already imported. Without it, all the e-mails of the last `COACHBOX_LOOKBACK_DAYS`. |
| `COACHBOX_CLAUDE_EFFORT` | `medium` | Claude's effort: `low`, `medium`, `high`, `xhigh` or `max`. |
| `COACHBOX_CLAUDE_MAX_TOKENS` | `16000` | Tokens at most per model call, its reasoning and its answer. |
| `COACHBOX_CLAUDE_TURNS` | `20` | Model calls at most for one e-mail: each is billed. |
| `COACHBOX_CLAUDE_TIMEOUT` | `300` | Seconds at most for one e-mail, its tool calls included: the changes made in conversation wait for the pass. |
| `COACHBOX_COACH_PROMPT_FILE` | none | A UTF-8 text file: how the coach writes (language, abbreviations, weekly plan table), in English, given to Claude after the fixed rules. None: the household's coach, in French (`COACH` in `coachbox/coach.py`, a model to start from). Mount it read-only. |
| `COACHBOX_LANGUAGE` | `fr` | The language of the texts coachbox emits: the problems (notified, and in the MCP tools' results), `/health`, the MCP tools' refusals and the sessions' text in Tempo. `fr` or `en`. The prompts and the MCP tools' descriptions, read by models, are not translated. A change is sent to Tempo at the next pass. |
| `COACHBOX_DISTANCE_UNIT` | `km` | The unit of the distances and paces in those texts ([Sessions](sessions.md#readable-text)) and of the runs `coach_sessions` shows ([MCP server](mcp.md#coach_sessions)): `km` or `mi`. The sessions keep meters and seconds per km, Garmin its own units. A change is sent to Tempo at the next pass. |
| `COACHBOX_MCP_CLIENTS` | `lia,claude` | The MCP clients, separated by commas (lower case, digits, `_`). Each one is served with its own token, the secret `coachbox_<client>_token` ([MCP server](mcp.md)). |
| `COACHBOX_PORT` | `8000` | The HTTP port: `/health` and `/mcp`. |

## Docker secrets

coachbox reads each secret from the file `/run/secrets/<name>`. It strips spaces and line
breaks around the Claude API key, the MCP clients' tokens and the Home Assistant token.

| Secret | Required | Role |
|---|---|---|
| `coachbox_imap_password` | yes | The IMAP account's application password. |
| `coachbox_tempo_token` | yes | Tempo's API token (Tempo's secret `tempo_api_token`). |
| `coachbox_anthropic_api_key` | yes | The Claude API key, Lia's: in the stack, the secret `lia_anthropic_api_key` mounted under this name. Billing and revocation are shared; the usage line (`purpose=coach_mail`) tells coachbox apart. |
| `coachbox_<client>_token` | no | The token of a client of `COACHBOX_MCP_CLIENTS`; set, coachbox serves it ([MCP server](mcp.md)). By default `coachbox_lia_token`, Lia's (Lia's secret `lia_coachbox_token`), and `coachbox_claude_token`, claude.ai's, held by the household MCP gate. Each one must differ from the others. |
| `coachbox_ha_notify_token` | no | A long-lived access token of Home Assistant, to call the phones' notification services and the Garmin integration's workout services. Its user needs no administrator rights. |

coachbox keeps no Garmin secret: the Garmin account and its tokens are in Home Assistant
([Garmin](garmin.md#set-up)).

## Startup checks

coachbox stops at startup, with an error that names the setting, when:

- a required setting is missing, or a value is invalid (a date-time without offset, for
  example);
- two clients' tokens are the same: each client must be revocable alone;
- `COACHBOX_COACH_PROMPT_FILE` cannot be read;
- a phone of `COACHBOX_HA_NOTIFY_PHONES` is not `notify.mobile_app_<device>`,
  `COACHBOX_COACH_DAYS` is neither `flexible` nor `fixed`, `COACHBOX_LANGUAGE` neither `fr`
  nor `en`, `COACHBOX_DISTANCE_UNIT` neither `km` nor `mi`, `COACHBOX_CLAUDE_EFFORT` is not an
  effort, a port is not 1 to 65535, or a timeout, an interval, a number of days, bytes, tokens
  or turns is not positive.

## Files

| Path | Role |
|---|---|
| `/state` | The only writable path. Mount a named volume: Docker gives an empty one to the image's user (uid 10003). |
| `/state/state.json` | The state ([How it works](how-it-works.md#state)). |
| `/state/state.tmp` | The next state, written before it replaces `state.json`. |

## Port and paths

Everything listens on `COACHBOX_PORT` (8000 by default).

| Path | Access | For |
|---|---|---|
| `/health` | open | The monitoring probe ([Monitoring](monitoring.md#get-health)). |
| `/mcp` | `Bearer` client token | Lia and the MCP gate ([MCP server](mcp.md)). |

Any other path needs a client token and gets 401 without one. Publish the port outside the
stack only for the probe.

## Network

- Outbound: IMAP, the Claude API (`api.anthropic.com`).
- Tempo's API and, for the notifications and Garmin, Home Assistant. coachbox never calls
  Garmin itself.
- Inbound `COACHBOX_PORT` from the probe, Lia and the MCP gate.
