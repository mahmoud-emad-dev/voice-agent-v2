"""Durable return-request workflows.

Revision 0009, after 0008. One row per workflow, owned by its visitor (deleted with them),
under the same row-level security as the other visitor-owned tables. Expand-only.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

STATUS = (
    "'awaiting_confirmation', 'effect_pending', 'completed', 'rejected', 'cancelled',"
    " 'expired', 'failed'"
)
SCOPE = (
    "tenant_id = current_setting('vagent.tenant_id', true)"
    " AND site_id = current_setting('vagent.site_id', true)"
)


def upgrade() -> None:
    op.create_table(
        "workflows",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("site_id", sa.Text(), nullable=False),
        sa.Column("visitor_id", sa.Uuid(), nullable=False),
        sa.Column("session_id", sa.Text(), nullable=True),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("request", postgresql.JSONB(), nullable=False),
        sa.Column("return_case", postgresql.JSONB(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("receipt", postgresql.JSONB(), nullable=True),
        sa.Column("history", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("confirm_key", sa.Text(), nullable=True),
        sa.Column("claim_token", sa.Text(), nullable=True),
        sa.Column("claim_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(f"status IN ({STATUS})", name=op.f("ck_workflows_status_known")),
        sa.ForeignKeyConstraint(
            ["tenant_id", "site_id", "visitor_id"],
            ["visitors.tenant_id", "visitors.site_id", "visitors.id"],
            name=op.f("fk_workflows_visitors"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_workflows")),
    )
    op.create_index(
        op.f("ix_workflows_tenant_id_site_id_status"),
        "workflows",
        ["tenant_id", "site_id", "status"],
        unique=False,
    )
    op.execute("ALTER TABLE workflows ENABLE ROW LEVEL SECURITY")
    op.execute(f"CREATE POLICY site_scope ON workflows USING ({SCOPE}) WITH CHECK ({SCOPE})")


def downgrade() -> None:
    op.drop_table("workflows")
