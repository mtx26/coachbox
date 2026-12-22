# Garmin

coachbox turns each session into a running workout of Garmin Connect and schedules it in the
Garmin calendar on the day Tempo placed it on. Garmin's own calendar sync then brings it to the
watch, where the workout can be followed step by step. It then reads the runs Garmin has back
and shows each session as done or not ([Runs done](#runs-done)).

coachbox does not log in to Garmin. It goes through the
[Garmin Connect integration](https://github.com/cyberjunky/home-assistant-garmin_connect) of
Home Assistant (3.1.3): the owner adds their Garmin account there, and coachbox calls the
integration's workout services with its Home Assistant token. Sending to Garmin is
**best effort**: a failure never holds back the saving of a session nor what Tempo receives.

## Set up

1. In Home Assistant, install the integration « Garmin Connect » (HACS), then add the Garmin
   account: e-mail, password and, when Garmin asks, the MFA code.

   [![Add the Garmin Connect integration to My Home Assistant.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=garmin_connect)

2. Give coachbox Home Assistant's URL and a long-lived access token
   ([Configuration](configuration.md)): `COACHBOX_HA_URL` and the secret
   `coachbox_ha_notify_token`, the same as for the notifications. The token's user needs no
   administrator rights: the workout services and the sensors are open to any user.
   `COACHBOX_GARMIN` stays `true` (the default).
3. The next pass sends the sessions of today and later. Check `garmin` in `/health`
   ([Monitoring](monitoring.md#get-health)), then the Garmin calendar and the watch.

Home Assistant keeps the Garmin tokens and refreshes them. When Garmin wants a new login, Home
Assistant asks its owner to re-authenticate (Settings > Devices & services); coachbox notifies
it too ([Failures](#failures)).

### Without the integration

At each pass, coachbox asks Home Assistant whether the integration `garmin_connect` is loaded
(`GET /api/config`, its `components`). When it is not, coachbox sends nothing to Garmin: no
error, one log line, once, and `"garmin": null` in `/health`. Once the account is added in Home
Assistant, the next pass sends what waits.

Without `COACHBOX_HA_URL` and the token, or with `COACHBOX_GARMIN=false`, coachbox never asks:
nothing is sent and `/health` shows `"garmin": null`.

## When

At the end of each pass, after [Tempo](tempo.md): every `COACHBOX_POLL_INTERVAL` minutes, or at once with
`check_mail`. A session saved or deleted in conversation reaches Garmin at the next pass; the
conversation never waits for Garmin. Each pass first reads, in one call, where Tempo placed the
sessions ([below](#the-day-sent-to-garmin)).

coachbox calls the workout services only when there is something to send.

## What is sent

Every session with its day, training or race, whose day in Garmin
([below](#the-day-sent-to-garmin)) is today or later. A session whose day is past is neither
sent nor changed in Garmin.

### Workout

The integration takes Garmin's workout JSON. coachbox builds it with the typed workout models of
[python-garminconnect](https://github.com/cyberjunky/python-garminconnect) 0.3.22 (extra
`workout`, pinned), used only for these models: `RunningWorkout.to_dict()` is what is sent.

| Session | Garmin workout |
|---|---|
| `title` | Its name (`workoutName`). Sport: running. |
| `notes` | Its description; none when empty. |
| A block with `repeat` 1 | Its steps, in order. |
| A block with `repeat` n > 1 | A repeat group (`RepeatGroup`) of n iterations. |
| Step `type` | The step type (`stepTypeKey`): `warmup`, `interval`, `recovery`, `rest`, `cooldown`, `other`. |
| Step `seconds` | End condition `time`. |
| Step `meters` | End condition `distance`. |
| Neither | End condition `lap.button`. |
| Step `pace` | Target `pace.zone`: a speed range in m/s (`pace_to_mps`), the slowest pace as the lower limit. |
| Step `heart_rate` | Target `heart.rate.zone`, a custom range in beats per minute. With a pace too, it is the second target. |
| Step `description` | The step's description. |
| No `blocks` | One step `other`: the stated duration (`time`), else until the Lap button. |
| [Duration](sessions.md#duration) | The estimated duration; 0 when unknown. |

Steps and repeat groups are numbered in order (`stepOrder`). Garmin receives meters and m/s
whatever `COACHBOX_DISTANCE_UNIT`: the watch shows them in its own unit.

### The day sent to Garmin

The day Tempo placed the session on. The coach's days are preferences: with
`COACHBOX_COACH_DAYS=flexible`, Tempo may place a training on another day of its week
([Tempo](tempo.md#the-element)). When Tempo moves it, the next pass moves it in Garmin too:
unscheduled, then scheduled on the new day.

- **Read once per pass**, before sending: `list_activities` filtered by the source `coach`
  ([Tempo](tempo.md#where-tempo-placed-a-session)). The day is the date, in `COACHBOX_TIMEZONE`,
  of the session's start in Tempo.
- **A fixed session** (its day, time and duration) keeps its own day: Tempo never moves it.
  With `COACHBOX_COACH_DAYS=fixed`, Tempo places every training on its own day.
- **A session done or missed** in Tempo stays on the day it was planned.
- **Fallback: the session's own day** (the suggested day of a flexible one), when Tempo has not
  placed it (a training « to confirm », without duration), or when Tempo refuses the read (403
  or 422) until [Tempo#42](https://github.com/mtx26/Tempo/issues/42) lets coachbox's token
  read its own elements.
- **Tempo unreachable, or its answer not understood:** a session already in the Garmin
  calendar keeps its day there, so that nothing goes back to its own day and forth again; a
  session never scheduled goes on its own day.
- **A training known only by its week** has no day of its own: it is not sent.

When Tempo cannot say where it placed the sessions, the log says it once per cause; it is
neither a `/health` error nor notified. The rule is the function `day` and `Sync._placed` in
`coachbox/garmin.py`; Tempo's answer is read by `placements` in `coachbox/tempo.py`.

### To the watch

The integration has no service to send workouts to a device. A scheduled workout reaches the
watch through Garmin's calendar sync, like any workout of the Garmin calendar.

## No duplicates

The state keeps, for each session id (`garmin` in `/state/state.json`): the workout id
(`workout_id`), the workout last sent, and its calendar entry (`schedule_id`, `day`).

- **New session:** the workout is created, then scheduled on its day, by two calls: the
  workout id is saved in between.
- **Unchanged session:** nothing is sent.
- **Changed session:** its workout is replaced in place (same id, its calendar entry stays);
  if its day changed (in coachbox or in Tempo), it is unscheduled, then scheduled on the new
  day.
- **Deleted or cancelled session**, or one that no longer has a day: its workout is deleted,
  with its calendar entry.

What is already gone from Garmin (removed by hand in Garmin Connect) counts as done when
coachbox unschedules or deletes it.

The state is saved after each answer. A failure half-way keeps what was done: the next pass
goes on from there and never creates the workout twice. One case is left: a creation whose
answer never comes (the call is cut after `COACHBOX_GARMIN_TIMEOUT`, 3 minutes by default) may
have created the workout, unknown to coachbox, which creates it again at the next pass.

## Runs done

At the end of each pass, coachbox reads the runs that Home Assistant's Garmin Connect
integration has read from Garmin, and links each one to the session of its day. Lia and
claude.ai see it in `coach_sessions` (`done`, `run`: [MCP server](mcp.md#coach_sessions)).
Nothing is sent to Tempo (decision of 22/12, #8).

coachbox reads the integration's sensor « Last activities »
(`GET /api/states/sensor.garmin_connect_last_activities`, its attribute `last_activities`): the
latest 10 activities, any sport, with their start, duration and distance. The integration
refreshes it from Garmin at its own interval; coachbox reads it every `COACHBOX_POLL_INTERVAL`,
and at once with `check_mail`. Neither reaches Garmin: the sensor is Home Assistant's.

**The day is the only key.** The integration keeps only the main fields of an activity, not
the workout it followed, so the workout sent to Garmin cannot tell which run was its own.

- **Runs:** the activities whose type is a running one (`running`, `trail_running`,
  `treadmill_running`, `track_running`, `virtual_run`…: a type containing `run`). Any other
  sport is left out.
- **Day of a run:** the date of its start in `COACHBOX_TIMEZONE`.
- **Day of a session:** its day in the Garmin calendar, where the watch offered it (the day
  Tempo placed it on, [above](#the-day-sent-to-garmin)), else its own day.
- **Sessions looked at:** those whose day is in the last `COACHBOX_GARMIN_RUNS_DAYS` (7 by
  default), today included. A run synced late is linked once it comes.
- **Several on a day:** the runs of the day, by start, go to its sessions in the order of
  their time, those without a time last. A run already linked is never linked again.

| `done` | `run` | When |
|---|---|---|
| `true` | The run: `id` (Garmin's activity id), `start` (local, with its offset), `minutes`, `km` (`mi` with `COACHBOX_DISTANCE_UNIT=mi`) | A run of its day is linked. |
| `false` | `null` | Its day is past and no run of that day was left for it. |
| `null` | `null` | Not known: its day is today without a run yet, or to come, or older than the window when coachbox looked; or the sensor could not be read. |

A linked run stays linked, even once it leaves the sensor's latest 10 activities, until the
session is deleted or its day changes. The state keeps it (`runs` in `/state/state.json`).

The sensor unreadable (Home Assistant unavailable, the integration not loaded or its entity
renamed, an answer not understood): nothing changes, and the log says it once per cause. It is
neither a `/health` error nor notified: the runs are shown only.

## Failures

A failure never blocks the session, Tempo or the HTTP status of `/health`. It fills the
`garmin` field of `/health` ([Monitoring](monitoring.md#get-health)) and the log. Only an
integration that needs its owner is notified; a failure that the next pass may not meet is not.
Tempo unable to say where it placed the sessions is not a failure
([above](#the-day-sent-to-garmin)).

| `garmin.error` | When | Then |
|---|---|---|
| « Appel à Home Assistant impossible (<reason>) : nouvel essai à la prochaine passe. » | Home Assistant did not answer, or refused coachbox's token. | Everything waits for the next pass. |
| « Envoi d'une séance à Garmin impossible (<reason>) : nouvel essai à la prochaine passe ; la séance est dans le journal. » | Garmin, or Home Assistant, failed a call for one session. | The other sessions go on; this one is tried again at the next pass. |
| « Retrait d'une séance de Garmin impossible (<reason>) : nouvel essai à la prochaine passe ; la séance est dans le journal. » | Deleting a workout failed. | Tried again at the next pass. |
| « L'intégration Garmin Connect de Home Assistant demande une action (compte à reconnecter, ou intégration non configurée ou non chargée) : Paramètres > Appareils et services > Garmin Connect. Les séances partent ensuite vers Garmin à la passe suivante. » | The integration needs its owner (below). | Notified once ([Monitoring](monitoring.md#problems)); the pass stops sending. The problem goes after a pass without it. |

The integration needs its owner when Home Assistant answers:

- 400 with a reason (a `ServiceValidationError`): no Garmin account configured, the
  integration not loaded (its login failed when Home Assistant started), or several accounts;
- 500 whose message says that Garmin refused the integration's tokens (`re-login required`,
  `Not authenticated`): re-authenticate in Home Assistant.

`<reason>` is the HTTP status (`HTTP 500`), else the name of the exception; never the message
of Home Assistant or Garmin. `/health` is open to anyone: its messages never name a session
(title, day or id). The log line of the failure gives the session's id and day, and Home
Assistant's message ([Monitoring](monitoring.md#logs)).

## Service calls

`POST /api/services/garmin_connect/<service>`, with `?return_response` for an answer:

| Service | Data | For |
|---|---|---|
| `create_workout` | `workout` | A new workout; answers `workout_id`. |
| `schedule_workout` | `workout_id`, `date` | Its calendar entry; answers `schedule_id`. |
| `update_workout` | `workout_id`, `workout` | A changed workout, in place. |
| `unschedule_workout` | `schedule_id` | A workout moved to another day. |
| `delete_workout` | `workout_id` | A removed session, with its calendar entries. |

A call may take a while: the integration calls Garmin, then refreshes its activity data (up to
60 s) before it answers. coachbox waits up to `COACHBOX_GARMIN_TIMEOUT` (180 s by default).
