# coachbox

coachbox is my personal running-coach service. It reads the coach's e-mails with Claude, keeps
each session as a structured session (warm-up, repeated blocks, pace or heart rate, recovery,
cool-down), and sends it to my planning, Tempo, and to Garmin Connect, which puts it on my watch.
Lia, the household assistant, and claude.ai create, change and delete sessions with the same
tools.

coachbox is independent of Tempo: it is a client of Tempo's API, with its own token, like any
other service, and the only sender of Tempo's source `coach`.

```mermaid
flowchart LR
    mail[Coach's e-mails] -->|IMAP, read only| coachbox
    coachbox -->|Claude API, coachbox's MCP tools| claude[Claude]
    lia[Lia] -->|MCP: same tools| coachbox
    ai[claude.ai] -->|MCP through the MCP gate: same tools| coachbox
    coachbox -->|create_event, delete_event| tempo[Tempo]
    coachbox -->|workout services, best effort| hag[Home Assistant: Garmin Connect integration]
    hag --> garmin[Garmin Connect, then the watch]
    coachbox -->|problems, once| ha[Phones, through Home Assistant]
```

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

- **Coach's e-mails:** nothing to do. A pass every 30 minutes reads the new ones.
- **Lia and claude.ai:** connect them to `http://<host>:8000/mcp`. The tools:
  [docs/mcp.md](docs/mcp.md).
- **Monitoring:** probe `http://<host>:8000/health`; it answers 200 when the last pass went
  through. Each problem is notified once to the phones set, through Home Assistant.

## Documentation

Strings that coachbox emits (problems, `/health` messages, MCP tool descriptions and errors)
are in French. The docs quote them exactly, between « ».

| Document | Kind | Content |
|---|---|---|
| [How it works](docs/how-it-works.md) | Explanation | One pass: the mailbox, Claude and its tools, the state. |
| [Sessions](docs/sessions.md) | Reference | The structured session and its duration. |
| [Tempo](docs/tempo.md) | Reference | What Tempo receives, fixed or flexible. |
| [Garmin](docs/garmin.md) | Reference and how-to | Set up through Home Assistant, the workouts, the day sent, failures. |
| [MCP server](docs/mcp.md) | Reference | The tools of Lia and claude.ai. |
| [Monitoring](docs/monitoring.md) | Reference | Problems, notifications, `/health`, log lines. |
| [Configuration](docs/configuration.md) | Reference | Variables, secrets, files, ports, network. |
| [Operations](docs/operations.md) | How-to | Deploy, upgrade, read everything again, roll back. |
| [Development](docs/development.md) | How-to | Run the checks, release, add an e-mail type. |

## License

The source code of coachbox is published under the [MIT license](LICENSE). Copyright (c) 2026
Matis Gillet.
