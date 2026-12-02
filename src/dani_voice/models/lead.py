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
    enquiry_property: str | None = None
    enquiry_date: str | None = None
    consent_source: str | None = None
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


SHEET_HEADERS: tuple[str, ...] = (
    "timestamp",
    "masked phone",
    "name",
    "location",
    "budget",
    "BHK/property type",
    "timeline",
    "loan needed",
    "site visit slot",
    "lead score",
    "call duration",
    "call outcome",
    "transcript file path",
)


class CallSheetRow(BaseModel):
    """One-row-per-call payload persisted to Google Sheets or `data/leads_backup.jsonl`."""

    timestamp: str
    masked_phone: str
    name: str
    location: str = ""
    budget: str = ""
    bhk_property_type: str = ""
    timeline: str = ""
    loan_needed: str = ""
    site_visit_slot: str = ""
    lead_score: str = "COLD"
    call_duration: str = "0s"
    call_outcome: str = ""
    transcript_file_path: str = ""

    def to_sheet_values(self) -> list[str]:
        """Serialize into the exact 13-column order expected by Google Sheets."""
        return [
            self.timestamp,
            self.masked_phone,
            self.name,
            self.location,
            self.budget,
            self.bhk_property_type,
            self.timeline,
            self.loan_needed,
            self.site_visit_slot,
            self.lead_score,
            self.call_duration,
            self.call_outcome,
            self.transcript_file_path,
        ]

    def dedup_key(self) -> tuple[str, str, str]:
        """Deterministic key used to prevent duplicate rows during backup sync."""
        if self.transcript_file_path:
            return (self.masked_phone, self.transcript_file_path, "")
        return (self.timestamp, self.masked_phone, self.call_outcome)

    @classmethod
    def from_sheet_values(cls, values: list[str]) -> CallSheetRow:
        """Parse a 13-column Google Sheet row back into a `CallSheetRow`."""
        padded = list(values) + [""] * max(0, len(SHEET_HEADERS) - len(values))
        return cls(
            timestamp=str(padded[0]),
            masked_phone=str(padded[1]),
            name=str(padded[2]),
            location=str(padded[3]),
            budget=str(padded[4]),
            bhk_property_type=str(padded[5]),
            timeline=str(padded[6]),
            loan_needed=str(padded[7]),
            site_visit_slot=str(padded[8]),
            lead_score=str(padded[9] or "COLD"),
            call_duration=str(padded[10] or "0s"),
            call_outcome=str(padded[11]),
            transcript_file_path=str(padded[12]),
        )

    @classmethod
    def from_call_result(
        cls,
        *,
        lead: Lead,
        timestamp: str,
        duration_sec: float,
        call_outcome: str,
        transcript_file_path: str,
    ) -> CallSheetRow:
        """Build a masked `CallSheetRow` from a completed `Lead` and call outcome."""
        loan_str = (
            "yes"
            if lead.qualification.home_loan_needed is True
            else ("no" if lead.qualification.home_loan_needed is False else "")
        )
        visit_slot = (
            f"{lead.site_visit.preferred_date or ''} {lead.site_visit.preferred_time_window or ''}".strip()
            if lead.site_visit.booked
            else ""
        )
        return cls(
            timestamp=timestamp,
            masked_phone=lead.contact.phone_masked,
            name=lead.contact.full_name,
            location=", ".join(lead.qualification.preferred_locations),
            budget=lead.qualification.budget_display or "",
            bhk_property_type=(
                lead.qualification.property_type_bhk
                or lead.qualification.configuration
                or lead.qualification.property_type
                or ""
            ),
            timeline=lead.qualification.timeline_display or "",
            loan_needed=loan_str,
            site_visit_slot=visit_slot,
            lead_score=lead.qualification.lead_score or "COLD",
            call_duration=f"{round(duration_sec, 1)}s",
            call_outcome=call_outcome,
            transcript_file_path=transcript_file_path,
        )
