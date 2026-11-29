"""The role that answered a session's last routed turn.

Revision 0008, after 0007. One nullable column: a short follow-up ("and the white one?") is
routed to the role of the turn before it. Expand-only: a release before 0008 ignores it.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("sessions", sa.Column("role", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("sessions", "role")
