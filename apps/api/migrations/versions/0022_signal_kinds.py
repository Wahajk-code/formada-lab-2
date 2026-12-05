"""Signals of the newer kinds can be saved (ADR 0046, 0047)

event_shift (an order-driven item's latest orders), outlier (far from its peers for weeks) and
late_open (value still open from old orders) were raised by detection but refused by the check on
signal.kind, so a run that selected one could not save its signals.

Revision ID: 0022
Revises: 0021
Create Date: 2026-12-05 12:00:00.000000

"""

from collections.abc import Sequence

from alembic import op

revision: str = "0022"
down_revision: str | Sequence[str] | None = "0021"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD = ("wow_change", "zscore", "threshold", "runout")
NEW = (*OLD, "event_shift", "outlier", "late_open")


def _check(kinds: tuple[str, ...]) -> None:
    allowed = ", ".join(f"'{k}'" for k in kinds)
    op.drop_constraint(op.f("ck_signal_kind"), "signal", type_="check")
    op.create_check_constraint(op.f("ck_signal_kind"), "signal", f"kind IN ({allowed})")


def upgrade() -> None:
    _check(NEW)


def downgrade() -> None:
    op.execute(
        "DELETE FROM signal WHERE kind NOT IN (" + ", ".join(f"'{k}'" for k in OLD) + ")"
    )
    _check(OLD)
