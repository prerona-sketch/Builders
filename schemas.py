# schemas.py - Complete Pydantic v2 Data Contract
import math
from typing import Dict, List, Optional
from pydantic import BaseModel, Field, field_validator, model_serializer, model_validator

STATUSES = {"SCHEDULED", "COMPLETED", "CANCELLED"}
ACTIONS = {"MOVED", "RELOCATED", "CANCELLED", "UNCHANGED", "RESTAFFED", "REINSTATED"}
UPDATE_TYPES = {"speaker_cancel", "venue_close", "budget_change"}


# ==========================================
# 1. INPUT DATA MODELS
# ==========================================

class TimeConfig(BaseModel):
    days: int = Field(default=3, gt=0)
    slots_per_day: int = Field(default=8, gt=0)  # 24 total slots (0..23)


class VenueInput(BaseModel):
    id: str = Field(min_length=1, pattern=r"\S")
    capacity: int = Field(gt=0)
    cost_per_slot: float = Field(ge=0)
    closed_slots: List[int] = Field(default_factory=list)
    facilities: List[str] = Field(default_factory=list)          # EXT (optional): e.g. ["projector", "stage"]

    @field_validator("id", mode="before")
    @classmethod
    def strip_id(cls, v):
        if isinstance(v, str):
            return v.strip()
        return v

    @field_validator("closed_slots")
    @classmethod
    def unique_closed_slots(cls, v: List[int]) -> List[int]:
        if len(v) != len(set(v)):
            raise ValueError("duplicate slots in closed_slots")
        return v


class EventInput(BaseModel):
    id: str = Field(min_length=1, pattern=r"\S")
    name: str = Field(min_length=1, pattern=r"\S")
    attendance: int = Field(gt=0)
    priority: int = Field(ge=1, le=4)
    duration: int = Field(default=1, ge=1, le=24)
    min_staff: int = Field(default=1, ge=0)
    base_cost: float = Field(ge=0, allow_inf_nan=False)
    speaker: Optional[str] = None
    backup_speakers: List[str] = Field(default_factory=list)      # EXT (optional): qualified substitutes
    preferred_slot: Optional[int] = None
    roles: Dict[str, int] = Field(default_factory=dict)          # EXT (optional): {"Technical": 2, "Security": 1}
    required_facilities: List[str] = Field(default_factory=list)  # EXT (optional)

    @field_validator("id", "speaker", mode="before")
    @classmethod
    def strip_ids(cls, v):
        if v is None:
            return None
        if isinstance(v, str):
            return v.strip()
        return v


class VolunteerInput(BaseModel):
    id: str = Field(min_length=1, pattern=r"\S")
    available_slots: List[int] = Field(default_factory=list)
    max_hours: int = Field(default=8, gt=0)
    skills: List[str] = Field(default_factory=list)              # EXT (optional): roles this person can fill

    @field_validator("available_slots")
    @classmethod
    def unique_available_slots(cls, v: List[int]) -> List[int]:
        if len(v) != len(set(v)):
            raise ValueError("duplicate slots in available_slots")
        return v
    @field_validator("id", mode="before")
    @classmethod
    def strip_id(cls, v):
        if isinstance(v, str):
            return v.strip()
        return v

class SpeakerInput(BaseModel):
    id: str = Field(min_length=1, pattern=r"\S")
    unavailable_slots: List[int] = Field(default_factory=list)

    @field_validator("id", mode="before")
    @classmethod
    def strip_id(cls, v):
        if isinstance(v, str):
            return v.strip()
        return v

    @field_validator("unavailable_slots")
    @classmethod
    def unique_unavailable_slots(cls, v: List[int]) -> List[int]:
        if len(v) != len(set(v)):
            raise ValueError("duplicate slots in unavailable_slots")
        return v


class UpdateInput(BaseModel):
    at_slot: int
    type: str
    speaker: Optional[str] = None
    venues: Optional[List[str]] = None
    new_budget: Optional[float] = Field(default=None, ge=0, allow_inf_nan=False)

    @field_validator("type")
    @classmethod
    def norm_type(cls, v: str) -> str:
        v = v.strip().lower()
        if v not in UPDATE_TYPES:
            raise ValueError(f"unknown update type: {v}")
        return v

    @field_validator("venues")
    @classmethod
    def check_venues(cls, v: Optional[List[str]]) -> Optional[List[str]]:
        if v is None:
            return v
        cleaned = [item.strip() for item in v]
        if any(not item for item in cleaned):
            raise ValueError("venue id in update.venues must not be empty or whitespace")
        if len(cleaned) != len(set(cleaned)):
            raise ValueError("duplicate venue ids in update.venues")
        return cleaned

    @model_validator(mode="after")
    def needs_fields(self):
        if self.speaker is not None:
            self.speaker = self.speaker.strip()

        if self.type == "speaker_cancel" and not self.speaker:
            raise ValueError("speaker_cancel needs 'speaker'")

        if self.type == "venue_close" and not self.venues:
            raise ValueError("venue_close needs 'venues'")

        if self.type == "budget_change" and self.new_budget is None:
            raise ValueError("budget_change needs 'new_budget'")

        return self

    @model_validator(mode="after")
    def reject_irrelevant_fields(self):
        if self.type == "speaker_cancel":
            if self.venues is not None or self.new_budget is not None:
                raise ValueError(
                    "speaker_cancel only accepts the speaker field"
                )

        elif self.type == "venue_close":
            if self.speaker is not None or self.new_budget is not None:
                raise ValueError(
                    "venue_close only accepts the venues field"
                )

        elif self.type == "budget_change":
            if self.speaker is not None or self.venues is not None:
                raise ValueError(
                    "budget_change only accepts the new_budget field"
                )

        return self


# ==========================================
# 2. OUTPUT DATA MODELS
# ==========================================

class ScheduledEventOutput(BaseModel):
    id: str = Field(min_length=1, pattern=r"\S")
    status: str = "SCHEDULED"
    slot: Optional[int] = Field(default=None, ge=0)    # None if cancelled
    venue: Optional[str] = None   # None if cancelled
    volunteers: List[str] = Field(default_factory=list)
    cost: float = Field(default=0.0, ge=0, allow_inf_nan=False)
    speaker: Optional[str] = None  # EXT: only emitted when a backup speaker replaced the original

    @model_serializer(mode="wrap")
    def _drop_empty_speaker(self, handler):
        d = handler(self)
        if d.get("speaker") is None:
            d.pop("speaker", None)
        return d

    @field_validator("id", "venue", mode="before")
    @classmethod
    def strip_ids(cls, v):
        if v is None:
            return None
        if isinstance(v, str):
            return v.strip()
        return v

    @field_validator("status")
    @classmethod
    def norm_status(cls, v: str) -> str:
        v = v.strip().upper()
        if v not in STATUSES:
            raise ValueError(f"unknown status: {v}")
        return v

    @field_validator("volunteers")
    @classmethod
    def unique_volunteers(cls, v: List[str]) -> List[str]:
        cleaned = [item.strip() for item in v]

        if any(not item for item in cleaned):
            raise ValueError("volunteer ids must not be empty")

        if len(cleaned) != len(set(cleaned)):
            raise ValueError("duplicate volunteer ids in event")

        return cleaned

    @model_validator(mode="after")
    def consistent(self):
        if self.status == "CANCELLED":
            if (
                self.slot is not None
                or self.venue is not None
                or self.cost != 0
                or self.volunteers
            ):
                raise ValueError(
                    f"{self.id}: cancelled event must have no slot, venue, cost or volunteers"
                )
        else:
            if self.slot is None or self.venue is None:
                raise ValueError(
                    f"{self.id}: {self.status} event needs slot and venue"
                )

        return self


class ChangeLogItemOutput(BaseModel):
    event: str = Field(min_length=1, pattern=r"\S")
    action: str
    reason_code: str
    reason: str
    cost_delta: float = Field(default=0.0, allow_inf_nan=False)

    @field_validator("event", mode="before")
    @classmethod
    def strip_event_id(cls, v):
        if isinstance(v, str):
            return v.strip()
        return v

    @field_validator("action")
    @classmethod
    def norm_action(cls, v: str) -> str:
        v = v.strip().upper()
        if v not in ACTIONS:
            raise ValueError(f"unknown action: {v}")
        return v

    @field_validator("reason_code")
    @classmethod
    def norm_reason_code(cls, v: str) -> str:
        v = v.strip().upper()
        if not v:
            raise ValueError("reason_code must not be empty")
        return v

    @field_validator("reason")
    @classmethod
    def validate_reason(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("reason must not be empty")
        return v

class ImpactSummary(BaseModel):
    """What the latest update changed compared with the previous version."""
    update: str
    moved: int = 0
    cancelled: int = 0
    reinstated: int = 0
    restaffed: int = 0
    spend_before: float = 0.0
    spend_after: float = 0.0
    spend_change: float = 0.0
    events_running_before: int = 0
    events_running_after: int = 0
    unassigned_before: int = 0
    unassigned_after: int = 0
    volunteers_never_used: int = 0     # EXT: volunteers with no event at all (completed or upcoming) in this version
    summary: str = ""


class OptimizationResponse(BaseModel):
    version: int = Field(gt=0)
    now: int = Field(ge=0)
    usable_budget: Optional[float] = Field(default=None, allow_inf_nan=False) # Optional for baseline compatibility
    events: List[ScheduledEventOutput]
    total_spend: float = Field(ge=0, allow_inf_nan=False)
    remaining_funds: float = Field(ge=0, allow_inf_nan=False)
    unassigned_volunteers: List[str] = Field(default_factory=list)
    change_log: List[ChangeLogItemOutput] = Field(default_factory=list)
    impact: Optional[ImpactSummary] = None  # None for the baseline version

    @field_validator("unassigned_volunteers")
    @classmethod
    def unique_unassigned_volunteers(cls, v: List[str]) -> List[str]:
        cleaned = [item.strip() for item in v]

        if any(not item for item in cleaned):
            raise ValueError("unassigned volunteer ids must not be empty")

        if len(cleaned) != len(set(cleaned)):
            raise ValueError("duplicate volunteer ids in unassigned_volunteers")

        return cleaned

    @model_validator(mode="after")
    def no_duplicates(self):
        ids = [e.id for e in self.events]

        if len(ids) != len(set(ids)):
            raise ValueError("duplicate event ids in output")

        # D1: Total spend must equal sum of event costs
        event_cost_total = sum(e.cost for e in self.events)

        # D2: A volunteer cannot be both assigned and unassigned
        assigned_volunteers = {
            volunteer_id
            for event in self.events
            if event.status == "SCHEDULED"
            for volunteer_id in event.volunteers
        }

        # D3: Every change-log event must exist in output events
        event_ids = {event.id for event in self.events}

        for change in self.change_log:
            if change.event not in event_ids:
                raise ValueError(
                    f"change log references unknown event: {change.event}"
                )

        unassigned_volunteers = set(self.unassigned_volunteers)

        if assigned_volunteers & unassigned_volunteers:
            raise ValueError(
                "a volunteer cannot be both assigned and unassigned"
            )

        if not math.isclose(
            self.total_spend,
            event_cost_total,
            rel_tol=1e-9,
            abs_tol=1e-6
        ):
            raise ValueError(
                "total_spend must equal the sum of event costs"
            )

        if self.usable_budget is not None:
            calculated = self.total_spend + self.remaining_funds

            if not math.isclose(
                calculated,
                self.usable_budget,
                rel_tol=1e-9,
                abs_tol=1e-6
            ):
                raise ValueError(
                    "total_spend + remaining_funds must equal usable_budget"
                )

        return self


# ==========================================
# 3. REQUEST WRAPPER MODEL WITH CROSS-CHECKS
# ==========================================

class OptimizationRequest(BaseModel):
    budget: float = Field(default=500000.0, ge=0, allow_inf_nan=False)
    budget_is_remaining: bool = True
    time: TimeConfig = Field(default_factory=TimeConfig)
    venues: List[VenueInput] = Field(min_length=1)
    events: List[EventInput] = Field(min_length=1)
    volunteers: List[VolunteerInput] = Field(min_length=1)
    speakers: List[SpeakerInput] = Field(default_factory=list)
    current_schedule: Optional[OptimizationResponse] = None
    update: Optional[UpdateInput] = None

    @model_validator(mode="after")
    def cross_checks(self):
        n = self.time.days * self.time.slots_per_day

        def unique(items, what):
            ids = [i.id.strip() for i in items]

            if any(not item for item in ids):
                raise ValueError(f"empty {what} id")

            if len(ids) != len(set(ids)):
                raise ValueError(f"duplicate {what} ids")

            for item, clean_id in zip(items, ids):
                item.id = clean_id

        unique(self.venues, "venue")
        unique(self.events, "event")
        unique(self.volunteers, "volunteer")
        unique(self.speakers, "speaker")

        def in_range(slots, who):
            if any(not 0 <= s < n for s in slots):
                raise ValueError(f"{who}: slot outside 0..{n - 1}")

        for v in self.venues:
            in_range(v.closed_slots, v.id)
        for w in self.volunteers:
            in_range(w.available_slots, w.id)
        for s in self.speakers:
            in_range(s.unavailable_slots, s.id)
        spd = self.time.slots_per_day

        for e in self.events:
            if e.preferred_slot is not None:
                in_range([e.preferred_slot], e.id)

                end = e.preferred_slot + e.duration

                if end > n:
                    raise ValueError(f"{e.id}: event duration exceeds schedule")

                if e.preferred_slot // spd != (end - 1) // spd:
                    raise ValueError(f"{e.id}: event crosses a day boundary")

        if self.speakers:
            known = {s.id for s in self.speakers}
            for e in self.events:
                if e.speaker and e.speaker not in known:
                    raise ValueError(f"{e.id}: unknown speaker {e.speaker}")

        if self.update:
            in_range([self.update.at_slot], "update.at_slot")
            if self.update.speaker and self.speakers and \
               self.update.speaker not in {s.id for s in self.speakers}:
                raise ValueError("update: unknown speaker")
            if self.update.venues and \
               not set(self.update.venues) <= {v.id for v in self.venues}:
                raise ValueError("update: unknown venue")

        if self.current_schedule:
            cs = self.current_schedule
            if cs.now >= n:
                raise ValueError(
                    f"current_schedule.now must be less than {n}"
                )
            event_ids = {e.id for e in self.events}
            venue_ids = {v.id for v in self.venues}
            vol_ids = {w.id for w in self.volunteers}
            for ev in cs.events:
                if ev.id not in event_ids:
                    raise ValueError(f"current_schedule: unknown event {ev.id}")
                if ev.venue is not None and ev.venue not in venue_ids:
                    raise ValueError(f"current_schedule: unknown venue {ev.venue}")
                for v in ev.volunteers:
                    if v not in vol_ids:
                        raise ValueError(f"current_schedule: unknown volunteer {v}")
                if ev.slot is not None:
                    in_range([ev.slot], f"current_schedule {ev.id}")

                    event = next(e for e in self.events if e.id == ev.id)
                    end = ev.slot + event.duration

                    if end > n:
                        raise ValueError(
                            f"{ev.id}: current schedule event exceeds schedule"
                        )

                    if ev.slot // spd != (end - 1) // spd:
                        raise ValueError(
                            f"{ev.id}: current schedule event crosses a day boundary"
                        )
            for v in cs.unassigned_volunteers:
                if v not in vol_ids:
                    raise ValueError(f"current_schedule: unknown unassigned volunteer {v}")
        return self
