"""M5: Subject slate slot allocation using Largest Remainder quota conservation."""

from study_camp_rank.group_seat_conserver.contracts import (
    SeatConserverConfig,
    SubjectQuotaAllocation,
    SubjectQuotaPlan,
)
from study_camp_rank.group_seat_conserver.service import GroupSeatConserverService

__all__ = [
    "GroupSeatConserverService",
    "SeatConserverConfig",
    "SubjectQuotaAllocation",
    "SubjectQuotaPlan",
]
