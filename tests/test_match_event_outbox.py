from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from careeros_profile.adapters.persistence.engine import create_profile_engine
from careeros_profile.adapters.persistence.match_event_outbox import SqlAlchemyMatchEventOutbox
from careeros_profile.adapters.persistence.sqlalchemy import (
    Base,
    ProfileOutboxEventRow,
    ProfileRow,
    SqlAlchemyMatchEventReader,
)
from careeros_profile.application.ports.profile import ProfileOwner
from careeros_profile.application.use_cases.match_event_feed import (
    PositionedMatchEvent,
    PublishNextMatchEvent,
)
from careeros_profile.application.use_cases.search import MatchRelevantChangeEvent


class UnconfirmedDelivery(Exception):
    pass


class RecordingPublisher:
    def __init__(self) -> None:
        self.fail = True
        self.deliveries: list[PositionedMatchEvent] = []

    def publish(self, event: PositionedMatchEvent) -> None:
        self.deliveries.append(event)
        if self.fail:
            raise UnconfirmedDelivery


def test_retry_retains_the_original_event_and_feed_after_broker_confirmation() -> None:
    engine = create_profile_engine("sqlite://")
    Base.metadata.create_all(engine)
    owner = ProfileOwner(tenant_id=uuid4(), account_id=uuid4())
    profile_id = str(uuid4())
    occurred = datetime(2026, 12, 1, tzinfo=UTC)
    with Session(engine) as session, session.begin():
        session.add(
            ProfileRow(
                profile_id=profile_id,
                tenant_id=str(owner.tenant_id),
                owner_account_id=str(owner.account_id),
            )
        )
        session.flush()
        for position in (1, 2):
            event = MatchRelevantChangeEvent(
                event_id=uuid4(),
                occurred_at=occurred - timedelta(seconds=position),
                correlation_id=str(uuid4()),
                idempotency_key=str(uuid4()),
                account_id=owner.account_id,
                tenant_id=owner.tenant_id,
                changed_fields=("skills",),
            )
            session.add(
                ProfileOutboxEventRow(
                    event_id=str(event.event_id),
                    profile_id=profile_id,
                    position=position,
                    event_type=event.event_type,
                    idempotency_key=event.idempotency_key,
                    correlation_id=event.correlation_id,
                    payload=event.model_dump(mode="json", by_alias=True, exclude_none=True),
                    occurred_at=event.occurred_at,
                )
            )

    publisher = RecordingPublisher()
    worker = PublishNextMatchEvent(SqlAlchemyMatchEventOutbox(engine), publisher)
    reader = SqlAlchemyMatchEventReader(engine)
    original = reader.read(owner, after=0, limit=10)

    with pytest.raises(UnconfirmedDelivery):
        worker.execute()
    with Session(engine) as session:
        assert session.scalars(select(ProfileOutboxEventRow.published_at)).all() == [None, None]

    publisher.fail = False
    assert worker.execute()
    assert worker.execute()
    assert not worker.execute()
    assert publisher.deliveries == [original[0], *original]
    assert reader.read(owner, after=0, limit=10) == original
    with Session(engine) as session:
        assert all(session.scalars(select(ProfileOutboxEventRow.published_at)))
