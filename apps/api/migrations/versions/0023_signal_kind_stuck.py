"""Signals of kind stuck can be saved: a balance held for months (ADR 0051)

Revision ID: 0023
Revises: 0022
Create Date: 2026-12-05 18:00:00.000000

"""

from collections.abc import Sequence

from alembic import op

revision: str = "0023"
down_revision: str | Sequence[str] | None = "0022"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD = ("wow_change", "zscore", "threshold", "runout", "event_shift", "outlier", "late_open")
NEW = (*OLD, "stuck")


def _check(kinds: tuple[str, ...]) -> None:
    allowed = ", ".join(f"'{k}'" for k in kinds)
    op.drop_constraint(op.f("ck_signal_kind"), "signal", type_="check")
    op.create_check_constraint(op.f("ck_signal_kind"), "signal", f"kind IN ({allowed})")


def upgrade() -> None:
    _check(NEW)


def downgrade() -> None:
    op.execute("DELETE FROM signal WHERE kind = 'stuck'")
    _check(OLD)
