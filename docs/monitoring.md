# Monitoring

Reference of the problems, the notifications, `/health` and the log lines.

## Problems

coachbox keeps in its state (`problems`) what the coach sent that did not reach the planning,
and why, in French:

- an e-mail Claude could not read: « E-mail du coach du 20/11 « objet » : Claude n'a pas pu le
  lire. Il sera relu à la prochaine passe (…) ». The problem goes when the e-mail is read at a
  later pass;
- a session without a clear day or week, which Claude reports and which is not saved;
- a session Tempo refused, with its reason. The problem goes when Tempo accepts it or the coach
  cancels it;
- a cancellation Tempo refused, with its reason;
- Home Assistant's Garmin integration needing its owner: Garmin account to re-authenticate,
  or the integration not configured or not loaded ([Garmin](garmin.md#failures)). The problem
  goes after a pass without it.

A problem with nothing more to do (a session without day, a refused cancellation) stays listed:
it is notified only once. A past session, not sent by design, is not a problem (the problem of
a refused session goes when its day is past). An e-mail from the coach's address that the
receiving server did not authenticate is not notified, only logged: coachbox does not know it
came from the coach.

## Notifications

With `COACHBOX_HA_URL` and the secret `coachbox_ha_notify_token` (a long-lived access token of
Home Assistant), each new problem is sent **once** to the Home Assistant service
`COACHBOX_HA_NOTIFY_SERVICE`, `notify.notify` by default, in the format of the
[Companion App](https://companion.home-assistant.io/docs/notifications/notifications-basic/):

```http
POST /api/services/notify/notify
{"title": "coachbox", "message": "<the reason>",
 "data": {"group": "coach", "tag": "coach", "push": {"interruption-level": "active"}}}
```

- `title`: `COACHBOX_HA_NOTIFY_TITLE`.
- `group` « coach » groups coachbox's notifications; `tag` « coach » makes a new problem
  replace the last one shown.
- `push.interruption-level` « active »: with a sound. coachbox has no rule of its own for the
  night: point `COACHBOX_HA_NOTIFY_SERVICE` at a notification intermediary for that.

The problems notified are kept in the state (`notified`): no duplicate, even after a restart. A
new reason for the same problem is notified again. A notification that fails (Home Assistant
unreachable) is tried again at the next pass. Without both settings, nothing is notified.

## `GET /health`

Port 8000, no token, no outside call. Made for an HTTP probe (Uptime Kuma, for example) that
expects 200.

| Status | When |
|---|---|
| 200 | The last pass went through. |
| 503 | The last pass failed, or no pass has finished for more than an hour. |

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
| `problem` | `null`, or the reason for 503, in French (next table). |
| `garmin` | `null` when nothing goes to Garmin: no Home Assistant, `COACHBOX_GARMIN=false`, or no Garmin integration loaded at the last pass ([Garmin](garmin.md#without-the-integration)); also before the first pass. Otherwise an object (below). |
| `garmin.synced` | End of the last pass after which Garmin matched the sessions: nothing left to send. `null` before the first. |
| `garmin.error` | The last Garmin error, in French, without the session it concerns ([Garmin](garmin.md#failures)). It stays after a later pass succeeds. |
| `garmin.error_at` | The time of `garmin.error`. |

Compare `garmin.error_at` with `garmin.synced` to know whether the error is still current.

### `problem` messages

| Message | Meaning |
|---|---|
| « La passe a échoué (<exception>). » | The pass failed, for example the mailbox is unreachable. The traceback is in the log. |
| « Claude n'a pas pu lire un e-mail du coach : <reason>. » | No valid report for an e-mail. The reason: « accès à l'API Claude refusé (clé) », « crédit ou plafond de l'API Claude épuisé », « limite de l'API Claude atteinte », « API Claude injoignable », « erreur de l'API Claude <status> », « refus de Claude », « réponse hors du schéma », « réponse coupée », « aucune réponse finale », « lecture de plus de 5 minutes ». |
| « Le planning est injoignable (<reason>). » | Tempo did not answer. |
| « Aucune passe terminée depuis plus d'une heure. » | No pass has finished for more than an hour (twice the interval). |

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
  the sessions is unknown (<exception>: <message>): each on its own day`
  ([Garmin](garmin.md#the-day-sent-to-garmin)).
