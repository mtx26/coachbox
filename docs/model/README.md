# Software model

A small model of coachbox for whoever changes its code: what calls what, what a pass does and
what the state file holds. Its four models follow Kruchten's 4+1 views.

| Model | 4+1 view | Diagram |
|---|---|---|
| Architectural | Development, physical | [Modules](architecture.md); context: [README](../../README.md) |
| Structural | Logical | None: the classes that matter are the persistent models ([Data](data.md)) and one per outside service ([Modules](architecture.md)). |
| Dynamic | Process | [Sequence of a pass](behaviour.md) |
| Data | Persistent data | [State file](data.md) |

The diagrams use the code's names. `tests/test_model_sync.py` keeps them in sync: the names in
backticks exist in the code, the calls of the sequence exist, the module arrows are the imports,
the state diagram has exactly the fields of `State`, and, in the CI, every diagram renders.
