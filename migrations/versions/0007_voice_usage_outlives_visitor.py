"""Voice time outlives its visitor, so deleting a visitor cannot reset the site's daily cap.

Revision 0007, after 0006. Deleting a visitor used to delete its voice_usage rows, and with
them their seconds in the site's total: delete and bootstrap again, and the site cap (the
only bound on provider cost) started from zero. Now the rows stay and lose only their link
to the visitor (visitor_id set to NULL); the seconds keep counting for the site.

The primary key becomes a unique constraint, as a key column cannot be NULL. NULLs are
distinct in it, so any number of unlinked rows can share a day, and the upsert of a linked
row works as before. The table is anchored to its site directly now that the visitor link
can go. Expand-only: code before 0007 writes and reads the same columns.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

COLUMNS = ["tenant_id", "site_id", "day", "visitor_id"]
UNIQUE = "uq_voice_usage_tenant_id_site_id_day_visitor_id"


def upgrade() -> None:
    op.drop_constraint(op.f("pk_voice_usage"), "voice_usage", type_="primary")
    op.alter_column("voice_usage", "visitor_id", nullable=True)
    op.create_unique_constraint(op.f(UNIQUE), "voice_usage", COLUMNS)
    op.drop_constraint(op.f("fk_voice_usage_visitors"), "voice_usage", type_="foreignkey")
    # Only visitor_id goes NULL (PostgreSQL 15+): the site columns stay.
    op.execute(
        "ALTER TABLE voice_usage ADD CONSTRAINT fk_voice_usage_visitors"
        " FOREIGN KEY (tenant_id, site_id, visitor_id)"
        " REFERENCES visitors (tenant_id, site_id, id) ON DELETE SET NULL (visitor_id)"
    )
    op.create_foreign_key(
        op.f("fk_voice_usage_sites"),
        "voice_usage",
        "sites",
        ["tenant_id", "site_id"],
        ["tenant_id", "id"],
        ondelete="RESTRICT",
    )


def downgrade() -> None:
    # Unlinked rows have no visitor to key them: they go, as 0006 would have deleted them.
    op.execute("DELETE FROM voice_usage WHERE visitor_id IS NULL")
    op.drop_constraint(op.f("fk_voice_usage_sites"), "voice_usage", type_="foreignkey")
    op.drop_constraint(op.f("fk_voice_usage_visitors"), "voice_usage", type_="foreignkey")
    op.create_foreign_key(
        op.f("fk_voice_usage_visitors"),
        "voice_usage",
        "visitors",
        ["tenant_id", "site_id", "visitor_id"],
        ["tenant_id", "site_id", "id"],
        ondelete="CASCADE",
    )
    op.drop_constraint(op.f(UNIQUE), "voice_usage", type_="unique")
    op.alter_column("voice_usage", "visitor_id", nullable=False)
    op.create_primary_key(op.f("pk_voice_usage"), "voice_usage", COLUMNS)
