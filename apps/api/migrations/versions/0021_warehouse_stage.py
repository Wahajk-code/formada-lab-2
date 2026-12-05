"""Remember the big reads Snowflake still holds (ADR 0040)

One row per (workspace, shape, exact source SQL on one connection): the query id of the stored
result inside the customer's account, and when we stop trusting it. No customer data is stored
here, only the id. Internal work: the client app never reads this table.

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-04 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0021"
down_revision: str | Sequence[str] | None = "0020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "warehouse_stage",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("tenant_id", sa.UUID(), nullable=False),
        sa.Column("shape", sa.String(length=60), nullable=False),
        sa.Column("source_key", sa.String(length=64), nullable=False),
        sa.Column("query_id", sa.String(length=40), nullable=False),
        sa.Column("row_count", sa.BigInteger(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenant.id"],
            name=op.f("fk_warehouse_stage_tenant_id_tenant"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_warehouse_stage")),
        sa.UniqueConstraint("tenant_id", "shape", "source_key", name="uq_warehouse_stage_source"),
    )
    op.create_index("ix_warehouse_stage_tenant_id", "warehouse_stage", ["tenant_id"])
    op.execute("ALTER TABLE warehouse_stage ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE warehouse_stage FORCE ROW LEVEL SECURITY")
    using = "tenant_id = app_tenant_id()"
    op.execute(
        f"CREATE POLICY tenant_isolation ON warehouse_stage USING ({using}) WITH CHECK ({using})"
    )
    op.execute("REVOKE ALL ON warehouse_stage FROM app_user")  # our team's work


def downgrade() -> None:
    op.drop_table("warehouse_stage")
