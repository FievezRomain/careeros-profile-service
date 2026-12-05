"""Read and publish committed profile matching events."""

from contextlib import AbstractContextManager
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
