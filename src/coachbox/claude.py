"""Claude, on the Claude API, reads an e-mail and acts on it with coachbox's own MCP tools (the
same as Lia's and claude.ai's, #6): the SDK's tool runner gives Claude the tools of an MCP
server reached in process, runs its calls and sends the results back, until Claude ends with
its final answer, read in a strict structured output (a Pydantic schema), otherwise not used.

From Lia (``lia/src/lia/claude.py``, MIT, same owner): the client with the same API key
(secret ``coachbox_anthropic_api_key``, Lia's ``lia_anthropic_api_key``), the effort, the
server-side fallback after a refusal, the errors, and one usage line per model call (never the
e-mail, the answer or the tools' arguments)."""

import logging
import time
from collections.abc import Callable
from typing import Literal

import anyio
from anthropic import (
    APIConnectionError,
    APIStatusError,
    AsyncAnthropic,
    AuthenticationError,
    EnforcedSpendLimitReachedError,
    PaymentRequiredError,
    PermissionDeniedError,
    RateLimitError,
)
from anthropic.lib.tools.mcp import async_mcp_tool
from anthropic.types.beta import BetaMessage
from anthropic.types.beta.parsed_beta_message import ParsedBetaMessage
from mcp import Client
from mcp.server.mcpserver import MCPServer
from pydantic import BaseModel, ValidationError

from coachbox.french import more_than

logger = logging.getLogger(__name__)

PURPOSE = "coach_mail"
Effort = Literal["low", "medium", "high", "xhigh", "max"]
FALLBACK_BETA = "server-side-fallback-2026-07-01"


class ClaudeUnavailableError(Exception):
    """No valid answer (outage, limit, refusal, answer outside the schema), with its reason in
    French: the e-mail waits for the next pass."""


def log_usage(purpose: str, response: BetaMessage, started: float) -> None:
    """One line per model call: the model that answered, tokens (read from the cache, written to
    it, neither, output with the reasoning) and latency (since the previous call ended: the
    tools it asked for included). Never the prompt, the answer or tool arguments."""
    usage = response.usage
    logger.info(
        "llm usage purpose=%s model=%s latency_ms=%d prompt=%d cached=%d written=%d output=%d",
        purpose,
        response.model,
        round((time.monotonic() - started) * 1000),
        usage.input_tokens,
        usage.cache_read_input_tokens or 0,
        usage.cache_creation_input_tokens or 0,
        usage.output_tokens,
    )


class Claude:
    def __init__(
        self,
        connect: Callable[[], AsyncAnthropic],
        model: str,
        *,
        effort: Effort = "medium",
        max_tokens: int = 16_000,
        turns: int = 20,
        read_seconds: float = 300.0,
    ) -> None:
        """``connect``: a new client of the Claude API (one per e-mail: each runs in its own
        event loop). ``max_tokens``: room for the reasoning and the answer (both count).
        ``turns``: model calls at most for one e-mail: each is billed, and an e-mail that fails
        is read again at each pass. ``read_seconds``: at most for one e-mail, its tool calls
        included: the pass holds the lock of the changes."""
        self._connect, self._model, self._effort = connect, model, effort
        self._max_tokens, self._turns, self._read_seconds = max_tokens, turns, read_seconds

    def read[T: BaseModel](
        self, schema: type[T], instruction: str, text: str, tools: MCPServer
    ) -> T:
        """Claude reads ``text`` following ``instruction``, calls the tools of the MCP server
        ``tools``, then answers as ``schema`` (raises ``ClaudeUnavailableError``; the calls
        made before stay made, for the caller to undo)."""
        return anyio.run(self._read, schema, instruction, text, tools)

    async def _read[T: BaseModel](
        self, schema: type[T], instruction: str, text: str, tools: MCPServer
    ) -> T:
        try:
            with anyio.fail_after(self._read_seconds):
                last = await self._run(schema, instruction, text, tools)
        except Exception as exc:
            if (reason := _reason(exc, self._read_seconds)) is None:
                raise
            raise ClaudeUnavailableError(reason) from exc
        if last.stop_reason == "refusal":  # after the fallback model, if any, declined too
            raise ClaudeUnavailableError("refus de Claude")
        if last.stop_reason != "end_turn":
            raise ClaudeUnavailableError("réponse coupée")
        answer = last.parsed_output
        if answer is None:
            raise ClaudeUnavailableError("aucune réponse finale")
        return answer

    async def _run[T: BaseModel](
        self, schema: type[T], instruction: str, text: str, tools: MCPServer
    ) -> ParsedBetaMessage[T]:
        """The tool runner until Claude's final answer, one usage line per model call."""
        async with self._connect() as client, Client(tools) as mcp:
            listed = await mcp.list_tools()
            runner = client.beta.messages.tool_runner(
                model=self._model,
                max_tokens=self._max_tokens,
                # Its last turn then ends on tool calls: « réponse coupée ».
                max_iterations=self._turns,
                system=instruction,
                tools=[async_mcp_tool(tool, mcp.session, strict=True) for tool in listed.tools],
                messages=[{"role": "user", "content": text}],
                output_config={"effort": self._effort},
                output_format=schema,
                # Each call of an e-mail reads the one before from the cache.
                cache_control={"type": "ephemeral"},
                # A harmless e-mail wrongly declined by a safety filter is read by another model.
                fallbacks="default",
                betas=[FALLBACK_BETA],
                # No message thread: the API keeps nothing of the e-mail between calls (threads
                # are not eligible for zero data retention).
                thread=False,
            )
            started = time.monotonic()
            async for message in runner:
                log_usage(PURPOSE, message, started)
                started = time.monotonic()
            return await runner.until_done()


def _reason(exc: BaseException, read_seconds: float) -> str | None:
    """Why the API gave no answer, in French; None: not a failure of the API (raised as is)."""
    while isinstance(exc, BaseExceptionGroup) and len(exc.exceptions) == 1:
        exc = exc.exceptions[0]  # the in-process MCP client's task groups wrap what they run
    match exc:
        case AuthenticationError() | PermissionDeniedError():
            return "accès à l'API Claude refusé (clé)"
        case PaymentRequiredError() | EnforcedSpendLimitReachedError():
            return "crédit ou plafond de l'API Claude épuisé"
        case RateLimitError():
            return "limite de l'API Claude atteinte"
        case APIStatusError():
            # Its message names the cause (a credit too low, for example), never the request.
            logger.warning("llm error %s %s: %s", exc.status_code, exc.request_id, exc.message)
            return f"erreur de l'API Claude {exc.status_code}"
        case APIConnectionError():  # its own timeouts included
            return "API Claude injoignable"
        case TimeoutError():  # read_seconds
            return f"lecture de {more_than(read_seconds)}"
        case ValidationError():  # a text outside the schema, parsed by the SDK
            return "réponse hors du schéma"
    return None
