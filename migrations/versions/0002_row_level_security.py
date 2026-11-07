"""Row-level security on the tenant-owned state tables.

Revision 0002, after 0001.

Defense in depth under the queries' own scoping: the service role sees and writes only
rows of the tenant and site its transaction declared (`vagent.tenant_id`, `vagent.site_id`,
set per transaction by the service). Unset, the comparison is NULL: no rows. The schema
owner (migrations, maintenance) is not subject to these policies.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = ("visitors", "sessions", "messages")
SCOPE = (
    "tenant_id = current_setting('vagent.tenant_id', true)"
    " AND site_id = current_setting('vagent.site_id', true)"
)


def upgrade() -> None:
    for table in TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        # USING filters what is read, updated and deleted; WITH CHECK what is written.
        op.execute(f"CREATE POLICY site_scope ON {table} USING ({SCOPE}) WITH CHECK ({SCOPE})")


def downgrade() -> None:
    for table in TABLES:
        op.execute(f"DROP POLICY site_scope ON {table}")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")
