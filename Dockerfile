# coachbox image: multi-stage, non-root, pinned digests (same bases as Tempo's backend).
# Built and published by the CI (.github/workflows/ci.yml) as ghcr.io/mtx26/coachbox.
# Made to run with a read-only root file system: it writes only its state, in the /state volume
# (Python writes no bytecode). Secrets come from Docker secrets (/run/secrets/...), never from
# build arguments or layers.

FROM ghcr.io/astral-sh/uv:0.13.9@sha256:d3b601f0c7b118bc1753febf7c41cc80981df678445e0254284eecf84db79a7d AS uv

FROM python:3.13-slim-bookworm@sha256:a5a7017efc5969e00ae2b91c8eb0631049a569652aa4ffc4501769049ae45c72 AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /src
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
COPY src ./src
RUN uv sync --locked --no-dev --no-editable

FROM python:3.13-slim-bookworm@sha256:a5a7017efc5969e00ae2b91c8eb0631049a569652aa4ffc4501769049ae45c72
# /state owned by the runtime user: Docker initialises an empty named volume with it.
RUN useradd --system --uid 10003 --no-create-home --shell /usr/sbin/nologin coachbox \
    && mkdir /state && chown coachbox:coachbox /state
COPY --from=build --chown=root:root /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH" PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
USER coachbox
WORKDIR /tmp
# GET /health (no token) and the MCP server (only with a secret coachbox_<client>_token per
# client of COACHBOX_MCP_CLIENTS). COACHBOX_PORT, 8000 by default.
EXPOSE 8000
CMD ["python", "-m", "coachbox"]
