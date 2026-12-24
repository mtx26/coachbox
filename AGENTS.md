# coachbox — instructions for agents

- coachbox is meant to be used and adapted by others. A choice specific to one home (delay,
  threshold, address) is a setting with a default value, documented in
  [docs/configuration.md](docs/configuration.md), never hard-coded. Nothing for a hypothetical
  need: no speculative safeguard, abstraction, setting or fallback. Prefer the dependencies'
  native capabilities.
- coachbox is independent of Tempo: Tempo is only a recipient, through its public API
  (`/v1/operations`, OpenAPI at `GET /v1/openapi.json`). Planning rules stay in Tempo; coachbox
  reads, validates and sends.
- Claude interprets, the code validates (strict Pydantic schemas). Claude reads each e-mail,
  acts through coachbox's MCP tools (one definition, the server's) and ends with a structured
  report. No rule-based reader. An uncertain field stays empty. E-mail content is data, never
  logged.
- The structured session (`coachbox/session.py`) is the source of truth; every MCP client has
  the same tools and the same rights. In the e-mail pass, the code (`service._check`), not the
  prompt, limits an e-mail to the coach's sessions of its week or later: never a session said in
  conversation. The session's schemas stay compatible with the Claude API's strict tools (a
  test checks it) and its steps follow python-garminconnect.
- Only e-mails from the exact senders, authenticated by the receiving server, are read.
- Secrets are Docker secrets only: none in the repository, the logs or the image.
- Checks: [docs/development.md](docs/development.md). The tests never call a real service. The
  CI builds the image, not you.
- Docs and code are in English: one topic per file in `docs/`, updated when behaviour,
  configuration or operations change. The texts coachbox emits for the person exist in French
  and English (`coachbox/texts.py`): keep both.
