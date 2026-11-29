"""Hand what onboarding learned to the AIs that work after it (see domain/onboarding_context).

Only an APPROVED Discovery counts for the card writer: what the team has not signed off is not yet
something the customer's owner should read about their data.
"""

from typing import Any

from sqlalchemy import select

from app.domain import onboarding_context as oc
from app.models import OnboardingStep
from app.services.metric_shapes import template_shapes


async def load(s: Any) -> dict[str, Any] | None:
    """The newest approved Discovery with its profile and the checks the team ran, or None."""
    row = await s.scalar(
        select(OnboardingStep)
        .where(OnboardingStep.step == "discovery", OnboardingStep.status == "approved")
        .order_by(OnboardingStep.approved_at.desc().nulls_last(), OnboardingStep.created_at.desc())
        .limit(1)
    )
    if row is None or not row.output or row.output.get("raw"):
        return None
    return {
        "out": row.output,
        "profile": (row.input or {}).get("profile") or {},
        "probes": (row.checks or {}).get("probes") or [],
    }


def caveats(ctx: dict[str, Any] | None, template_key: str) -> list[str]:
    """The limits of the data behind one metric, from the area its standard shape belongs to."""
    if not ctx:
        return []
    area = oc.SHAPE_AREA.get(template_shapes().get(template_key, ""))
    if area is None:
        return []
    return oc.caveats_for_area(ctx["out"], ctx["profile"], ctx["probes"], area)
