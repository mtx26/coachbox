# Operations

How-to guides for running coachbox.

## Deploy

- Image `ghcr.io/mtx26/coachbox`, built and published by the CI (`.github/workflows/ci.yml`)
  after the checks: on `main` (`edge`, `sha-<short>`) and on a tag `vX.Y.Z` (`X.Y.Z`,
  `latest`). `latest` is always the latest release.
- The image runs as a non-root user (uid 10003) and is made for a read-only root: only the
  volume `/state` is written.
- One service in a Docker stack (Swarm or Compose): the image pinned on a version, the
  `COACHBOX_*` variables and the `coachbox_*` Docker secrets
  ([Configuration](configuration.md)), a named volume on `/state`, and `read_only: true`.
- The HTTP probe targets `http://<host>:<published port>/health`
  ([Monitoring](monitoring.md#get-health)).
- A tag `vX.Y.Z` is the image's version: the CI checks it against `pyproject.toml`.

## Connect Garmin

1. Add the Garmin account in Home Assistant's Garmin Connect integration
   ([Garmin](garmin.md#set-up)).
2. Deploy coachbox 0.9.0 or later, with `COACHBOX_HA_URL` and the secret
   `coachbox_ha_notify_token`.
3. The next pass sends the sessions of today and later. Check `garmin` in `/health`, then the
   Garmin calendar and the watch.

When coachbox notifies that the integration needs an action, repair it in Home Assistant
(Settings > Devices & services > Garmin Connect, which the notification opens): the next pass
sends what waits, and the notification is cleared.

## Read everything again

Stop the service and delete the state file. The e-mails of the last `COACHBOX_LOOKBACK_DAYS` (sent since
`COACHBOX_SINCE` if it is set) are read again, and their sessions get the same ids
([Session ids](how-it-works.md#session-ids)): Tempo updates those it already has. Three cases
still need a correction by hand, in Tempo's conversation:

- a session first read by coachbox 0.14.1 or earlier had another id: it is doubled;
- a session whose first e-mail is too old to be read again, or was moved from a day now past, is
  doubled when a later e-mail gives it again;
- what was said to coachbox in conversation is lost: its new sessions stay in Tempo only, and a
  coach's session it changed or deleted comes back as the coach wrote it.

The Garmin record goes with the state: delete coachbox's workouts in Garmin Connect too, or they will be doubled.

## Roll back

A version before 0.9.0 sends nothing to Garmin through Home Assistant and drops the Garmin
record when it writes the state: coming back to 0.9.0 then creates the Garmin workouts again
(delete the old ones in Garmin Connect). Keep a copy of the state.

### To 0.5.0 (Gemini)

0.5.0 does not read the state of the following versions (the steps of the sessions). It needs
the secret `coachbox_gcp_credentials` and `COACHBOX_VERTEX_PROJECT_ID`, left in the stack until
Claude is checked on real e-mails and ignored since 0.7.0; it ignores
`coachbox_anthropic_api_key`. With the service stopped, convert the state, then deploy 0.5.0:

```sh
jq '.sent as $sent | .sessions |= with_entries(.value |= del(.blocks) + {replaces: null} | .value += ($sent[.key].element // {} | {notes, duration_minutes} | del(..|nulls)))' state.json > state.0.5.json && mv state.0.5.json state.json
```

Each session keeps the notes and the duration Tempo received (the steps as text, the computed
duration): 0.5.0, which sends them as they are, sends again only a fixed training, once,
flexible on its suggested day and time. The steps are lost in coachbox, as are those of a
session Tempo never received. 0.5.0 ignores the origin (`said`): back on a later version, every
session has the origin `coach`.
