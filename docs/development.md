# Development

How-to guides for working on coachbox. You need Python 3.13 and
[uv](https://docs.astral.sh/uv/) (the version the `Dockerfile` copies).

## Run the checks

```sh
uv sync
uv run ruff format --check .
uv run ruff check .
uv run mypy src tests
uv run pytest -q
```

The CI runs the same checks on every push and pull request. On a pull request it also builds the
image, without publishing it, and loads every module there: a dependency declared only for
development is missing in the image. The tests call no real service:

- the Claude API is simulated: `tests/fake_claude.py` replays tool calls and answers through
  `httpx2.MockTransport`;
- Tempo's API is simulated: `tests/fake_tempo.py` answers the writes and `list_activities`,
  refused as before Tempo#42 or answered as Tempo#42 decided;
- the IMAP server and Home Assistant are simulated;
- Home Assistant's Garmin Connect integration is simulated: `tests/fake_ha.py` answers
  `GET /api/config`, the workout services and the sensor « Last activities » as Home Assistant
  does, errors included. No test calls Home Assistant or Garmin.

Sessions and e-mails in the tests are invented.

## Release a version

1. Set the version in `pyproject.toml`, e.g. `version = "0.9.1"`, and run `uv lock`.
2. Merge into `main`.
3. Tag the merge commit and push the tag:

   ```sh
   git tag v0.9.1
   git push origin v0.9.1
   ```

4. The CI checks that the tag matches `pyproject.toml`, then publishes
   `ghcr.io/mtx26/coachbox:0.9.1` and `latest`.

Do not build the image locally: the CI builds and publishes it.

## Add an e-mail type

A type is its instruction, the Pydantic schema of its report and its conversion into the
recipient's elements, as `coachbox/coach.py`. `coachbox/claude.py` reads an e-mail with any MCP
tools and any report schema. Only the type « coach » exists; its sessions become structured
sessions (`coachbox/session.py`).
