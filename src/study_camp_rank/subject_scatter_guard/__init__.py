"""M3: Subject theme sliding-window scatter guard with strategy hash invalidation."""

from study_camp_rank.subject_scatter_guard.contracts import (
    ScatteredCampSlot,
    ScatteredSlateResult,
    ScatterGuardConfig,
)
from study_camp_rank.subject_scatter_guard.service import SubjectScatterGuardService

__all__ = [
    "ScatterGuardConfig",
    "ScatteredCampSlot",
    "ScatteredSlateResult",
    "SubjectScatterGuardService",
]
