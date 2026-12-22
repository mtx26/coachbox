# coachbox

[![Release](https://img.shields.io/github/v/release/mtx26/coachbox)](https://github.com/mtx26/coachbox/releases/latest)
[![CI](https://github.com/mtx26/coachbox/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/mtx26/coachbox/actions/workflows/ci.yml?query=branch%3Amain)
[![Python 3.13](https://img.shields.io/badge/Python-3.13-3776AB.svg)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

coachbox is a running-coach service. It reads a coach's training e-mails with Claude, keeps each
session as a structured session (warm-up, repeated blocks, pace or heart rate, recovery,
cool-down), and sends it to the [Tempo](https://github.com/mtx26/Tempo) planner and to Garmin
Connect, which puts it on the watch. [Lia](https://github.com/mtx26/Lia), a conversational
assistant for Home Assistant, and claude.ai create, change and delete sessions with the same
tools.

coachbox is independent of Tempo: it is a client of Tempo's API, with its own token, like any
other service, and the only sender of Tempo's source `coach`.

```mermaid
flowchart LR
    mail[Coach's e-mails] -->|IMAP, read only| coachbox
    coachbox -->|Claude API, coachbox's MCP tools| claude[Claude]
    lia[Lia] -->|MCP: same tools| coachbox
    ai[claude.ai] -->|MCP through the MCP gate: same tools| coachbox
    coachbox -->|create_event, delete_event, list_activities| tempo[Tempo]
    coachbox -->|workout services, runs done; best effort| hag[Home Assistant: Garmin Connect integration]
    hag --> garmin[Garmin Connect, then the watch]
    coachbox -->|problems, once| ha[Phones, through Home Assistant]
```

## Features

- **Reads the coach's e-mails**: only the coach's exact address, authenticated by the receiving
  server; IMAP, read only.
- **Structured sessions** checked by strict schemas: what Claude is unsure of stays empty.
- **Planner and watch**: each session goes to Tempo and, through Home Assistant's Garmin Connect
  integration, to Garmin Connect.
- **Runs done**: the runs Garmin has are linked to the sessions of their day, for Lia and
  claude.ai.
- **MCP server**: Lia and claude.ai see and edit the same sessions.
- **Monitoring**: a `/health` probe, and each problem notified once to the chosen phones.

## Requirements

- A Docker host.
- An IMAP mailbox that receives the coach's e-mails.
- A [Claude API](https://platform.claude.com/settings/keys) key.
- A [Tempo](https://github.com/mtx26/Tempo) server and its API token.
- Optional: Home Assistant, for the notifications and Garmin Connect.

## Install

coachbox runs as one Docker service. The CI publishes the image `ghcr.io/mtx26/coachbox:<version>`:
pin a version, mount a named volume on `/state` and run with `read_only: true`. Settings are
`COACHBOX_*` variables and `coachbox_*` Docker secrets:
[docs/configuration.md](docs/configuration.md).

For Garmin, add the Garmin account in Home Assistant's Garmin Connect integration; coachbox
uses it with `COACHBOX_HA_URL` and its Home Assistant token
([docs/garmin.md](docs/garmin.md#set-up)).

[![Add the Garmin Connect integration to My Home Assistant.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=garmin_connect)

## Use

- **Coach's e-mails:** nothing to do. A pass every `COACHBOX_POLL_INTERVAL` reads the new ones.
- **Lia and claude.ai:** connect them to `http://<host>:8000/mcp`. The tools:
  [docs/mcp.md](docs/mcp.md).
- **Monitoring:** probe `http://<host>:8000/health`; it answers 200 when the last pass went
  through. Each problem is notified once to the phones set, through Home Assistant.

## Documentation

Strings that coachbox emits (problems, `/health` messages, MCP tool errors, the sessions' text
in Tempo) are in `COACHBOX_LANGUAGE`, French by default. The docs quote the French ones, between
« ». The MCP tools' descriptions, read by models, stay in French.

| Document | Kind | Content |
|---|---|---|
| [How it works](docs/how-it-works.md) | Explanation | One pass: the mailbox, Claude and its tools, the state. |
| [Sessions](docs/sessions.md) | Reference | The structured session and its duration. |
| [Tempo](docs/tempo.md) | Reference | What Tempo receives, fixed or flexible. |
| [Garmin](docs/garmin.md) | Reference and how-to | Set up through Home Assistant, the workouts, the day sent, the runs done, failures. |
| [MCP server](docs/mcp.md) | Reference | The tools of Lia and claude.ai. |
| [Monitoring](docs/monitoring.md) | Reference | Problems, notifications, `/health`, log lines. |
| [Configuration](docs/configuration.md) | Reference | Variables, secrets, files, ports, network. |
| [Operations](docs/operations.md) | How-to | Deploy, upgrade, read everything again, roll back. |
| [Development](docs/development.md) | How-to | Run the checks, release, add an e-mail type. |
| [Software model](docs/model/README.md) | Explanation | UML diagrams of the code, by 4+1 view. |

## Support

Report bugs and ask questions in [GitHub issues](https://github.com/mtx26/coachbox/issues).

## License

coachbox is released under the [MIT License](LICENSE).
