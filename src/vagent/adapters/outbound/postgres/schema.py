"""The PostgreSQL schema of the application state, as SQLAlchemy Core tables.

Migrations (`migrations/versions/`) create it; these tables are what the queries use, and a
test checks that the two agree. Ownership runs tenant -> site -> visitor -> session ->
message: every row below a site carries its tenant and site, and composite foreign keys make
a row's tenant and site the same as its parent's, so no row can point across tenants.

Preferences hang off the visitor, not a session: they outlive conversations, and deleting
the visitor deletes them.

Relational columns hold identity, ownership, ordering and lifetimes. JSONB holds only small
session payloads whose shape the application owns and that nothing queries into: the
visitor's last page state, the fake-shop cart and its offers (replaced by a real store
later).
"""

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    Float,
    ForeignKeyConstraint,
    Identity,
    Index,
    Integer,
    MetaData,
    Numeric,
    Table,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB

# Deterministic constraint names, so migrations can name what they change.
metadata = MetaData(
    naming_convention={
        "pk": "pk_%(table_name)s",
        "fk": "fk_%(table_name)s_%(referred_table_name)s",
        "uq": "uq_%(table_name)s_%(column_0_N_name)s",
        "ck": "ck_%(table_name)s_%(constraint_name)s",
        "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    }
)

_SLUG = r"^[a-z0-9][a-z0-9-]{0,63}$"
_NOW = text("now()")


def _created_at() -> Column[object]:
    return Column("created_at", DateTime(timezone=True), nullable=False, server_default=_NOW)


# The customer or organization that owns sites and everything under them.
tenants = Table(
    "tenants",
    metadata,
    Column("id", Text, primary_key=True),
    _created_at(),
    CheckConstraint(f"id ~ '{_SLUG}'", name="id_slug"),
)

# One agent-enabled website under a tenant. Its profile (name, tone, catalog) is configuration
# in sites.toml; this row anchors ownership.
sites = Table(
    "sites",
    metadata,
    Column("id", Text, primary_key=True),
    Column("tenant_id", Text, nullable=False),
    _created_at(),
    CheckConstraint(f"id ~ '{_SLUG}'", name="id_slug"),
    # Deleting a tenant or site never silently deletes what is under it.
    ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="RESTRICT"),
    UniqueConstraint("tenant_id", "id"),
)

# An anonymous visitor of one site: the stable identity before any login.
visitors = Table(
    "visitors",
    metadata,
    Column("id", Uuid, primary_key=True),
    Column("tenant_id", Text, nullable=False),
    Column("site_id", Text, nullable=False),
    _created_at(),
    Column("last_seen_at", DateTime(timezone=True), nullable=False, server_default=_NOW),
    ForeignKeyConstraint(
        ["tenant_id", "site_id"], ["sites.tenant_id", "sites.id"], ondelete="RESTRICT"
    ),
    UniqueConstraint("tenant_id", "site_id", "id"),
    # Retention: visitors not seen for the retention period are deleted.
    Index(None, "last_seen_at"),
)

# The application session (one conversation). Messages not yet folded into the summary are
# rows of `messages`; the summary, page state, cart and offers are columns here.
sessions = Table(
    "sessions",
    metadata,
    Column("id", Text, primary_key=True),
    Column("tenant_id", Text, nullable=False),
    Column("site_id", Text, nullable=False),
    # None for sessions run by trusted in-process callers (evaluations) without a visitor.
    Column("visitor_id", Uuid, nullable=True),
    _created_at(),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=_NOW),
    # Idle expiry: every write moves it; after it the session can no longer be continued.
    Column("expires_at", DateTime(timezone=True), nullable=False),
    # Messages ever appended: the next message's position (folded ones keep theirs).
    Column("next_seq", Integer, nullable=False, server_default=text("0")),
    Column("summary_text", Text),
    Column("summary_covers", Integer),
    Column("summary_source", Text),
    Column("summary_at", DateTime(timezone=True)),
    Column("page", JSONB),
    Column("cart", JSONB, nullable=False, server_default=text("""'{"lines": []}'::jsonb""")),
    Column("proposals", JSONB, nullable=False, server_default=text("'[]'::jsonb")),
    # The role of the last routed turn (migration 0008); NULL: not routed yet.
    Column("role", Text),
    # The agent's last recommendation set, in its order (migration 0010); NULL: none yet.
    Column("recommendation", JSONB),
    # What the visit is about (migration 0012); NULL: nothing kept.
    Column("shopping", JSONB),
    # One turn at a time per session, across processes: the running turn's lease.
    Column("lease_token", Text),
    Column("lease_until", DateTime(timezone=True)),
    CheckConstraint("length(id) BETWEEN 16 AND 64", name="id_length"),
    CheckConstraint("next_seq >= 0", name="next_seq_positive"),
    CheckConstraint(
        "(summary_text IS NULL) = (summary_covers IS NULL)"
        " AND (summary_text IS NULL) = (summary_source IS NULL)"
        " AND (summary_text IS NULL) = (summary_at IS NULL)",
        name="summary_complete",
    ),
    CheckConstraint("summary_covers >= 1", name="summary_covers_positive"),
    CheckConstraint("jsonb_typeof(proposals) = 'array'", name="proposals_array"),
    CheckConstraint("(lease_token IS NULL) = (lease_until IS NULL)", name="lease_complete"),
    ForeignKeyConstraint(
        ["tenant_id", "site_id"], ["sites.tenant_id", "sites.id"], ondelete="RESTRICT"
    ),
    # Deleting a visitor deletes their sessions (and, through them, the messages).
    ForeignKeyConstraint(
        ["tenant_id", "site_id", "visitor_id"],
        ["visitors.tenant_id", "visitors.site_id", "visitors.id"],
        ondelete="CASCADE",
    ),
    UniqueConstraint("tenant_id", "site_id", "id"),
    # The visitor's sessions (deletion of a visitor, the cascade above).
    Index(None, "visitor_id"),
    # Retention: expired sessions are deleted.
    Index(None, "expires_at"),
)

# One message of a session, in order. Folded messages are deleted: the summary replaces them.
messages = Table(
    "messages",
    metadata,
    Column("session_id", Text, primary_key=True),
    # Position in the session, from 0. The primary key reads a session's messages in order.
    Column("seq", Integer, primary_key=True),
    Column("tenant_id", Text, nullable=False),
    Column("site_id", Text, nullable=False),
    Column("role", Text, nullable=False),
    Column("channel", Text, nullable=False),
    Column("content", Text, nullable=False),
    _created_at(),
    CheckConstraint("seq >= 0", name="seq_positive"),
    CheckConstraint("role IN ('user', 'assistant')", name="role_known"),
    CheckConstraint("channel IN ('text', 'voice')", name="channel_known"),
    CheckConstraint("length(content) > 0", name="content_present"),
    ForeignKeyConstraint(
        ["tenant_id", "site_id", "session_id"],
        ["sessions.tenant_id", "sessions.site_id", "sessions.id"],
        ondelete="CASCADE",
    ),
)

_PREFERENCE_KEYS = "'brand', 'avoid', 'budget', 'category', 'style', 'size', 'language'"

# What the agent remembers about a visitor (domain/memory.py): one row per visitor and key.
preferences = Table(
    "preferences",
    metadata,
    Column("visitor_id", Uuid, primary_key=True),
    Column("key", Text, primary_key=True),
    Column("tenant_id", Text, nullable=False),
    Column("site_id", Text, nullable=False),
    Column("value", Text, nullable=False),
    Column("kind", Text, nullable=False),
    Column("confidence", Float, nullable=False),
    # The conversation it was stated or inferred in. Provenance only, no foreign key: the
    # session expires long before the preference does.
    Column("session_id", Text, nullable=True),
    _created_at(),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    CheckConstraint(f"key IN ({_PREFERENCE_KEYS})", name="key_known"),
    CheckConstraint("kind IN ('explicit', 'inferred')", name="kind_known"),
    CheckConstraint("length(value) BETWEEN 1 AND 80", name="value_short"),
    CheckConstraint("confidence BETWEEN 0 AND 1", name="confidence_range"),
    CheckConstraint("kind = 'inferred' OR confidence = 1", name="explicit_is_certain"),
    ForeignKeyConstraint(
        ["tenant_id", "site_id", "visitor_id"],
        ["visitors.tenant_id", "visitors.site_id", "visitors.id"],
        ondelete="CASCADE",
    ),
    # Retention: expired preferences are deleted.
    Index(None, "expires_at"),
)

# Seconds of voice per visitor, site and UTC day (migrations 0006, 0007): the daily voice
# limits. A deleted visitor's rows stay, unlinked (visitor_id NULL), so their seconds keep
# counting for the site: deleting a visitor must not reset the site's cap.
voice_usage = Table(
    "voice_usage",
    metadata,
    Column("tenant_id", Text, nullable=False),
    Column("site_id", Text, nullable=False),
    Column("day", Date, nullable=False),
    Column("visitor_id", Uuid),
    Column("seconds", Integer, nullable=False),
    CheckConstraint("seconds >= 0", name="seconds_positive"),
    # NULLs are distinct: any number of unlinked rows per day; one row per linked visitor.
    UniqueConstraint("tenant_id", "site_id", "day", "visitor_id"),
    ForeignKeyConstraint(
        ["tenant_id", "site_id", "visitor_id"],
        ["visitors.tenant_id", "visitors.site_id", "visitors.id"],
        ondelete="SET NULL (visitor_id)",
    ),
    ForeignKeyConstraint(
        ["tenant_id", "site_id"], ["sites.tenant_id", "sites.id"], ondelete="RESTRICT"
    ),
)


_WORKFLOW_STATUS = (
    "'awaiting_confirmation', 'effect_pending', 'completed', 'rejected', 'cancelled',"
    " 'expired', 'failed'"
)

# Durable return requests (migration 0009, domain/workflows.py): the visitor's, deleted with
# them. One row per workflow, its whole state; `claim_*` is the one confirmation that may
# send the effect, until it lapses (a crash) and recovery takes over.
workflows = Table(
    "workflows",
    metadata,
    Column("id", Uuid, primary_key=True),
    Column("tenant_id", Text, nullable=False),
    Column("site_id", Text, nullable=False),
    Column("visitor_id", Uuid, nullable=False),
    # Provenance only, no foreign key: the conversation expires before the record does.
    Column("session_id", Text, nullable=True),
    Column("status", Text, nullable=False),
    # The request holds the visitor's order proof: needed to revalidate after a restart.
    Column("request", JSONB, nullable=False),
    Column("return_case", JSONB, nullable=True),
    Column("reason", Text, nullable=True),
    Column("receipt", JSONB, nullable=True),
    Column("history", ARRAY(Text), nullable=False),
    Column("confirm_key", Text, nullable=True),
    Column("claim_token", Text, nullable=True),
    Column("claim_until", DateTime(timezone=True), nullable=True),
    _created_at(),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    CheckConstraint(f"status IN ({_WORKFLOW_STATUS})", name="status_known"),
    ForeignKeyConstraint(
        ["tenant_id", "site_id", "visitor_id"],
        ["visitors.tenant_id", "visitors.site_id", "visitors.id"],
        ondelete="CASCADE",
    ),
    # Recovery looks for effects left pending on one site.
    Index(None, "tenant_id", "site_id", "status"),
)

# ---- the synchronized catalog (migration 0004) ------------------------------------------------
# A local read model of a site's commerce backend: what retrieval indexes and filters read.
# Price and stock here are snapshots; answers and effects revalidate against the backend.
# Option names stay as the shop writes them (JSONB: per-product axes, nothing queries into
# them); everything that is queried, owned or constrained is a column.

_STOCK = "'instock', 'outofstock', 'onbackorder'"


def _site_owned() -> list[Column[object]]:
    return [Column("tenant_id", Text, nullable=False), Column("site_id", Text, nullable=False)]


def _site_fk() -> ForeignKeyConstraint:
    return ForeignKeyConstraint(
        ["tenant_id", "site_id"], ["sites.tenant_id", "sites.id"], ondelete="RESTRICT"
    )


catalog_products = Table(
    "catalog_products",
    metadata,
    Column("tenant_id", Text, primary_key=True),
    Column("site_id", Text, primary_key=True),
    Column("external_id", Text, primary_key=True),
    Column("sku", Text),
    Column("slug", Text, nullable=False),
    Column("name", Text, nullable=False),
    Column("kind", Text, nullable=False),
    # Published and visible: eligible for search and offers. Inactive rows stay, so a product
    # that comes back keeps its identity.
    Column("active", Boolean, nullable=False),
    Column("categories", ARRAY(Text), nullable=False),
    Column("brands", ARRAY(Text), nullable=False),
    Column("tags", ARRAY(Text), nullable=False),
    Column("options", JSONB, nullable=False),
    Column("description", Text, nullable=False),
    Column("short_description", Text, nullable=False),
    Column("permalink", Text),
    Column("image", Text),
    Column("price", Numeric(12, 2), nullable=False),
    Column("regular_price", Numeric(12, 2), nullable=False),
    Column("stock_status", Text, nullable=False),
    Column("stock_quantity", Integer),
    Column("featured", Boolean, nullable=False),
    Column("rating", Float, nullable=False),
    Column("rating_count", Integer, nullable=False),
    Column("created", Text, nullable=False),
    # The backend's last modification: a sync never replaces a row with an older copy.
    Column("source_modified", DateTime(timezone=True), nullable=False),
    # Of everything synced for the product (variants included): unchanged rows are not written.
    Column("content_hash", Text, nullable=False),
    Column("synced_at", DateTime(timezone=True), nullable=False, server_default=_NOW),
    CheckConstraint(f"stock_status IN ({_STOCK})", name="stock"),
    CheckConstraint("price >= 0 AND regular_price >= 0", name="price"),
    _site_fk(),
    Index(
        "ix_catalog_products_sku",
        "tenant_id",
        "site_id",
        "sku",
        unique=True,
        postgresql_where=text("sku IS NOT NULL"),
    ),
)

catalog_variants = Table(
    "catalog_variants",
    metadata,
    Column("tenant_id", Text, primary_key=True),
    Column("site_id", Text, primary_key=True),
    Column("external_id", Text, primary_key=True),
    Column("product_external_id", Text, nullable=False),
    Column("sku", Text),
    Column("options", JSONB, nullable=False),
    Column("price", Numeric(12, 2), nullable=False),
    Column("regular_price", Numeric(12, 2), nullable=False),
    Column("stock_status", Text, nullable=False),
    Column("stock_quantity", Integer),
    Column("active", Boolean, nullable=False),
    CheckConstraint(f"stock_status IN ({_STOCK})", name="stock"),
    ForeignKeyConstraint(
        ["tenant_id", "site_id", "product_external_id"],
        ["catalog_products.tenant_id", "catalog_products.site_id", "catalog_products.external_id"],
        ondelete="CASCADE",
    ),
    Index("ix_catalog_variants_product", "tenant_id", "site_id", "product_external_id"),
)

catalog_categories = Table(
    "catalog_categories",
    metadata,
    Column("tenant_id", Text, primary_key=True),
    Column("site_id", Text, primary_key=True),
    Column("external_id", Text, primary_key=True),
    Column("slug", Text, nullable=False),
    Column("name", Text, nullable=False),
    Column("parent", Text),
    _site_fk(),
)

# One row per site. `version` names the catalog the rows make up; `cursor` is how far polling
# has read. Both change in the transaction that changes the rows, so a reader never sees a
# cursor ahead of the catalog it describes.
catalog_state = Table(
    "catalog_state",
    metadata,
    Column("tenant_id", Text, primary_key=True),
    Column("site_id", Text, primary_key=True),
    Column("version", BigInteger, nullable=False),
    Column("cursor", DateTime(timezone=True)),
    Column("full_sync_at", DateTime(timezone=True)),
    Column("poll_at", DateTime(timezone=True)),
    Column("reconcile_at", DateTime(timezone=True)),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=_NOW),
    CheckConstraint("version >= 0", name="version"),
    _site_fk(),
)

# One row per sync run: what it read, changed and cost (requests), and how it ended.
sync_runs = Table(
    "sync_runs",
    metadata,
    Column("id", BigInteger, Identity(), primary_key=True),
    *_site_owned(),
    Column("kind", Text, nullable=False),
    Column("started_at", DateTime(timezone=True), nullable=False),
    Column("finished_at", DateTime(timezone=True), nullable=False, server_default=_NOW),
    Column("status", Text, nullable=False),
    Column("fetched", Integer, nullable=False),
    Column("changed", Integer, nullable=False),
    Column("removed", Integer, nullable=False),
    Column("requests", Integer, nullable=False),
    Column("version", BigInteger),
    Column("error", Text),
    CheckConstraint("kind IN ('full', 'poll', 'reconcile', 'webhook')", name="kind"),
    CheckConstraint("status IN ('ok', 'failed')", name="status"),
    _site_fk(),
    # Retention: old runs are deleted.
    Index("ix_sync_runs_finished_at", "finished_at"),
)

# Verified webhook deliveries waiting for (or done with) processing. The body is not kept: the
# delivery only says which product to read again from the backend.
webhook_inbox = Table(
    "webhook_inbox",
    metadata,
    Column("id", BigInteger, Identity(), primary_key=True),
    *_site_owned(),
    Column("delivery_id", Text, nullable=False),
    Column("topic", Text, nullable=False),
    Column("resource_id", Text, nullable=False),
    Column("received_at", DateTime(timezone=True), nullable=False, server_default=_NOW),
    Column("status", Text, nullable=False),
    Column("attempts", Integer, nullable=False),
    Column("claimed_at", DateTime(timezone=True)),
    Column("processed_at", DateTime(timezone=True)),
    Column("error", Text),
    CheckConstraint("status IN ('pending', 'processing', 'done', 'failed')", name="status"),
    CheckConstraint("length(delivery_id) BETWEEN 1 AND 64", name="delivery_id"),
    _site_fk(),
    # Per (delivery id, product): see migration 0004.
    UniqueConstraint("tenant_id", "site_id", "delivery_id", "resource_id"),
    Index(
        "ix_webhook_inbox_pending",
        "tenant_id",
        "site_id",
        "id",
        postgresql_where=text("status IN ('pending', 'processing')"),
    ),
    # Retention: old deliveries are deleted.
    Index("ix_webhook_inbox_received_at", "received_at"),
)

# Guided-checkout order claims (migration 0011, application/checkout.py): one per site, cart
# digest and confirmation key, so a restart cannot let a repeat send an order again.
checkout_orders = Table(
    "checkout_orders",
    metadata,
    Column("tenant_id", Text, primary_key=True),
    Column("site_id", Text, primary_key=True),
    Column("cart", Text, primary_key=True),
    Column("idempotency_key", Text, primary_key=True),
    Column("status", Text, nullable=False),
    Column("claim", JSONB, nullable=False),
    _created_at(),
)
