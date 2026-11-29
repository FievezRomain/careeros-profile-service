"""Assign a durable position to each Profile matching event."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261129_0007"
down_revision: str | None = "20261124_0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OUTBOX = "profile_outbox_events"
POSITION_INDEX = "ux_profile_outbox_events_profile_position"


def upgrade() -> None:
    op.add_column(
        "profiles",
        sa.Column("match_event_position", sa.BigInteger(), nullable=False, server_default="0"),
    )
    op.add_column(OUTBOX, sa.Column("position", sa.BigInteger(), nullable=True))

    events = sa.table(
        OUTBOX,
        sa.column("event_id"),
        sa.column("profile_id"),
        sa.column("occurred_at"),
        sa.column("position"),
    )
    ordered = sa.select(
        events.c.event_id,
        sa.func.row_number()
        .over(
            partition_by=events.c.profile_id,
            order_by=(events.c.occurred_at, events.c.event_id),
        )
        .label("position"),
    ).cte("ordered_events")
    op.execute(
        events.update()
        .where(events.c.event_id == ordered.c.event_id)
        .values(position=ordered.c.position)
    )

    profiles = sa.table(
        "profiles",
        sa.column("profile_id"),
        sa.column("match_event_position"),
    )
    latest = (
        sa.select(sa.func.coalesce(sa.func.max(events.c.position), 0))
        .where(events.c.profile_id == profiles.c.profile_id)
        .scalar_subquery()
    )
    op.execute(profiles.update().values(match_event_position=latest))
    with op.batch_alter_table(OUTBOX) as batch:
        batch.alter_column("position", existing_type=sa.BigInteger(), nullable=False)
    op.create_index(POSITION_INDEX, OUTBOX, ["profile_id", "position"], unique=True)


def downgrade() -> None:
    op.drop_index(POSITION_INDEX, table_name=OUTBOX)
    op.drop_column(OUTBOX, "position")
    op.drop_column("profiles", "match_event_position")
