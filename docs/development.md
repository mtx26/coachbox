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

The CI runs the same checks on every push and pull request. The tests call no real service:

- the Claude API is simulated: `tests/fake_claude.py` replays tool calls and answers through
  `httpx2.MockTransport`;
- Tempo's API, the IMAP server and Home Assistant are simulated;
- the Garmin account is simulated: `tests/fake_garmin.py` takes python-garminconnect's calls,
  and the login tests replace its `Garmin` class. No test logs in to Garmin.

Sessions and e-mails in the tests are invented.

## Release a version

1. Set the version in `pyproject.toml`, e.g. `version = "0.8.1"`, and run `uv lock`.
2. Merge into `main`.
3. Tag the merge commit and push the tag:

   ```sh
   git tag v0.8.1
   git push origin v0.8.1
   ```

4. The CI checks that the tag matches `pyproject.toml`, then publishes
   `ghcr.io/mtx26/coachbox:0.8.1` and `latest`.

Do not build the image locally: the CI builds and publishes it.

## Add an e-mail type

A type is its instruction, the Pydantic schema of its report and its conversion into the
recipient's elements, as `coachbox/coach.py`. `coachbox/claude.py` reads an e-mail with any MCP
tools and any report schema. Only the type « coach » exists; its sessions become structured
sessions (`coachbox/session.py`).
