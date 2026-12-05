"""Capture immutable matching evidence with each new relevant profile event."""

import sqlalchemy as sa
from alembic import op

revision = "20261205_0009"
down_revision = "20261205_0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("profile_outbox_events", sa.Column("evidence", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("profile_outbox_events", "evidence")
