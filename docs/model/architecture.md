# Architecture

The context, coachbox and the services it calls, is the diagram of the [README](../../README.md).
coachbox runs as one read-only Docker container with a `/state` volume
([Configuration](../configuration.md)). Below, the modules of `src/coachbox`: an arrow is an
import; `texts`, imported by most, is left out.

```mermaid
flowchart TD
    %% sync: imports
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
