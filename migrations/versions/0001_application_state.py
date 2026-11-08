"""Application state: tenants, sites, visitors, sessions, messages.

Revision 0001, the first.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "tenants",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("id ~ '^[a-z0-9][a-z0-9-]{0,63}$'", name=op.f("ck_tenants_id_slug")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_tenants")),
    )
    op.create_table(
        "sites",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("id ~ '^[a-z0-9][a-z0-9-]{0,63}$'", name=op.f("ck_sites_id_slug")),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"], name=op.f("fk_sites_tenants"), ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sites")),
        sa.UniqueConstraint("tenant_id", "id", name=op.f("uq_sites_tenant_id_id")),
    )
    op.create_table(
        "visitors",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("site_id", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "last_seen_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "site_id"],
            ["sites.tenant_id", "sites.id"],
            name=op.f("fk_visitors_sites"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_visitors")),
        sa.UniqueConstraint(
            "tenant_id", "site_id", "id", name=op.f("uq_visitors_tenant_id_site_id_id")
        ),
    )
    op.create_index(op.f("ix_visitors_last_seen_at"), "visitors", ["last_seen_at"], unique=False)
    op.create_table(
        "sessions",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("site_id", sa.Text(), nullable=False),
        sa.Column("visitor_id", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("next_seq", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("summary_text", sa.Text(), nullable=True),
        sa.Column("summary_covers", sa.Integer(), nullable=True),
        sa.Column("summary_source", sa.Text(), nullable=True),
        sa.Column("summary_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("page", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column(
            "cart",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{\"lines\": []}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "proposals",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("lease_token", sa.Text(), nullable=True),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "jsonb_typeof(proposals) = 'array'", name=op.f("ck_sessions_proposals_array")
        ),
        sa.CheckConstraint(
            "(lease_token IS NULL) = (lease_until IS NULL)", name=op.f("ck_sessions_lease_complete")
        ),
        sa.CheckConstraint(
            "(summary_text IS NULL) = (summary_covers IS NULL)"
            " AND (summary_text IS NULL) = (summary_source IS NULL)"
            " AND (summary_text IS NULL) = (summary_at IS NULL)",
            name=op.f("ck_sessions_summary_complete"),
        ),
        sa.CheckConstraint("length(id) BETWEEN 16 AND 64", name=op.f("ck_sessions_id_length")),
        sa.CheckConstraint("next_seq >= 0", name=op.f("ck_sessions_next_seq_positive")),
        sa.CheckConstraint("summary_covers >= 1", name=op.f("ck_sessions_summary_covers_positive")),
        sa.ForeignKeyConstraint(
            ["tenant_id", "site_id", "visitor_id"],
            ["visitors.tenant_id", "visitors.site_id", "visitors.id"],
            name=op.f("fk_sessions_visitors"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "site_id"],
            ["sites.tenant_id", "sites.id"],
            name=op.f("fk_sessions_sites"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sessions")),
        sa.UniqueConstraint(
            "tenant_id", "site_id", "id", name=op.f("uq_sessions_tenant_id_site_id_id")
        ),
    )
    op.create_index(op.f("ix_sessions_expires_at"), "sessions", ["expires_at"], unique=False)
    op.create_index(op.f("ix_sessions_visitor_id"), "sessions", ["visitor_id"], unique=False)
    op.create_table(
        "messages",
        sa.Column("session_id", sa.Text(), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("site_id", sa.Text(), nullable=False),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("channel", sa.Text(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("channel IN ('text')", name=op.f("ck_messages_channel_known")),
        sa.CheckConstraint("role IN ('user', 'assistant')", name=op.f("ck_messages_role_known")),
        sa.CheckConstraint("length(content) > 0", name=op.f("ck_messages_content_present")),
        sa.CheckConstraint("seq >= 0", name=op.f("ck_messages_seq_positive")),
        sa.ForeignKeyConstraint(
            ["tenant_id", "site_id", "session_id"],
            ["sessions.tenant_id", "sessions.site_id", "sessions.id"],
            name=op.f("fk_messages_sessions"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("session_id", "seq", name=op.f("pk_messages")),
    )


def downgrade() -> None:
    op.drop_table("messages")
    op.drop_index(op.f("ix_sessions_visitor_id"), table_name="sessions")
    op.drop_index(op.f("ix_sessions_expires_at"), table_name="sessions")
    op.drop_table("sessions")
    op.drop_index(op.f("ix_visitors_last_seen_at"), table_name="visitors")
    op.drop_table("visitors")
    op.drop_table("sites")
    op.drop_table("tenants")
