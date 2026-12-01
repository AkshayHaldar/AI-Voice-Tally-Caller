"""Pydantic models representing Dani Enterprises property leads."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

LanguageCode = Literal["hi", "en", "hinglish"]
LeadStatus = Literal[
    "new",
    "contacted",
    "qualified",
    "visit_booked",
    "callback",
    "not_interested",
    "unreachable",
]


class LeadContact(BaseModel):
    """Contact details for a lead; logs and prompts must only expose `phone_masked`."""

    full_name: str
    phone_e164: str
    phone_masked: str
    preferred_language: LanguageCode = "hinglish"


class LeadSource(BaseModel):
    """Origin and campaign metadata for an inbound or outbound lead."""

    channel: str
    enquiry_project_id: str | None = None
    campaign: str | None = None


class LeadCompliance(BaseModel):
    """Consent and TRAI Do-Not-Disturb (DND) compliance tracking."""

    consent_to_call: bool = True
    dnd: bool = False
    dnd_reason: str | None = None
    dnd_updated_at: datetime | None = None


class LeadQualification(BaseModel):
    """Real-estate qualification slots collected one question at a time."""

    status: LeadStatus = "new"
    intent: Literal["self_use", "investment"] | None = None
    property_type: Literal["flat", "plot", "villa", "commercial"] | None = None
    configuration: str | None = None
    property_type_bhk: str | None = None
    preferred_locations: list[str] = Field(default_factory=list)
    budget_min_lakhs: float | None = None
    budget_max_lakhs: float | None = None
    budget_display: str | None = None
    timeline_months: int | None = None
    timeline_display: str | None = None
    home_loan_needed: bool | None = None
    lead_score: Literal["HOT", "WARM", "COLD"] | None = None
    notes: str | None = None


class SiteVisitBooking(BaseModel):
    """Scheduled Greater Noida site visit details handed off to a sales manager."""

    booked: bool = False
    project_id: str | None = None
    preferred_date: str | None = None
    preferred_time_window: str | None = None
    assigned_manager: str | None = None
    confirmation_sent: bool = False


class LeadDialStats(BaseModel):
    """Dialing attempt counters and retry tracking."""

    attempt_count: int = 0
    last_attempt_at: datetime | None = None
    next_retry_at: datetime | None = None
    last_call_id: str | None = None


class Lead(BaseModel):
    """Complete lead record persisted by a LeadStore provider."""

    lead_id: str
    created_at: datetime
    updated_at: datetime
    contact: LeadContact
    source: LeadSource
    compliance: LeadCompliance = Field(default_factory=LeadCompliance)
    qualification: LeadQualification = Field(default_factory=LeadQualification)
    site_visit: SiteVisitBooking = Field(default_factory=SiteVisitBooking)
    dial_stats: LeadDialStats = Field(default_factory=LeadDialStats)
