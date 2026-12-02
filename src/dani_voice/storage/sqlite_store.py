"""SQLite local source of truth for per-lead call status, deduplication, and WARM digest."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from dani_voice.models.lead import (
    Lead,
    LeadCompliance,
    LeadContact,
    LeadDialStats,
    LeadQualification,
    LeadSource,
    SiteVisitBooking,
)
from dani_voice.utils.logger import get_logger
from dani_voice.utils.masking import mask_phone
from dani_voice.utils.phone import normalize_indian_phone

logger = get_logger("dani_voice.storage.sqlite")

DEFAULT_SQLITE_PATH = Path("data/leads.db")

LocalLeadStatus = Literal[
    "pending",
    "called",
    "answered",
    "no_answer",
    "not_interested",
    "callback_requested",
    "done",
]

VALID_LOCAL_STATUSES: tuple[str, ...] = (
    "pending",
    "called",
    "answered",
    "no_answer",
    "not_interested",
    "callback_requested",
    "done",
)


class SQLiteLeadStore:
    """Local SQLite database acting as source of truth for per-lead status and idempotency."""

    def __init__(self, db_path: Path | str = DEFAULT_SQLITE_PATH) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS leads (
                    phone_e164 TEXT PRIMARY KEY,
                    lead_id TEXT NOT NULL UNIQUE,
                    phone_masked TEXT NOT NULL,
                    full_name TEXT NOT NULL,
                    source TEXT NOT NULL DEFAULT '',
                    enquiry_property TEXT DEFAULT '',
                    enquiry_date TEXT DEFAULT '',
                    consent_source TEXT DEFAULT '',
                    preferred_language TEXT NOT NULL DEFAULT 'hinglish',
                    status TEXT NOT NULL DEFAULT 'pending',
                    dnd INTEGER NOT NULL DEFAULT 0,
                    dnd_reason TEXT DEFAULT '',
                    lead_score TEXT DEFAULT '',
                    location TEXT DEFAULT '',
                    budget TEXT DEFAULT '',
                    bhk_property_type TEXT DEFAULT '',
                    timeline TEXT DEFAULT '',
                    loan_needed TEXT DEFAULT '',
                    site_visit_slot TEXT DEFAULT '',
                    last_call_outcome TEXT DEFAULT '',
                    last_call_duration REAL DEFAULT 0.0,
                    last_transcript_path TEXT DEFAULT '',
                    last_summary TEXT DEFAULT '',
                    warm_digest_sent INTEGER NOT NULL DEFAULT 0,
                    attempt_count INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    raw_payload TEXT DEFAULT '{}'
                );

                CREATE TABLE IF NOT EXISTS call_history (
                    call_id TEXT PRIMARY KEY,
                    phone_e164 TEXT NOT NULL,
                    lead_id TEXT NOT NULL,
                    timestamp TEXT NOT NULL,
                    status TEXT NOT NULL,
                    call_outcome TEXT NOT NULL,
                    call_duration REAL NOT NULL DEFAULT 0.0,
                    lead_score TEXT NOT NULL DEFAULT '',
                    transcript_file_path TEXT NOT NULL DEFAULT '',
                    synced_to_sheets INTEGER NOT NULL DEFAULT 0,
                    FOREIGN KEY (phone_e164) REFERENCES leads(phone_e164)
                );
                """
            )

    def upsert_lead_from_csv(
        self,
        *,
        lead_id: str,
        name: str,
        phone_e164: str,
        source: str,
        enquiry_property: str = "",
        enquiry_date: str = "",
        consent_source: str = "",
        preferred_language: str = "hinglish",
    ) -> tuple[bool, str]:
        """Insert a new lead as `pending` or update non-status metadata without duplicating calls.

        Idempotency guarantee: if `phone_e164` already exists, its `status`, `attempt_count`,
        and `dnd` flags are preserved so re-importing never re-queues already-processed leads.

        Returns:
            `(inserted_new, status)`
        """
        normalized = normalize_indian_phone(phone_e164)
        if not normalized:
            raise ValueError(f"Invalid Indian mobile number: {phone_e164}")
        masked = mask_phone(normalized)
        now_iso = datetime.now(UTC).isoformat()

        with self._connect() as conn:
            existing = conn.execute(
                "SELECT status, lead_id FROM leads WHERE phone_e164 = ?",
                (normalized,),
            ).fetchone()
            if existing is not None:
                conn.execute(
                    """
                    UPDATE leads
                    SET full_name = ?,
                        source = ?,
                        enquiry_property = ?,
                        enquiry_date = ?,
                        consent_source = ?,
                        preferred_language = ?,
                        updated_at = ?
                    WHERE phone_e164 = ?
                    """,
                    (
                        name.strip() or "Lead",
                        source.strip(),
                        enquiry_property.strip(),
                        enquiry_date.strip(),
                        consent_source.strip(),
                        preferred_language.strip() or "hinglish",
                        now_iso,
                        normalized,
                    ),
                )
                return False, str(existing["status"])

            conn.execute(
                """
                INSERT INTO leads (
                    phone_e164, lead_id, phone_masked, full_name, source,
                    enquiry_property, enquiry_date, consent_source, preferred_language,
                    status, dnd, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', 0, ?, ?)
                """,
                (
                    normalized,
                    lead_id,
                    masked,
                    name.strip() or "Lead",
                    source.strip(),
                    enquiry_property.strip(),
                    enquiry_date.strip(),
                    consent_source.strip(),
                    preferred_language.strip() or "hinglish",
                    now_iso,
                    now_iso,
                ),
            )
            return True, "pending"

    def get_by_phone(self, phone: str) -> dict[str, Any] | None:
        """Fetch a lead row dict by phone number (normalized)."""
        normalized = normalize_indian_phone(phone)
        if not normalized:
            return None
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM leads WHERE phone_e164 = ?",
                (normalized,),
            ).fetchone()
        return dict(row) if row is not None else None

    def get_by_lead_id(self, lead_id: str) -> dict[str, Any] | None:
        """Fetch a lead row dict by `lead_id`."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM leads WHERE lead_id = ?",
                (lead_id,),
            ).fetchone()
        return dict(row) if row is not None else None

    def list_pending_leads(self, limit: int = 50) -> list[Lead]:
        """Return callable leads whose status is `pending` and `dnd = 0`."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM leads
                WHERE status = 'pending' AND dnd = 0
                ORDER BY created_at ASC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [self._row_to_lead(dict(r)) for r in rows]

    def update_status(
        self,
        phone_or_lead_id: str,
        status: LocalLeadStatus,
        *,
        dnd: bool | None = None,
        dnd_reason: str | None = None,
    ) -> bool:
        """Update per-lead status (`pending`, `called`, `answered`, `no_answer`, etc.)."""
        if status not in VALID_LOCAL_STATUSES:
            raise ValueError(f"Unsupported lead status '{status}'")
        normalized = normalize_indian_phone(phone_or_lead_id)
        now_iso = datetime.now(UTC).isoformat()

        with self._connect() as conn:
            if normalized:
                where_col, where_val = "phone_e164", normalized
            else:
                where_col, where_val = "lead_id", phone_or_lead_id

            if dnd is None:
                cur = conn.execute(
                    f"UPDATE leads SET status = ?, updated_at = ? WHERE {where_col} = ?",
                    (status, now_iso, where_val),
                )
            else:
                cur = conn.execute(
                    f"""
                    UPDATE leads
                    SET status = ?, dnd = ?, dnd_reason = COALESCE(?, dnd_reason), updated_at = ?
                    WHERE {where_col} = ?
                    """,
                    (status, 1 if dnd else 0, dnd_reason, now_iso, where_val),
                )
            return cur.rowcount > 0

    def record_call_result(
        self,
        *,
        call_id: str,
        lead: Lead,
        status: LocalLeadStatus,
        call_outcome: str,
        call_duration: float,
        transcript_file_path: str,
        summary: str = "",
        synced_to_sheets: bool = False,
    ) -> None:
        """Persist call outcome, qualification details, transcript path, and call history."""
        if status not in VALID_LOCAL_STATUSES:
            raise ValueError(f"Unsupported lead status '{status}'")
        normalized = normalize_indian_phone(lead.contact.phone_e164) or lead.contact.phone_e164
        now_iso = datetime.now(UTC).isoformat()
        score = lead.qualification.lead_score or "COLD"
        location = ", ".join(lead.qualification.preferred_locations)
        budget = lead.qualification.budget_display or ""
        bhk = lead.qualification.property_type_bhk or lead.qualification.configuration or ""
        timeline = lead.qualification.timeline_display or ""
        loan_needed = (
            "yes"
            if lead.qualification.home_loan_needed is True
            else ("no" if lead.qualification.home_loan_needed is False else "")
        )
        visit_slot = (
            f"{lead.site_visit.preferred_date or ''} {lead.site_visit.preferred_time_window or ''}".strip()
            if lead.site_visit.booked
            else ""
        )

        with self._connect() as conn:
            existing = conn.execute(
                "SELECT attempt_count FROM leads WHERE phone_e164 = ?",
                (normalized,),
            ).fetchone()
            if existing is None:
                conn.execute(
                    """
                    INSERT INTO leads (
                        phone_e164, lead_id, phone_masked, full_name, source,
                        enquiry_property, enquiry_date, consent_source, preferred_language,
                        status, dnd, dnd_reason, lead_score, location, budget,
                        bhk_property_type, timeline, loan_needed, site_visit_slot,
                        last_call_outcome, last_call_duration, last_transcript_path,
                        last_summary, warm_digest_sent, attempt_count, created_at, updated_at,
                        raw_payload
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 1, ?, ?, ?)
                    """,
                    (
                        normalized,
                        lead.lead_id,
                        lead.contact.phone_masked,
                        lead.contact.full_name,
                        lead.source.channel,
                        lead.source.enquiry_property or "",
                        lead.source.enquiry_date or "",
                        lead.source.consent_source or "",
                        lead.contact.preferred_language,
                        status,
                        1 if lead.compliance.dnd else 0,
                        lead.compliance.dnd_reason or "",
                        score,
                        location,
                        budget,
                        bhk,
                        timeline,
                        loan_needed,
                        visit_slot,
                        call_outcome,
                        round(call_duration, 2),
                        transcript_file_path,
                        summary,
                        now_iso,
                        now_iso,
                        json.dumps(lead.model_dump(mode="json"), ensure_ascii=False),
                    ),
                )
            else:
                conn.execute(
                    """
                    UPDATE leads
                    SET full_name = ?,
                        status = ?,
                        dnd = ?,
                        dnd_reason = ?,
                        lead_score = ?,
                        location = ?,
                        budget = ?,
                        bhk_property_type = ?,
                        timeline = ?,
                        loan_needed = ?,
                        site_visit_slot = ?,
                        last_call_outcome = ?,
                        last_call_duration = ?,
                        last_transcript_path = ?,
                        last_summary = ?,
                        warm_digest_sent = CASE WHEN ? = 'WARM' THEN 0 ELSE warm_digest_sent END,
                        attempt_count = attempt_count + 1,
                        updated_at = ?,
                        raw_payload = ?
                    WHERE phone_e164 = ?
                    """,
                    (
                        lead.contact.full_name,
                        status,
                        1 if lead.compliance.dnd else 0,
                        lead.compliance.dnd_reason or "",
                        score,
                        location,
                        budget,
                        bhk,
                        timeline,
                        loan_needed,
                        visit_slot,
                        call_outcome,
                        round(call_duration, 2),
                        transcript_file_path,
                        summary,
                        score,
                        now_iso,
                        json.dumps(lead.model_dump(mode="json"), ensure_ascii=False),
                        normalized,
                    ),
                )

            conn.execute(
                """
                INSERT OR REPLACE INTO call_history (
                    call_id, phone_e164, lead_id, timestamp, status,
                    call_outcome, call_duration, lead_score, transcript_file_path, synced_to_sheets
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    call_id,
                    normalized,
                    lead.lead_id,
                    now_iso,
                    status,
                    call_outcome,
                    round(call_duration, 2),
                    score,
                    transcript_file_path,
                    1 if synced_to_sheets else 0,
                ),
            )

    def list_pending_warm_digest_leads(self) -> list[dict[str, Any]]:
        """Return WARM leads that have not yet been included in a daily digest."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM leads
                WHERE lead_score = 'WARM' AND warm_digest_sent = 0 AND dnd = 0
                ORDER BY updated_at DESC
                """
            ).fetchall()
        return [dict(r) for r in rows]

    def mark_warm_digest_sent(self, phones_or_ids: list[str]) -> int:
        """Mark the given WARM leads as included in a sent daily digest."""
        if not phones_or_ids:
            return 0
        now_iso = datetime.now(UTC).isoformat()
        updated = 0
        with self._connect() as conn:
            for item in phones_or_ids:
                normalized = normalize_indian_phone(item)
                col = "phone_e164" if normalized else "lead_id"
                val = normalized or item
                cur = conn.execute(
                    f"UPDATE leads SET warm_digest_sent = 1, updated_at = ? WHERE {col} = ?",
                    (now_iso, val),
                )
                updated += cur.rowcount
        return updated

    @staticmethod
    def _row_to_lead(row: dict[str, Any]) -> Lead:
        raw_payload = row.get("raw_payload") or "{}"
        if raw_payload and raw_payload != "{}":
            try:
                return Lead.model_validate(json.loads(raw_payload))
            except (ValueError, KeyError, TypeError) as exc:
                logger.debug("Ignoring malformed raw_payload in SQLite row: %s", exc)

        created_at = datetime.fromisoformat(row["created_at"])
        updated_at = datetime.fromisoformat(row["updated_at"])
        lang = row.get("preferred_language") or "hinglish"
        if lang not in {"hi", "en", "hinglish"}:
            lang = "hinglish"

        return Lead(
            lead_id=row["lead_id"],
            created_at=created_at,
            updated_at=updated_at,
            contact=LeadContact(
                full_name=row["full_name"],
                phone_e164=row["phone_e164"],
                phone_masked=row["phone_masked"],
                preferred_language=lang,  # type: ignore[arg-type]
            ),
            source=LeadSource(
                channel=row.get("source") or "csv_import",
                enquiry_property=row.get("enquiry_property") or None,
                enquiry_date=row.get("enquiry_date") or None,
                consent_source=row.get("consent_source") or None,
            ),
            compliance=LeadCompliance(
                consent_to_call=bool(row.get("consent_source") or True),
                dnd=bool(row.get("dnd")),
                dnd_reason=row.get("dnd_reason") or None,
            ),
            qualification=LeadQualification(
                status="new",
                lead_score=row.get("lead_score") or None,
            ),
            site_visit=SiteVisitBooking(),
            dial_stats=LeadDialStats(attempt_count=int(row.get("attempt_count") or 0)),
        )
