"""Visitor preferences: explicit or inferred, with provenance and a lifetime.

Revision 0003, after 0002. Row-level security as on the other visitor-owned tables.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

KEYS = "'brand', 'avoid', 'budget', 'category', 'style', 'size', 'language'"
SCOPE = (
    "tenant_id = current_setting('vagent.tenant_id', true)"
    " AND site_id = current_setting('vagent.site_id', true)"
)


def upgrade() -> None:
    op.create_table(
        "preferences",
        sa.Column("visitor_id", sa.Uuid(), nullable=False),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("site_id", sa.Text(), nullable=False),
        sa.Column("value", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("confidence", sa.Float(), nullable=False),
        sa.Column("session_id", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(f"key IN ({KEYS})", name=op.f("ck_preferences_key_known")),
        sa.CheckConstraint(
            "kind IN ('explicit', 'inferred')", name=op.f("ck_preferences_kind_known")
        ),
        sa.CheckConstraint(
            "length(value) BETWEEN 1 AND 80", name=op.f("ck_preferences_value_short")
        ),
        sa.CheckConstraint(
            "confidence BETWEEN 0 AND 1", name=op.f("ck_preferences_confidence_range")
        ),
        sa.CheckConstraint(
            "kind = 'inferred' OR confidence = 1",
            name=op.f("ck_preferences_explicit_is_certain"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "site_id", "visitor_id"],
            ["visitors.tenant_id", "visitors.site_id", "visitors.id"],
            name=op.f("fk_preferences_visitors"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("visitor_id", "key", name=op.f("pk_preferences")),
    )
    op.create_index(op.f("ix_preferences_expires_at"), "preferences", ["expires_at"], unique=False)
    op.execute("ALTER TABLE preferences ENABLE ROW LEVEL SECURITY")
    op.execute(f"CREATE POLICY site_scope ON preferences USING ({SCOPE}) WITH CHECK ({SCOPE})")


def downgrade() -> None:
    op.drop_table("preferences")
