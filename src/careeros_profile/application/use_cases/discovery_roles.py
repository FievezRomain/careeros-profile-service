"""Suggest reviewable discovery terms from the owner's confirmed data."""

import re
import unicodedata
from typing import Annotated, Protocol

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from careeros_profile.application.career_direction import DirectionUnavailable
from careeros_profile.application.ports.profile import (
    ProfileItemReader,
    ProfileOwner,
    SearchCriteriaRepository,
)


def _role_family(value: str) -> str:
    title = " ".join(unicodedata.normalize("NFKC", value).split())
    term = title.casefold()
    if (
        not re.fullmatch(r"[\w .+#'’-]{2,60}", term)
        or not re.search(r"[^\W\d_]", term)
        or re.search(r"\d(?:[ .-]*\d){6}", term)
        or re.search(r"\b(?:https?\b|www\.|[\w-]+\.(?:com|net|org|io|fr|eu)\b)", term)
    ):
        raise ValueError("expected a role family")
    return title


RoleFamily = Annotated[str, AfterValidator(_role_family)]


class RoleSuggestions(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    roles: tuple[RoleFamily, ...] = Field(max_length=10)


class DiscoveryRoleInterpreter(Protocol):
    def suggest_roles(
        self, evidence: tuple[str, ...], preferences: tuple[str, ...]
    ) -> RoleSuggestions: ...


class SuggestDiscoveryRoles:
    def __init__(
        self,
        items: ProfileItemReader,
        searches: SearchCriteriaRepository,
        interpreter: DiscoveryRoleInterpreter | None,
    ) -> None:
        self._items = items
        self._searches = searches
        self._interpreter = interpreter

    def execute(self, owner: ProfileOwner) -> RoleSuggestions:
        current = self._searches.current(owner)
        direction = current.criteria.career_direction if current else None
        preferences = tuple(item.label for item in direction.preferences[:10]) if direction else ()
        evidence = (
            [
                f"{item.kind.replace('_', ' ').capitalize()}: {item.label}"[:400]
                for item in direction.confirmed_evidence[:10]
            ]
            if direction
            else []
        )
        offset = 0
        while len(evidence) < 20:
            page = self._items.list(owner, offset=offset, limit=50, kind=None)
            for item in page.items:
                if item.validation_status == "userConfirmed":
                    if item.kind == "skill":
                        evidence.append(f"Skill: {item.name}")
                    elif item.kind == "experience":
                        evidence.append(f"Previous role: {item.title}")
                    else:
                        evidence.append(
                            f"Field of study: {item.field_of_study or item.qualification}"
                        )
            if not page.has_more or not page.items:
                break
            offset += len(page.items)
        if not evidence and not preferences:
            return RoleSuggestions(roles=())
        if self._interpreter is None:
            raise DirectionUnavailable
        return self._interpreter.suggest_roles(tuple(evidence[:20]), preferences)
