# Monitoring

Reference of the problems, the notifications, `/health` and the log lines.

## Problems

coachbox keeps in its state (`problems`) what the coach sent that did not reach the planning,
and why, in `COACHBOX_LANGUAGE` (French by default, quoted here):

- an e-mail Claude could not read: « E-mail du coach du 20/11 « objet » : Claude n'a pas pu le
  lire. Il sera relu à la prochaine passe (…) ». The problem goes when the e-mail is read at a
  later pass, or when it leaves the `COACHBOX_LOOKBACK_DAYS` window, never read again;
- a session without a clear day or week, which Claude reports and which is not saved. The
  problem goes when its e-mail leaves that window;
- a session Tempo refused, with its reason. The problem goes when Tempo accepts it, the coach
  cancels it, or its day is past;
- a cancellation Tempo refused, with its reason. The problem goes when the session's day is
  past;
- Home Assistant's Garmin integration needing its owner: Garmin account to re-authenticate,
  or the integration not configured or not loaded ([Garmin](garmin.md#failures)). The problem
  goes after a pass without it.

Each problem is notified once, and its notification cleared when it goes. A past session, not
sent by design, is not a problem. An e-mail from the coach's address that the receiving server
did not authenticate is not notified, only logged: coachbox does not know it came from the
coach.

## Notifications

With `COACHBOX_HA_URL`, the secret `coachbox_ha_notify_token` (a long-lived access token of
Home Assistant) and at least one phone in `COACHBOX_HA_NOTIFY_PHONES`, each new problem is sent
**once** to each phone, through its Home Assistant service `notify.mobile_app_<device>`, in the
format of the [Companion App](https://companion.home-assistant.io/docs/notifications/notifications-basic/):

```http
POST /api/services/notify/mobile_app_<device>
{"title": "coachbox", "message": "<the reason>",
 "data": {"group": "coach", "tag": "coachbox-<identity>",
          "push": {"interruption-level": "active"}}}
```

- `title`: `COACHBOX_HA_NOTIFY_TITLE`.
- `group` « coach »: coachbox's notifications together.
- `tag`: the problem's identity, `coachbox-` and 16 hexadecimal characters drawn from its id
  (never the id itself, which may be an e-mail's Message-ID). A new reason for the same problem
  replaces its notification.
- `push.interruption-level` « active »: every problem asks for the user's action.
- `url` and `clickAction` (iOS, Android): only for the Garmin integration needing its owner,
  its page in Home Assistant (`/config/integrations/integration/garmin_connect`).
- No `actions`: coachbox would not receive their answer.

coachbox applies no rule of its own: no quiet hours, no level by time of day. They are the
phone's, or those of whatever device receives the notifications.

When a problem notified is gone, coachbox clears its notification on each phone:

```http
POST /api/services/notify/mobile_app_<device>
{"message": "clear_notification", "data": {"tag": "coachbox-<identity>"}}
```

The problems notified are kept in the state (`notified`): no duplicate, even after a restart. A
call that fails (Home Assistant unreachable, one phone refused) is made again at the next pass;
the other phones still receive it, and the tag keeps a repeat from showing twice. Without a
phone, nothing is notified and the log says so once at startup.

## `GET /health`

Port 8000, no token, no outside call. Made for an HTTP probe (Uptime Kuma, for example) that
expects 200.

| Status | When |
|---|---|
| 200 | The last pass went through. |
| 503 | The last pass failed, or no pass has finished for more than twice `COACHBOX_POLL_INTERVAL`. |

Garmin never changes the HTTP status: it only fills the `garmin` field.

Anyone who reaches the port may read `/health`: its messages give a generic cause (a fixed
reason, an HTTP status or an exception name), never a session, an e-mail or what a service
answered. The log has the details.

```json
{
  "status": "ok",
  "problem": null,
  "garmin": {
    "synced": "2026-11-20T08:00:02.123456+00:00",
    "error": null,
    "error_at": null
  }
}
```

| Field | Value |
|---|---|
| `status` | `ok` (200) or `error` (503). |
| `problem` | `null`, or the reason for 503, in `COACHBOX_LANGUAGE` (next table). |
| `garmin` | `null` when nothing goes to Garmin: no Home Assistant, `COACHBOX_GARMIN=false`, or no Garmin integration loaded at the last pass ([Garmin](garmin.md#without-the-integration)); also before the first pass. Otherwise an object (below). |
| `garmin.synced` | End of the last pass after which Garmin matched the sessions: nothing left to send. `null` before the first. |
| `garmin.error` | The last Garmin error, in `COACHBOX_LANGUAGE`, without the session it concerns ([Garmin](garmin.md#failures)). It stays after a later pass succeeds. |
| `garmin.error_at` | The time of `garmin.error`. |

Compare `garmin.error_at` with `garmin.synced` to know whether the error is still current.

### `problem` messages

| Message | Meaning |
|---|---|
| « La passe a échoué (<exception>). » | The pass failed, for example the mailbox is unreachable. The traceback is in the log. |
| « Claude n'a pas pu lire un e-mail du coach : <reason>. » | No valid report for an e-mail. The reason: « accès à l'API Claude refusé (clé) », « crédit ou plafond de l'API Claude épuisé », « limite de l'API Claude atteinte », « API Claude injoignable », « erreur de l'API Claude <status> », « refus de Claude », « réponse hors du schéma », « réponse coupée », « aucune réponse finale », « lecture de plus de 5 minutes » (the duration follows `COACHBOX_CLAUDE_TIMEOUT`). |
| « Le planning est injoignable (<reason>). » | Tempo did not answer. |
| « Aucune passe terminée depuis plus d'une heure. » | No pass has finished for more than twice `COACHBOX_POLL_INTERVAL` (here 30 minutes: the duration follows the setting). |

## Logs

One line per event, never the content of an e-mail, nor Claude's answers or tool calls, nor a
secret:

- one line per e-mail read (its id, the number of sessions without a clear day);
- one usage line per call to the model, as Lia's: `llm usage purpose=coach_mail model=…
  latency_ms=… prompt=… cached=… written=… output=…`;
- one per element sent to Tempo (Tempo's result: `created`, `updated`, `unchanged`,
  `proposed`), and per refusal or wait (the reason);
- for Garmin: `Garmin: <id> created (workout <n>)`, `updated`, `scheduled on <day>`,
  `removed`; a warning per failure with Home Assistant's message (`Garmin: sending <id> (<day>)
  failed (<exception>: <message>)`, `Garmin: removing <id> failed (…)`, `Garmin: Home Assistant
  unavailable (<reason>): nothing sent`, `Garmin: the integration needs its owner in Home
  Assistant (…)`); once, without the integration, `Garmin: Home Assistant has no
  garmin_connect integration loaded: nothing sent`; once per cause, `Garmin: where Tempo placed
  the sessions is unknown (<exception>: <message>): each on its own day` (Tempo refuses the
  read, before Tempo#42) or `…: Garmin keeps the days it has` (Tempo unreachable, or its answer
  not understood) ([Garmin](garmin.md#the-day-sent-to-garmin));
- for the runs done ([Garmin](garmin.md#runs-done)): `Garmin: <id> done (run <activity id>)`;
  once per cause, a warning `Garmin: sensor.garmin_connect_last_activities not read (<reason>):
  the runs wait`.
