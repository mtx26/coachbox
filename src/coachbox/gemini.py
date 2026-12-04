"""Gemini on Google Cloud Vertex AI, read in a strict structured output: the answer must match
a Pydantic schema (one per type of e-mail), otherwise it is not used."""

import logging
from collections.abc import Collection
from pathlib import Path
from typing import Any

import httpx2
from google import genai
from google.auth import exceptions as auth_errors
from google.genai import errors, types
from google.oauth2 import service_account
from pydantic import BaseModel, ValidationError

logger = logging.getLogger(__name__)
TIMEOUT_MS = 60_000
SCOPES = ("https://www.googleapis.com/auth/cloud-platform",)


class GeminiUnavailableError(Exception):
    """No valid answer (outage, refusal, answer outside the schema): the e-mail waits for the
    next pass."""


def client(project: str, region: str, credentials_file: Path) -> genai.Client:
    """Google Gen AI client on Vertex AI with a service-account key."""
    credentials = service_account.Credentials.from_service_account_file(  # type: ignore[no-untyped-call]
        str(credentials_file), scopes=list(SCOPES)
    )
    return genai.Client(vertexai=True, project=project, location=region, credentials=credentials)


class Gemini:
    def __init__(self, client: Any, model: str) -> None:
        self._client, self._model = client, model

    def read[T: BaseModel](
        self, schema: type[T], instruction: str, text: str, known: Collection[str]
    ) -> T:
        """``text`` read as ``schema``; ``known``: the identifiers the answer may refer to
        (validation context of the schema)."""
        config = types.GenerateContentConfig(
            system_instruction=instruction,
            response_mime_type="application/json",
            response_json_schema=schema.model_json_schema(),
            http_options=types.HttpOptions(timeout=TIMEOUT_MS),
        )
        try:
            response = self._client.models.generate_content(
                model=self._model, contents=text, config=config
            )
        # The token refresh runs inside the request: google-auth reports its failures itself.
        except (errors.APIError, auth_errors.GoogleAuthError, httpx2.HTTPError, OSError) as exc:
            raise GeminiUnavailableError(
                f"Gemini: {getattr(exc, 'code', None) or type(exc).__name__}"
            ) from exc
        if not response.text:
            raise GeminiUnavailableError("Gemini: no answer (declined or empty)")
        try:
            return schema.model_validate_json(response.text, context=set(known))
        except ValidationError as exc:
            raise GeminiUnavailableError(
                f"Gemini: answer outside the schema ({exc.error_count()} error(s))"
            ) from exc
