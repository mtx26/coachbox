# Architecture

The architectural model: the modules of the package `coachbox` and their dependencies
(development view), then where coachbox runs and what it reaches (physical view). The context
view, coachbox with its neighbours and the calls between them, is the diagram of the
[README](../../README.md).

## Modules

One package, `src/coachbox`, grouped here by role. An arrow is an import. `texts` (the strings
coachbox emits, in `COACHBOX_LANGUAGE`) is imported by most modules: its arrows are left out.

```mermaid
flowchart TD
    main["#95;#95;main#95;#95;: settings, passes loop, HTTP server"]
    subgraph entry [MCP and HTTP]
        server
    end
    subgraph core [Pass and changes]
        service
        coach
        session
    end
    subgraph adapters [Outside services]
        mail["mail: IMAP"]
        claude["claude: Claude API"]
        tempo["tempo: Tempo API"]
        garmin["garmin: Garmin through Home Assistant"]
        runs["runs: runs through Home Assistant"]
        notify["notify: phones through Home Assistant"]
    end
    main --> server
    main --> service
    main --> coach
    main --> adapters
    server --> service
    server --> session
    server --> tempo
    server --> garmin
    server --> runs
    service --> coach
    service --> session
    service --> adapters
    coach --> mail
    coach --> session
    tempo --> coach
    garmin --> session
    garmin --> tempo
    garmin -. "State, type only" .-> service
    runs -. "State, type only" .-> service
```

`service` imports every adapter: the pass calls them in turn
([Sequence of a pass](behaviour.md#sequence-of-a-pass)). `garmin` and `runs` name
`service.State` only for the type checker, so the import cycle never runs.

## Deployment

coachbox is one Docker container, `ghcr.io/mtx26/coachbox:<version>`, read-only, running
`python -m coachbox` as a non-root user. Its only writable path is the named volume on `/state`;
its secrets are Docker secrets in `/run/secrets` ([Configuration](../configuration.md)).

```mermaid
flowchart LR
    subgraph host [Docker host]
        subgraph container [coachbox container]
            proc["python -m coachbox, port COACHBOX_PORT"]
        end
        volume[("/state volume: state.json")]
        secrets[/"Docker secrets: coachbox_*"/]
        proc --- volume
        secrets --> proc
    end
    subgraph clients [MCP clients and probe]
        lia[Lia]
        gate["MCP gate, for claude.ai"]
        probe[Monitoring probe]
    end
    subgraph tempohost [Tempo]
        tempoapi[Tempo API]
    end
    subgraph hahost [Home Assistant]
        haapi["REST API: Garmin Connect integration, notify.mobile_app_*"]
    end
    subgraph internet [Internet]
        imap[Mail server]
        anthropic[Claude API]
        garminc[Garmin Connect]
    end
    lia -->|"/mcp, bearer token"| proc
    gate -->|"/mcp, bearer token"| proc
    probe -->|"GET /health"| proc
    proc -->|"IMAPS, read only"| imap
    proc -->|HTTPS| anthropic
    proc -->|"POST /v1/operations"| tempoapi
    proc -->|"REST, long-lived token"| haapi
    haapi --> garminc
```

coachbox never calls Garmin itself: Home Assistant keeps the Garmin account and its tokens.
Publish the port outside the stack only for the probe.
