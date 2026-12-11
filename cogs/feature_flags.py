"""Limites e flags de produto sem acoplar o bot a um provedor de cobrança."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, cast

PlanTier = Literal["free", "premium", "admin"]


@dataclass(frozen=True, slots=True)
class FeatureLimits:
    queue_limit: int
    playlist_limit: int
    history_limit: int
    advanced_filters: bool
    always_on: bool
    multiple_players: bool


PLAN_LIMITS: dict[PlanTier, FeatureLimits] = {
    "free": FeatureLimits(100, 10, 25, False, False, False),
    "premium": FeatureLimits(500, 100, 250, True, True, True),
    "admin": FeatureLimits(1000, 1000, 1000, True, True, True),
}


def limits_for(plan: str) -> FeatureLimits:
    if plan not in PLAN_LIMITS:
        return PLAN_LIMITS["free"]
    return PLAN_LIMITS[cast(PlanTier, plan)]
