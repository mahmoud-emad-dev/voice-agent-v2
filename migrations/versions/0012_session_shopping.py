"""The shopping state of a session.

Revision 0012, after 0011. One nullable JSONB column: the subject, the visitor's limits and
the recommendations of a visit, older subjects included. Expand-only: a release before 0012
ignores it, and the setting that uses it is off by default. Downgrading loses only this
state; the conversation, cart and last recommendation have their own columns.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("sessions", sa.Column("shopping", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("sessions", "shopping")
