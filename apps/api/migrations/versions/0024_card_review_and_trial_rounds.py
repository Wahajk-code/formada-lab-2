"""Our reviewer's verdict on each trial card, and trial rounds (ADR 0052)

card_review: one verdict per card (actionable, rewrite, not_relevant, impossible, wrong) with
reason codes and a note, plus a copy of the card as it was read. Each workspace learns from its own
reviews. Internal work: the client app never reads this table.

run.type 'trial' and run.as_of: a trial round writes cards for an earlier week from the saved
numbers of the latest run, without reading the warehouse again.

Revision ID: 0024
Revises: 0023
Create Date: 2026-12-05 21:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0024"
down_revision: str | Sequence[str] | None = "0023"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_TYPES = ("weekly", "daily_check", "remeasure", "manual")
NEW_TYPES = (*OLD_TYPES, "trial")
VERDICTS = ("actionable", "rewrite", "not_relevant", "impossible", "wrong")


def _types(kinds: tuple[str, ...]) -> None:
    allowed = ", ".join(f"'{k}'" for k in kinds)
    op.drop_constraint(op.f("ck_run_type"), "run", type_="check")
    op.create_check_constraint(op.f("ck_run_type"), "run", f"type IN ({allowed})")


def upgrade() -> None:
    _types(NEW_TYPES)
    op.add_column("run", sa.Column("as_of", sa.Date(), nullable=True))
    op.create_table(
        "card_review",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("tenant_id", sa.UUID(), nullable=False),
        sa.Column("card_id", sa.UUID(), nullable=True),
        sa.Column("run_id", sa.UUID(), nullable=True),
        sa.Column("role_node_id", sa.UUID(), nullable=True),
        sa.Column("metric_key", sa.String(length=80), nullable=True),
        sa.Column("signal_kind", sa.String(length=20), nullable=True),
        sa.Column("entity", sa.String(length=200), nullable=True),
        sa.Column("fingerprint", sa.String(length=400), nullable=False),
        sa.Column("verdict", sa.String(length=15), nullable=False),
        sa.Column(
            "reasons",
            postgresql.ARRAY(sa.String(length=30)),
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("card", postgresql.JSONB(), nullable=False),
        sa.Column("reviewer", sa.String(length=320), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.CheckConstraint(
            "verdict IN (" + ", ".join(f"'{v}'" for v in VERDICTS) + ")",
            name=op.f("ck_card_review_verdict"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenant.id"], name=op.f("fk_card_review_tenant_id_tenant"),
            ondelete="CASCADE",
        ),  # fmt: skip
        sa.ForeignKeyConstraint(
            ["card_id"], ["insight_card.id"], name=op.f("fk_card_review_card_id_insight_card"),
            ondelete="SET NULL",
        ),  # fmt: skip
        sa.ForeignKeyConstraint(
            ["run_id"], ["run.id"], name=op.f("fk_card_review_run_id_run"), ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["role_node_id"], ["role_node.id"], name=op.f("fk_card_review_role_node_id_role_node"),
            ondelete="SET NULL",
        ),  # fmt: skip
        sa.PrimaryKeyConstraint("id", name=op.f("pk_card_review")),
        sa.UniqueConstraint("card_id", name=op.f("uq_card_review_card_id")),
    )
    op.create_index("ix_card_review_tenant_id", "card_review", ["tenant_id"])
    op.create_index("ix_card_review_role", "card_review", ["role_node_id", "created_at"])
    op.execute("ALTER TABLE card_review ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE card_review FORCE ROW LEVEL SECURITY")
    using = "tenant_id = app_tenant_id()"
    op.execute(
        f"CREATE POLICY tenant_isolation ON card_review USING ({using}) WITH CHECK ({using})"
    )
    op.execute("REVOKE ALL ON card_review FROM app_user")  # our team's work, not the client's


def downgrade() -> None:
    op.drop_table("card_review")
    op.drop_column("run", "as_of")
    op.execute("DELETE FROM run WHERE type = 'trial'")
    _types(OLD_TYPES)
