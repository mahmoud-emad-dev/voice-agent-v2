"""Order claims of the guided checkout.

Revision 0011, after 0010. One row per (site, cart, confirmation key): the claim made before
an order is sent and its outcome, so a restart cannot let a repeat send it again. Under the
same row-level security as the other state tables. Expand-only.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCOPE = (
    "tenant_id = current_setting('vagent.tenant_id', true)"
    " AND site_id = current_setting('vagent.site_id', true)"
)


def upgrade() -> None:
    op.create_table(
        "checkout_orders",
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("site_id", sa.Text(), nullable=False),
        sa.Column("cart", sa.Text(), nullable=False),
        sa.Column("idempotency_key", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("claim", postgresql.JSONB(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint(
            "tenant_id", "site_id", "cart", "idempotency_key", name=op.f("pk_checkout_orders")
        ),
    )
    op.execute("ALTER TABLE checkout_orders ENABLE ROW LEVEL SECURITY")
    op.execute(f"CREATE POLICY site_scope ON checkout_orders USING ({SCOPE}) WITH CHECK ({SCOPE})")


def downgrade() -> None:
    op.drop_table("checkout_orders")
