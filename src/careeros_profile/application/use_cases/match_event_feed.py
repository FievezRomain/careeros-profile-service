"""Read and publish committed profile matching events."""

from contextlib import AbstractContextManager
from datetime import date
from typing import Annotated, Literal, Protocol
from uuid import UUID

from pydantic import Field

from careeros_profile.application.ports.authentication import AccountContext
from careeros_profile.application.ports.profile import ProfileOwner
from careeros_profile.application.use_cases.search import (
    MatchRelevantChangeEvent,
    SearchCriteriaSnapshot,
    SearchModel,
)
from careeros_profile.domain.skill import SkillLevel


class PositionedMatchEvent(SearchModel):
    position: int = Field(ge=1)
    event: MatchRelevantChangeEvent


class MatchEventPage(SearchModel):
    items: tuple[PositionedMatchEvent, ...]
    next_after: int | None


class MatchSkill(SearchModel):
    kind: Literal["skill"] = "skill"
    item_id: UUID
    name: str = Field(min_length=1, max_length=120)
    level: SkillLevel | None


class MatchExperience(SearchModel):
    kind: Literal["experience"] = "experience"
    item_id: UUID
    title: str = Field(min_length=1, max_length=200)
    start_date: date
    end_date: date | None
    current: bool


class MatchEvidenceSnapshot(SearchModel):
    criteria: SearchCriteriaSnapshot | None
    facts: tuple[Annotated[MatchSkill | MatchExperience, Field(discriminator="kind")], ...]


class MatchEventEvidence(PositionedMatchEvent):
    snapshot: MatchEvidenceSnapshot


class MatchEvidenceDenied(Exception):
    pass


class MatchEvidenceReader(Protocol):
    def read_evidence(self, tenant_id: UUID, event_id: UUID) -> MatchEventEvidence | None: ...


class ReadMatchEvidence:
    def __init__(self, reader: MatchEvidenceReader, client_id: str) -> None:
        self._reader = reader
        self._client_id = client_id

    def execute(self, account: AccountContext, event_id: UUID) -> MatchEventEvidence | None:
        if (
            account.client_id != self._client_id
            or "profile:match-evidence:read" not in account.scopes
        ):
            raise MatchEvidenceDenied
        return self._reader.read_evidence(account.tenant_id, event_id)


class MatchEventReader(Protocol):
    def read(
        self, owner: ProfileOwner, after: int, limit: int
    ) -> tuple[PositionedMatchEvent, ...]: ...


class ReadMatchEvents:
    def __init__(self, reader: MatchEventReader) -> None:
        self._reader = reader

    def execute(self, owner: ProfileOwner, after: int, limit: int) -> MatchEventPage:
        rows = self._reader.read(owner, after, limit + 1)
        items = rows[:limit]
        return MatchEventPage(
            items=items, next_after=items[-1].position if len(rows) > limit else None
        )


class MatchEventOutbox(Protocol):
    def claim(self) -> AbstractContextManager[PositionedMatchEvent | None]:
        """Claim one event. Mark it published only on successful context exit."""
        ...


class MatchEventPublisher(Protocol):
    def publish(self, event: PositionedMatchEvent) -> None:
        """Return after the broker confirms a routed delivery."""
        ...


class PublishNextMatchEvent:
    def __init__(self, outbox: MatchEventOutbox, publisher: MatchEventPublisher) -> None:
        self._outbox = outbox
        self._publisher = publisher

    def execute(self) -> bool:
        with self._outbox.claim() as event:
            if event is None:
                return False
            self._publisher.publish(event)
            return True
