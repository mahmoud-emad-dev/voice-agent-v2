"""The synchronized catalog of a site's commerce backend, and the sync's own bookkeeping.

Revision 0004, after 0003. A local read model of the shop (products, their variants,
categories), the sync state (version and cursor, changed together), a record of each sync
run, and the inbox of verified webhook deliveries. Every row belongs to a tenant and site
(composite foreign key to sites) under the same row-level security as the other tables.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCOPE = (
    "tenant_id = current_setting('vagent.tenant_id', true)"
    " AND site_id = current_setting('vagent.site_id', true)"
)
STOCK = "'instock', 'outofstock', 'onbackorder'"
TABLES = (
    "catalog_products",
    "catalog_variants",
    "catalog_categories",
    "catalog_state",
    "sync_runs",
    "webhook_inbox",
)


def _owner() -> list[sa.Column[object]]:
    return [
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("site_id", sa.Text(), nullable=False),
    ]


def _site_fk(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["tenant_id", "site_id"],
        ["sites.tenant_id", "sites.id"],
        name=op.f(f"fk_{table}_sites"),
        ondelete="RESTRICT",
    )


def _now(name: str) -> sa.Column[object]:
    return sa.Column(
        name, sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
    )


def upgrade() -> None:
    op.create_table(
        "catalog_products",
        *_owner(),
        sa.Column("external_id", sa.Text(), nullable=False),
        sa.Column("sku", sa.Text(), nullable=True),
        sa.Column("slug", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("categories", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("brands", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("tags", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("options", postgresql.JSONB(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("short_description", sa.Text(), nullable=False),
        sa.Column("permalink", sa.Text(), nullable=True),
        sa.Column("image", sa.Text(), nullable=True),
        sa.Column("price", sa.Numeric(12, 2), nullable=False),
        sa.Column("regular_price", sa.Numeric(12, 2), nullable=False),
        sa.Column("stock_status", sa.Text(), nullable=False),
        sa.Column("stock_quantity", sa.Integer(), nullable=True),
        sa.Column("featured", sa.Boolean(), nullable=False),
        sa.Column("rating", sa.Float(), nullable=False),
        sa.Column("rating_count", sa.Integer(), nullable=False),
        sa.Column("created", sa.Text(), nullable=False),
        sa.Column("source_modified", sa.DateTime(timezone=True), nullable=False),
        sa.Column("content_hash", sa.Text(), nullable=False),
        _now("synced_at"),
        sa.CheckConstraint(f"stock_status IN ({STOCK})", name=op.f("ck_catalog_products_stock")),
        sa.CheckConstraint(
            "price >= 0 AND regular_price >= 0", name=op.f("ck_catalog_products_price")
        ),
        _site_fk("catalog_products"),
        sa.PrimaryKeyConstraint(
            "tenant_id", "site_id", "external_id", name=op.f("pk_catalog_products")
        ),
    )
    # A SKU names one product of a site (the id the agent and the page use for it).
    op.create_index(
        "ix_catalog_products_sku",
        "catalog_products",
        ["tenant_id", "site_id", "sku"],
        unique=True,
        postgresql_where=sa.text("sku IS NOT NULL"),
    )
    op.create_table(
        "catalog_variants",
        *_owner(),
        sa.Column("external_id", sa.Text(), nullable=False),
        sa.Column("product_external_id", sa.Text(), nullable=False),
        sa.Column("sku", sa.Text(), nullable=True),
        sa.Column("options", postgresql.JSONB(), nullable=False),
        sa.Column("price", sa.Numeric(12, 2), nullable=False),
        sa.Column("regular_price", sa.Numeric(12, 2), nullable=False),
        sa.Column("stock_status", sa.Text(), nullable=False),
        sa.Column("stock_quantity", sa.Integer(), nullable=True),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.CheckConstraint(f"stock_status IN ({STOCK})", name=op.f("ck_catalog_variants_stock")),
        sa.ForeignKeyConstraint(
            ["tenant_id", "site_id", "product_external_id"],
            [
                "catalog_products.tenant_id",
                "catalog_products.site_id",
                "catalog_products.external_id",
            ],
            name=op.f("fk_catalog_variants_catalog_products"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "tenant_id", "site_id", "external_id", name=op.f("pk_catalog_variants")
        ),
    )
    op.create_index(
        "ix_catalog_variants_product",
        "catalog_variants",
        ["tenant_id", "site_id", "product_external_id"],
    )
    op.create_table(
        "catalog_categories",
        *_owner(),
        sa.Column("external_id", sa.Text(), nullable=False),
        sa.Column("slug", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("parent", sa.Text(), nullable=True),
        _site_fk("catalog_categories"),
        sa.PrimaryKeyConstraint(
            "tenant_id", "site_id", "external_id", name=op.f("pk_catalog_categories")
        ),
    )
    # One row per site: the version of the local catalog and the poll cursor, written in the
    # same transaction as the catalog rows they describe.
    op.create_table(
        "catalog_state",
        *_owner(),
        sa.Column("version", sa.BigInteger(), nullable=False),
        sa.Column("cursor", sa.DateTime(timezone=True), nullable=True),
        sa.Column("full_sync_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("poll_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reconcile_at", sa.DateTime(timezone=True), nullable=True),
        _now("updated_at"),
        sa.CheckConstraint("version >= 0", name=op.f("ck_catalog_state_version")),
        _site_fk("catalog_state"),
        sa.PrimaryKeyConstraint("tenant_id", "site_id", name=op.f("pk_catalog_state")),
    )
    op.create_table(
        "sync_runs",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        *_owner(),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        _now("finished_at"),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("fetched", sa.Integer(), nullable=False),
        sa.Column("changed", sa.Integer(), nullable=False),
        sa.Column("removed", sa.Integer(), nullable=False),
        sa.Column("requests", sa.Integer(), nullable=False),
        sa.Column("version", sa.BigInteger(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "kind IN ('full', 'poll', 'reconcile', 'webhook')", name=op.f("ck_sync_runs_kind")
        ),
        sa.CheckConstraint("status IN ('ok', 'failed')", name=op.f("ck_sync_runs_status")),
        _site_fk("sync_runs"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sync_runs")),
    )
    op.create_index("ix_sync_runs_finished_at", "sync_runs", ["finished_at"])
    op.create_table(
        "webhook_inbox",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        *_owner(),
        sa.Column("delivery_id", sa.Text(), nullable=False),
        sa.Column("topic", sa.Text(), nullable=False),
        sa.Column("resource_id", sa.Text(), nullable=False),
        _now("received_at"),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "status IN ('pending', 'processing', 'done', 'failed')",
            name=op.f("ck_webhook_inbox_status"),
        ),
        sa.CheckConstraint(
            "length(delivery_id) BETWEEN 1 AND 64", name=op.f("ck_webhook_inbox_delivery_id")
        ),
        _site_fk("webhook_inbox"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_webhook_inbox")),
        # WooCommerce's delivery id is per webhook and second (wp_hash(webhook id . time)):
        # several products changed in one second share it, so a delivery is the id with its
        # product. A retry gets a new id; the content hash makes processing it again harmless.
        sa.UniqueConstraint(
            "tenant_id",
            "site_id",
            "delivery_id",
            "resource_id",
            name=op.f("uq_webhook_inbox_tenant_id_site_id_delivery_id_resource_id"),
        ),
    )
    op.create_index(
        "ix_webhook_inbox_pending",
        "webhook_inbox",
        ["tenant_id", "site_id", "id"],
        postgresql_where=sa.text("status IN ('pending', 'processing')"),
    )
    op.create_index("ix_webhook_inbox_received_at", "webhook_inbox", ["received_at"])
    for table in TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"CREATE POLICY site_scope ON {table} USING ({SCOPE}) WITH CHECK ({SCOPE})")


def downgrade() -> None:
    for table in reversed(TABLES):
        op.drop_table(table)
