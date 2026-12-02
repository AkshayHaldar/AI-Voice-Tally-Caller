"""Post-call persistence, DNC update, transcript archival, Sheet sync, and HOT alerts."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from dani_voice.core.orchestrator import TextConversationOrchestrator
from dani_voice.models.lead import CallSheetRow, Lead
from dani_voice.providers.base import LeadStore, NotificationEvent, Notifier
from dani_voice.providers.notifications.console import safe_notify
from dani_voice.storage.dnc import DNCRegistry
from dani_voice.storage.sqlite_store import LocalLeadStatus, SQLiteLeadStore
from dani_voice.storage.transcripts import save_transcript


@dataclass
class PostCallArtifacts:
    """Paths and outcome metadata produced after finalizing a call."""

    audit_log_path: Path
    transcript_path: Path
    call_row: CallSheetRow
    local_status: LocalLeadStatus
    dnc_added: bool
    alert_sent: bool


def derive_local_status(orchestrator: TextConversationOrchestrator) -> LocalLeadStatus:
    """Map conversation state machine outcome to SQLite per-lead status."""
    sm = orchestrator.state_machine
    if sm.not_interested or sm.wrong_number or sm.lead.compliance.dnd:
        return "not_interested"
    if sm.lead.site_visit.booked:
        return "done"
    if sm.callback_time is not None:
        return "callback_requested"
    if sm.end_reason == "no_answer":
        return "no_answer"
    if len(orchestrator.audit_log.turns) <= 1:
        return "called"
    return "answered"


def build_one_line_summary(lead: Lead, outcome: str) -> str:
    """Create a concise one-line masked summary for alerts and SQLite."""
    parts = [f"Outcome={outcome}"]
    if lead.qualification.preferred_locations:
        parts.append(f"Loc={', '.join(lead.qualification.preferred_locations)}")
    if lead.qualification.budget_display:
        parts.append(f"Budget={lead.qualification.budget_display}")
    if lead.qualification.property_type_bhk:
        parts.append(f"Type={lead.qualification.property_type_bhk}")
    if lead.site_visit.booked:
        parts.append(
            f"Visit={lead.site_visit.preferred_date} {lead.site_visit.preferred_time_window}"
        )
    return " | ".join(parts)


async def finalize_and_persist_call(
    orchestrator: TextConversationOrchestrator,
    *,
    lead_store: LeadStore | None = None,
    sqlite_store: SQLiteLeadStore | None = None,
    dnc_registry: DNCRegistry | None = None,
    notifier: Notifier | None = None,
    logs_dir: Path | str = Path("logs/calls"),
    transcripts_dir: Path | str = Path("data/transcripts"),
) -> PostCallArtifacts:
    """Run all post-call durability steps without letting an alert failure crash the call."""
    audit_log_path = orchestrator.finalize_call(logs_dir=logs_dir)
    sm = orchestrator.state_machine
    lead = sm.lead
    lead_score = sm.current_lead_score()
    lead.qualification.lead_score = lead_score

    transcript_path = save_transcript(
        orchestrator.audit_log,
        transcripts_dir=transcripts_dir,
        lead_name=lead.contact.full_name,
        lead_score=lead_score,
    )

    dnc_added = False
    if dnc_registry is not None and (sm.not_interested or sm.wrong_number or lead.compliance.dnd):
        reason = lead.compliance.dnd_reason or sm.end_reason or "not_interested"
        dnc_added = dnc_registry.add(
            lead.contact.phone_e164,
            reason=reason,
            source_call_id=orchestrator.call_id,
        )

    local_status = derive_local_status(orchestrator)
    summary = build_one_line_summary(lead, orchestrator.audit_log.outcome)
    ts_iso = (orchestrator.audit_log.started_at or datetime.now(UTC)).isoformat()

    call_row = CallSheetRow.from_call_result(
        lead=lead,
        timestamp=ts_iso,
        duration_sec=orchestrator.audit_log.duration_sec,
        call_outcome=orchestrator.audit_log.outcome,
        transcript_file_path=str(transcript_path),
    )

    if lead_store is not None:
        await lead_store.record_call_row(call_row)
        await lead_store.update_lead(lead)

    if sqlite_store is not None:
        sqlite_store.record_call_result(
            call_id=orchestrator.call_id,
            lead=lead,
            status=local_status,
            call_outcome=orchestrator.audit_log.outcome,
            call_duration=orchestrator.audit_log.duration_sec,
            transcript_file_path=str(transcript_path),
            summary=summary,
            synced_to_sheets=(lead_store is not None and lead_store.provider_name == "google_sheets"),
        )

    alert_sent = False
    if lead_score == "HOT" and notifier is not None:
        visit_slot = call_row.site_visit_slot
        event = NotificationEvent(
            event_type="hot_lead_escalation",
            lead_id=lead.lead_id,
            lead_name=lead.contact.full_name,
            phone_masked=lead.contact.phone_masked,
            phone_e164=lead.contact.phone_e164,
            summary=summary,
            location=call_row.location,
            budget=call_row.budget,
            bhk=call_row.bhk_property_type,
            timeline=call_row.timeline,
            visit_slot=visit_slot,
            lead_score=lead_score,
            booking=lead.site_visit if lead.site_visit.booked else None,
        )
        alert_sent = await safe_notify(notifier, event)

    return PostCallArtifacts(
        audit_log_path=audit_log_path,
        transcript_path=transcript_path,
        call_row=call_row,
        local_status=local_status,
        dnc_added=dnc_added,
        alert_sent=alert_sent,
    )
