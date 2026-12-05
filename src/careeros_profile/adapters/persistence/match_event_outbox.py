"""Claim committed owned outbox rows without letting replicas overtake an account."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime

from sqlalchemy import Engine, select
from sqlalchemy.orm import aliased, sessionmaker

from careeros_profile.adapters.persistence.sqlalchemy import ProfileOutboxEventRow
from careeros_profile.application.use_cases.match_event_feed import PositionedMatchEvent
from careeros_profile.application.use_cases.search import MatchRelevantChangeEvent


class SqlAlchemyMatchEventOutbox:
    def __init__(self, engine: Engine) -> None:
        self._sessions = sessionmaker(engine)

    @contextmanager
    def claim(self) -> Iterator[PositionedMatchEvent | None]:
        earlier = aliased(ProfileOutboxEventRow)
        earlier_pending = (
            select(earlier.event_id)
            .where(
                earlier.profile_id == ProfileOutboxEventRow.profile_id,
                earlier.position < ProfileOutboxEventRow.position,
                earlier.published_at.is_(None),
            )
            .exists()
        )
        statement = (
            select(ProfileOutboxEventRow)
            .where(ProfileOutboxEventRow.published_at.is_(None), ~earlier_pending)
            .order_by(ProfileOutboxEventRow.occurred_at, ProfileOutboxEventRow.event_id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        with self._sessions.begin() as session:
            row = session.scalar(statement)
            if row is None:
                yield None
                return
            yield PositionedMatchEvent(
                position=row.position, event=MatchRelevantChangeEvent.model_validate(row.payload)
            )
            row.published_at = datetime.now(UTC)
