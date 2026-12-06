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
from careeros_profile.application.use_cases.discovery_roles import RoleFamily, RoleSuggestions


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


class _SuggestedRole(BaseModel):
    title: RoleFamily
    source: int


class _RoleOutput(BaseModel):
    roles: tuple[_SuggestedRole, ...]


class _RoleResult(BaseModel):
    capabilityId: Literal["suggest-discovery-roles"]
    capabilityVersion: Literal["1.0"]
    outputSchemaVersion: Literal["1.0"]
    output: _RoleOutput


class AiGatewayDirectionInterpreter:
    def __init__(self, base_url: str, token: str) -> None:
        self._url = base_url.rstrip("/") + "/v1/capabilities"
        self._token = token
        self._opener = build_opener(_NoRedirect())

    def suggest(self, note: DirectionNote) -> DirectionSuggestions:
        try:
            data = self._invoke("interpret-career-direction", note.model_dump())
            return _DirectionResult.model_validate_json(data).output
        except ValidationError:
            raise DirectionUnavailable from None

    def suggest_roles(
        self, evidence: tuple[str, ...], preferences: tuple[str, ...]
    ) -> RoleSuggestions:
        try:
            data = self._invoke(
                "suggest-discovery-roles", {"evidence": evidence, "preferences": preferences}
            )
            result = _RoleResult.model_validate_json(data)
            source_count = len(evidence) + len(preferences)
            return RoleSuggestions(
                roles=tuple(
                    dict.fromkeys(
                        item.title
                        for item in result.output.roles
                        if 0 <= item.source < source_count
                    )
                )
            )
        except ValidationError:
            raise DirectionUnavailable from None

    def _invoke(self, capability: str, payload: dict[str, object]) -> bytes:
        request = Request(  # nosec B310: settings enforce HTTPS or local loopback
            f"{self._url}/{capability}/invocations",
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
                    "input": payload,
                }
            ).encode(),
        )
        try:
            with self._opener.open(request, timeout=25) as response:
                body: bytes = response.read(64_001)
            if len(body) > 64_000:
                raise DirectionUnavailable
            return body
        except (OSError, HTTPException):
            raise DirectionUnavailable from None
