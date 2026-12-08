"""The agent's last recommendation set of a session.

Revision 0010, after 0009. One nullable JSONB column: the ordered products the agent last
recommended, so "the second one" keeps meaning the agent's order when the page lists them
in another. Expand-only: a release before 0010 ignores it.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("sessions", sa.Column("recommendation", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("sessions", "recommendation")
