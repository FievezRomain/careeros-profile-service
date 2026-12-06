"""HTTP client for the versioned career-direction capability."""

import json
from http.client import HTTPException
from typing import Literal
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import uuid4

from pydantic import BaseModel, ValidationError

from careeros_profile.application.career_direction import (
    DirectionNote,
    DirectionSuggestions,
    DirectionUnavailable,
)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(
        self, req: Request, fp: object, code: int, msg: str, headers: object, newurl: str
    ) -> None:
        return None


class _DirectionResult(BaseModel):
    capabilityId: Literal["interpret-career-direction"]
    capabilityVersion: Literal["1.0"]
    outputSchemaVersion: Literal["1.0"]
    output: DirectionSuggestions


class AiGatewayDirectionInterpreter:
    def __init__(self, base_url: str, token: str) -> None:
        self._url = base_url.rstrip("/") + "/v1/capabilities/interpret-career-direction/invocations"
        self._token = token
        self._opener = build_opener(_NoRedirect())

    def suggest(self, note: DirectionNote) -> DirectionSuggestions:
        request = Request(  # nosec B310: settings enforce HTTPS or local loopback
            self._url,
            method="POST",
            headers={
                "Authorization": f"Bearer {self._token}",
                "Content-Type": "application/json",
                "Idempotency-Key": str(uuid4()),
            },
            data=json.dumps(
                {
                    "capabilityVersion": "1.0",
                    "inputSchemaVersion": "1.0",
                    "input": note.model_dump(),
                }
            ).encode(),
        )
        try:
            with self._opener.open(request, timeout=25) as response:
                body: bytes = response.read(64_001)
            if len(body) > 64_000:
                raise DirectionUnavailable
            return _DirectionResult.model_validate_json(body).output
        except (OSError, HTTPException, ValidationError):
            raise DirectionUnavailable from None
