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
    CheckConstraint,
    Column,
    DateTime,
    Float,
    ForeignKeyConstraint,
    Index,
    Integer,
    MetaData,
    Table,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB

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
    CheckConstraint("channel IN ('text')", name="channel_known"),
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
