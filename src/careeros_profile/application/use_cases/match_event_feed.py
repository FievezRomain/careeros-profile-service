"""Read committed profile match events for an owner-bound projector."""

from typing import Protocol

from pydantic import Field

from careeros_profile.application.ports.profile import ProfileOwner
from careeros_profile.application.use_cases.search import MatchRelevantChangeEvent, SearchModel


class PositionedMatchEvent(SearchModel):
    position: int = Field(ge=1)
    event: MatchRelevantChangeEvent


class MatchEventPage(SearchModel):
    items: tuple[PositionedMatchEvent, ...]
    next_after: int | None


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
