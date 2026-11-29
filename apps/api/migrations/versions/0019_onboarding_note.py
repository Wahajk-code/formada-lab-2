"""Standing notes: decisions the team saves once and every later run of a step follows

A note is one decision in the team's own words ("stock rows before March are carried forward:
ignore them"). It belongs to one onboarding step, or to all of them, and is added to what the AI
is told on every run of that step. Internal work: the client app never reads this table.

Revision ID: 0019
Revises: 0018
Create Date: 2026-11-29 10:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0019"
down_revision: str | Sequence[str] | None = "0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "onboarding_note",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("tenant_id", sa.UUID(), nullable=False),
        sa.Column("step", sa.String(length=20), nullable=True),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("source", sa.String(length=10), server_default="manual", nullable=False),
        sa.Column("active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("created_by", sa.String(length=320), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.CheckConstraint(
            "step IS NULL OR step IN ('discovery', 'mapping', 'org', 'metrics', 'rules')",
            name=op.f("ck_onboarding_note_step"),
        ),
        sa.CheckConstraint(
            "source IN ('manual', 'chat')", name=op.f("ck_onboarding_note_source")
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenant.id"],
            name=op.f("fk_onboarding_note_tenant_id_tenant"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_onboarding_note")),
    )
    op.create_index("ix_onboarding_note_tenant_id", "onboarding_note", ["tenant_id"])
    op.execute("ALTER TABLE onboarding_note ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE onboarding_note FORCE ROW LEVEL SECURITY")
    using = "tenant_id = app_tenant_id()"
    op.execute(
        f"CREATE POLICY tenant_isolation ON onboarding_note USING ({using}) WITH CHECK ({using})"
    )
    op.execute("REVOKE ALL ON onboarding_note FROM app_user")  # our team's work, not the client's


def downgrade() -> None:
    op.drop_table("onboarding_note")
