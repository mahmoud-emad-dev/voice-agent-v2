"""Voice time per visitor and day, so voice cannot be used without bound.

Revision 0006, after 0005. One row per visitor, site and UTC day with the seconds of voice
connections that ended that day. Row-level security as on the other visitor-owned tables;
deleting a visitor deletes its rows. Expand-only: a release before 0006 ignores the table.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCOPE = (
    "tenant_id = current_setting('vagent.tenant_id', true)"
    " AND site_id = current_setting('vagent.site_id', true)"
)


def upgrade() -> None:
    op.create_table(
        "voice_usage",
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("site_id", sa.Text(), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("visitor_id", sa.Uuid(), nullable=False),
        sa.Column("seconds", sa.Integer(), nullable=False),
        sa.CheckConstraint("seconds >= 0", name=op.f("ck_voice_usage_seconds_positive")),
        sa.ForeignKeyConstraint(
            ["tenant_id", "site_id", "visitor_id"],
            ["visitors.tenant_id", "visitors.site_id", "visitors.id"],
            name=op.f("fk_voice_usage_visitors"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "tenant_id", "site_id", "day", "visitor_id", name=op.f("pk_voice_usage")
        ),
    )
    op.execute("ALTER TABLE voice_usage ENABLE ROW LEVEL SECURITY")
    op.execute(f"CREATE POLICY site_scope ON voice_usage USING ({SCOPE}) WITH CHECK ({SCOPE})")


def downgrade() -> None:
    op.drop_table("voice_usage")
