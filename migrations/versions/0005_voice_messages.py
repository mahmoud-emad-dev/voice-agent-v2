"""Spoken turns in the same conversation: messages may come from the voice channel.

Revision 0005, after 0004. Widens the messages' channel check from ('text') to
('text', 'voice'). Expand-only: every existing row stays valid. Rolling the code back to a
release before 0005 is safe only while no voice message is stored (older code reads the
channel as text only); the database itself needs no downgrade for that.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint(op.f("ck_messages_channel_known"), "messages", type_="check")
    op.create_check_constraint(
        op.f("ck_messages_channel_known"), "messages", "channel IN ('text', 'voice')"
    )


def downgrade() -> None:
    # Refused (by the check) while voice messages exist: they are conversation, not scratch.
    op.drop_constraint(op.f("ck_messages_channel_known"), "messages", type_="check")
    op.create_check_constraint(op.f("ck_messages_channel_known"), "messages", "channel IN ('text')")
