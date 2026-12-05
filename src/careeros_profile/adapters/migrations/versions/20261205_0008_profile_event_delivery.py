"""Track broker confirmation separately from the retained event feed."""

import sqlalchemy as sa
from alembic import op

revision = "20261205_0008"
down_revision = "20261129_0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "profile_outbox_events",
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_profile_outbox_events_pending",
        "profile_outbox_events",
        ["occurred_at", "event_id"],
        postgresql_where=sa.text("published_at IS NULL"),
        sqlite_where=sa.text("published_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_index("ix_profile_outbox_events_pending", table_name="profile_outbox_events")
    op.drop_column("profile_outbox_events", "published_at")
