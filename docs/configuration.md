# Configuration

Reference of every setting, file and port.

## Environment variables

| Variable | Default | Role |
|---|---|---|
| `COACHBOX_IMAP_HOST`, `COACHBOX_IMAP_USER` | required | IMAP server (port 993, verified TLS) and account. |
| `COACHBOX_IMAP_MAILBOX` | `INBOX` | The folder read. |
| `COACHBOX_SENDER` | required | The coach's exact address: the only sender read. |
| `COACHBOX_AUTHSERV_ID` | required | The `authserv-id` of the user's receiving server, the first word of its `Authentication-Results` header (`mx.google.com` for Gmail): only its verdict is believed. |
| `COACHBOX_TEMPO_URL` | required | Tempo's API, e.g. `http://api:8000` in Tempo's stack. |
| `COACHBOX_CLAUDE_MODEL` | `claude-sonnet-5-5` | The Claude model. |
| `COACHBOX_COACH_DAYS` | `flexible` | How the coach's day of a training without a fixed time reaches Tempo ([Tempo](tempo.md#the-element)). `flexible`: a preference, Tempo places the training in its week, preferably that day. `fixed`: a constraint, Tempo places it that day and chooses only its time. A change is sent to Tempo at the next pass. |
| `COACHBOX_TIMEZONE` | `Europe/Brussels` | Tempo's time zone: the day that is « today », the day of an e-mail, and the day Tempo placed a session on ([Garmin](garmin.md#the-day-sent-to-garmin)). |
| `COACHBOX_STATE_FILE` | `/state/state.json` | The state file. |
| `COACHBOX_HA_URL` | none | Home Assistant, e.g. `http://homeassistant:8123`. With the secret `coachbox_ha_notify_token`, the problems are notified ([Monitoring](monitoring.md#notifications)) and the sessions go to Garmin through its Garmin Connect integration ([Garmin](garmin.md)). |
| `COACHBOX_HA_NOTIFY_SERVICE` | `notify.notify` | The Home Assistant `notify.*` service that notifies a problem, in the format of the Companion App ([Monitoring](monitoring.md#notifications)): a phone's `notify.mobile_app_<device>`, or a notification intermediary that applies the home's rules, such as quiet nights. |
| `COACHBOX_HA_NOTIFY_TITLE` | `coachbox` | The title of the notifications. |
| `COACHBOX_HA_TIMEOUT` | `30` | Seconds Home Assistant may take to answer a notification, or the question whether the Garmin integration is loaded. |
| `COACHBOX_GARMIN` | `true` | `false`: never send to Garmin, even when Home Assistant has the integration. |
| `COACHBOX_GARMIN_TIMEOUT` | `180` | Seconds a Garmin service call may take in Home Assistant, which calls Garmin, then refreshes its own data (up to 60 s), before it answers ([Garmin](garmin.md#no-duplicates)). |
| `COACHBOX_SINCE` | none | An ISO 8601 date-time with its offset, e.g. `2026-12-04T10:00:00+01:00`. An e-mail sent before (its `Date` header) is never read, e.g. e-mails another reader already imported. Without it, all the e-mails of the last 14 days. |

## Docker secrets

coachbox reads each secret from the file `/run/secrets/<name>`. It strips spaces and line
breaks around the Claude API key, the MCP clients' tokens and the Home Assistant token.

| Secret | Required | Role |
|---|---|---|
| `coachbox_imap_password` | yes | The IMAP account's application password. |
| `coachbox_tempo_token` | yes | Tempo's API token (Tempo's secret `tempo_api_token`). |
| `coachbox_anthropic_api_key` | yes | The Claude API key, Lia's: in the stack, the secret `lia_anthropic_api_key` mounted under this name. Billing and revocation are shared; the usage line (`purpose=coach_mail`) tells coachbox apart. |
| `coachbox_lia_token` | no | Lia's token (Lia's secret `lia_coachbox_token`); set, coachbox serves Lia ([MCP server](mcp.md)). |
| `coachbox_claude_token` | no | claude.ai's token, held by the household MCP gate; set, coachbox serves claude.ai through the gate. It must differ from `coachbox_lia_token`. |
| `coachbox_ha_notify_token` | no | A long-lived access token of Home Assistant, to call the notification service and the Garmin integration's workout services. Its user needs no administrator rights. |

coachbox keeps no Garmin secret: the Garmin account and its tokens are in Home Assistant
([Garmin](garmin.md#set-up)).

## Startup checks

coachbox stops at startup, with an error that names the setting, when:

- a required setting is missing, or a value is invalid (a date-time without offset, for
  example);
- `coachbox_lia_token` and `coachbox_claude_token` are the same: each client must be revocable
  alone;
- `COACHBOX_HA_NOTIFY_SERVICE` is not `notify.<service>`, `COACHBOX_COACH_DAYS` is neither
  `flexible` nor `fixed`, or a timeout is not a positive number.

## Files

| Path | Role |
|---|---|
| `/state` | The only writable path. Mount a named volume: Docker gives an empty one to the image's user (uid 10003). |
| `/state/state.json` | The state ([How it works](how-it-works.md#state)). |
| `/state/state.tmp` | The next state, written before it replaces `state.json`. |

## Port and paths

Everything listens on port 8000.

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
- Inbound port 8000 from the probe, Lia and the MCP gate.
