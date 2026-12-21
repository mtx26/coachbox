# Garmin

coachbox turns each session into a running workout of Garmin Connect, schedules it on its day
in the Garmin calendar, then sends the calendar to the watch, where the workout can be followed
step by step.

It uses [python-garminconnect](https://github.com/cyberjunky/python-garminconnect) 0.3.22,
pinned, with its typed workout models (extra `workout`). It runs inside coachbox, without a
third party. The library is unofficial: it acts as Garmin's mobile app, and Garmin may block it
for a while. Sending to Garmin is therefore **best effort**: a Garmin failure never holds back
the saving of a session nor what Tempo receives.

## When

At the end of each pass, after [Tempo](tempo.md): every 30 minutes, or at once with
`check_mail`. A session saved or deleted in conversation reaches Garmin at the next pass; the
conversation never waits for Garmin.

coachbox logs in to Garmin only when there is something to send.

## What is sent

Every session with a day ([below](#the-day-sent-to-garmin)), training or race, whose day is
today or later. A session whose day is past is neither sent nor changed in Garmin.

### Workout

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

Steps and repeat groups are numbered in order (`stepOrder`).

### The day sent to Garmin

The session's own day: the date of a fixed session, the suggested day of a flexible one
([Tempo](tempo.md#the-element)). A training known only by its week has no day: it is not sent.

Tempo may place a flexible session on another day, but coachbox cannot read where yet. Once
Tempo exposes it ([Tempo#42](https://github.com/mtx26/Tempo/issues/42)), Garmin will receive
the day Tempo placed the session on. The rule is the function `day` in `coachbox/garmin.py`.

### To the watch

When a pass created, changed or moved a workout in the calendar, coachbox asks Garmin to send
the scheduled workouts to the devices (`send_scheduled_workouts_to_devices`).

## No duplicates

The state keeps, for each session id (`garmin` in `/state/state.json`): the workout id
(`workout_id`), the workout last sent, and its calendar entry (`schedule_id`, `day`).

- **New session:** the workout is uploaded, then scheduled on its day.
- **Unchanged session:** nothing is sent.
- **Changed session:** its workout is replaced in place (same id), then moved if its day
  changed.
- **Deleted or cancelled session**, or one that no longer has a day: its calendar entry is
  removed, then its workout deleted. Already gone from Garmin: done.

The state is saved after each answer of Garmin. A failure half-way keeps what was done: the
next pass goes on from there and never uploads the workout twice.

## Login

coachbox logs in with tokens kept in the state volume: `/state/garmin/garmin_tokens.json`
(mode 0600, in a 0700 directory), next to the state file and covered by its backup. The library
writes them and refreshes them by itself.

### First login, by hand

Run in the coachbox container, as its own user (the default of `docker exec`):

```sh
docker exec -it <container> python -m coachbox garmin-login
```

- The e-mail and the password come from the secrets `coachbox_garmin_email` and
  `coachbox_garmin_password` when they are set. Otherwise the command asks
  « Adresse e-mail Garmin : » and « Mot de passe Garmin : » (without echo).
- When Garmin wants an MFA code, it asks « Code MFA Garmin : ».
- It writes only the tokens and prints « Garmin : connecté, jetons enregistrés dans
  /state/garmin. ». The password and the code are never written to disk or to the logs.
- On failure it prints « Garmin : échec de la connexion (<exception>). » and exits with
  status 1.

With valid tokens already there, the command keeps them; it still asks for what the secrets
do not give.

The next pass sends what waits.

### By itself

When Garmin refuses the tokens and both secrets are set, coachbox logs in again with the e-mail
and password, and the library saves the new tokens.

No one can type an MFA code during a pass. When Garmin asks for one, refuses the password, or
there are no secrets, coachbox needs the [login by hand](#first-login-by-hand) again:

- the problem is notified once ([Monitoring](monitoring.md#problems)):
  « Garmin demande une connexion à la main (jetons refusés, ou code MFA) : lancer docker exec
  -it <conteneur coachbox> python -m coachbox garmin-login. Les séances partent ensuite à la
  passe suivante. »;
- `/health` shows it in `garmin.error`;
- until a login works again, coachbox tries the tokens alone: Garmin does not send an MFA code
  every 30 minutes, and a refused password is not tried again.

### Without an account

Without the secrets and without tokens, coachbox sends nothing to Garmin. It logs one line,
once, and `/health` shows `"garmin": null`.

## Failures

A Garmin failure never blocks the session, Tempo or the HTTP status of `/health`. It fills the
`garmin` field of `/health` ([Monitoring](monitoring.md#get-health)) and the log; only a login
needed by hand is notified.

| `garmin.error` | When | Then |
|---|---|---|
| « Garmin est injoignable (<reason>) : nouvel essai à la prochaine passe. » | The login failed: network, Garmin down or blocking the client. | Everything waits for the next pass. |
| « Envoi d'une séance à Garmin impossible (<reason>) : nouvel essai à la prochaine passe ; la séance est dans le journal. » | Garmin refused or failed a call for one session. | The other sessions go on; this one is tried again at the next pass. |
| « Retrait d'une séance de Garmin impossible (<reason>) : nouvel essai à la prochaine passe ; la séance est dans le journal. » | Removing a workout failed. | Tried again at the next pass. |
| « Envoi des entraînements à la montre impossible (<reason>) ; ils sont dans le calendrier Garmin. » | The send to the devices failed. | Sent again with the next change. |
| The login problem above | A login by hand is needed. | [By itself](#by-itself). |

`<reason>` is the HTTP status (`HTTP 503`), else the name of the exception; never the text
Garmin answered. `/health` is open to anyone: its messages never name a session (title, day
or id). The log line of the failure gives the session's id and day
([Monitoring](monitoring.md#logs)).

If Garmin blocks the library durably, the planned fallback is intervals.icu (decision of 21/12,
#1). It is not implemented.

## Library calls

| Call | For |
|---|---|
| `Garmin(email, password)`, `login(tokenstore)` | The login of a pass: tokens, else the secrets, without MFA. |
| `Garmin(email, password, prompt_mfa=…)`, `login(tokenstore)`, `client.dump(tokenstore)` | `garmin-login`. |
| `upload_running_workout` | A new workout (`RunningWorkout`). |
| `update_workout` | A changed workout, in place. |
| `schedule_workout`, `reschedule_workout` | Its calendar entry, then its moves. |
| `unschedule_workout`, `delete_workout` | A removed session. |
| `send_scheduled_workouts_to_devices` | The calendar to the watch. |
