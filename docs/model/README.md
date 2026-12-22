# Software model

A simplified model of coachbox, for whoever changes its code: how a coach's e-mail becomes a
session in Tempo and on the watch, and what Lia and claude.ai can change. It has the four models
of a software model, arranged by the 4+1 views of Philippe Kruchten: each view answers the
questions of one reader, and the views meet in the same names.

| Model | 4+1 view | Diagrams |
|---|---|---|
| Architectural | Development, physical | [Modules](architecture.md#modules), [Deployment](architecture.md#deployment); context: [README](../../README.md) |
| Structural | Logical | [Main classes](structure.md) |
| Dynamic | Process, scenarios (+1) | [Use cases](behaviour.md#use-cases) with [UC1](behaviour.md#uc1-read-the-coachs-e-mails) and [UC4](behaviour.md#uc4-save-a-session), [Sequence of a pass](behaviour.md#sequence-of-a-pass), [Life of a coach's e-mail](behaviour.md#life-of-a-coachs-e-mail), [Decision of a change](behaviour.md#decision-of-a-change) |
| Data | Persistent data | [State file](data.md#state-file) |

- Architectural model: development view (modules and their dependencies) and physical view
  (container, volume, outside services).
- Structural model: logical view (the main classes of the code).
- Dynamic model: process view (sequence, states, activity, the two threads) and scenarios (use
  cases and their descriptions).
- Data model: the persistent data (the JSON state file), who writes and reads it.

The names in the diagrams are those of the code (modules, classes, functions, MCP tools, state
keys), so that the model and the code stay one.
