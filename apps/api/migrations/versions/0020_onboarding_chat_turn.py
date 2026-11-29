"""The onboarding chat, recorded on the server (ADR 0036)

Every message of the team's conversation with the engineering assistant is kept here, one row per
message, in order. "Clear" and going live only hide a conversation (archived), they never delete it:
what was asked and answered while a customer was onboarded is part of the record. Internal work: the
client app never reads this table.

Revision ID: 0020
Revises: 0019
Create Date: 2026-11-29 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0020"
down_revision: str | Sequence[str] | None = "0019"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "onboarding_chat_turn",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("tenant_id", sa.UUID(), nullable=False),
        sa.Column("seq", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("author", sa.String(length=320), nullable=False),
        sa.Column("turn", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("archived", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenant.id"],
            name=op.f("fk_onboarding_chat_turn_tenant_id_tenant"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_onboarding_chat_turn")),
    )
    op.create_index("ix_onboarding_chat_turn_tenant_id", "onboarding_chat_turn", ["tenant_id"])
    op.create_index(
        "ix_onboarding_chat_turn_order", "onboarding_chat_turn", ["tenant_id", "archived", "seq"]
    )
    op.execute("ALTER TABLE onboarding_chat_turn ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE onboarding_chat_turn FORCE ROW LEVEL SECURITY")
    using = "tenant_id = app_tenant_id()"
    op.execute(
        f"CREATE POLICY tenant_isolation ON onboarding_chat_turn USING ({using}) WITH CHECK ({using})"
    )
    op.execute("REVOKE ALL ON onboarding_chat_turn FROM app_user")  # our team's work


def downgrade() -> None:
    op.drop_table("onboarding_chat_turn")
