"""Google Sheets LeadStore adapter with service-account auth, backoff retries, and backup."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

from dani_voice.models.lead import SHEET_HEADERS, CallSheetRow, Lead, SiteVisitBooking
from dani_voice.providers.base import LeadStore
from dani_voice.providers.crm.backup import DEFAULT_BACKUP_PATH, BackupLeadQueue
from dani_voice.storage.dnc import DNCRegistry
from dani_voice.storage.sqlite_store import SQLiteLeadStore
from dani_voice.utils.logger import get_logger

logger = get_logger("dani_voice.crm.google_sheets")

_SHEETS_SCOPE = "https://www.googleapis.com/auth/spreadsheets"
_SHEETS_API_BASE = "https://sheets.googleapis.com/v4/spreadsheets"


class GoogleSheetsError(RuntimeError):
    """Raised when Google Sheets API returns an error after retries."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class GoogleSheetsLeadStore(LeadStore):
    """Persists one row per call to Google Sheets with exponential backoff and JSONL backup."""

    provider_name = "google_sheets"

    def __init__(
        self,
        *,
        spreadsheet_id: str,
        service_account_json_path: str | Path,
        worksheet_name: str = "Leads",
        backup_path: Path | str = DEFAULT_BACKUP_PATH,
        sqlite_store: SQLiteLeadStore | None = None,
        dnc_registry: DNCRegistry | None = None,
        max_retries: int = 3,
        base_backoff_sec: float = 0.5,
        timeout_sec: float = 12.0,
        http_client: httpx.AsyncClient | None = None,
        sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
        token_provider: Callable[[], Awaitable[str]] | None = None,
    ) -> None:
        self.spreadsheet_id = spreadsheet_id.strip()
        self.service_account_json_path = Path(service_account_json_path)
        self.worksheet_name = worksheet_name.strip() or "Leads"
        self.backup_queue = BackupLeadQueue(backup_path)
        self.sqlite_store = sqlite_store
        self.dnc_registry = dnc_registry
        self.max_retries = max(1, max_retries)
        self.base_backoff_sec = max(0.0, base_backoff_sec)
        self.timeout_sec = timeout_sec
        self._external_client = http_client
        self._sleep = sleep_fn
        self._custom_token_provider = token_provider
        self._cached_token: str | None = None
        self._token_expires_at: float = 0.0
        self._headers_verified = False

    async def _get_access_token(self, client: httpx.AsyncClient) -> str:
        if self._custom_token_provider is not None:
            return await self._custom_token_provider()

        now = time.time()
        if self._cached_token and now < (self._token_expires_at - 60):
            return self._cached_token

        if not self.service_account_json_path.is_file():
            raise GoogleSheetsError(
                f"Service account JSON not found at '{self.service_account_json_path}'"
            )

        sa_data = json.loads(self.service_account_json_path.read_text(encoding="utf-8"))
        import google.auth.crypt
        import google.auth.jwt

        iat = int(now)
        token_uri = sa_data.get("token_uri", "https://oauth2.googleapis.com/token")
        signer = google.auth.crypt.RSASigner.from_service_account_info(sa_data)  # type: ignore[no-untyped-call]
        assertion = google.auth.jwt.encode(  # type: ignore[no-untyped-call]
            signer,
            {
                "iss": sa_data["client_email"],
                "scope": _SHEETS_SCOPE,
                "aud": token_uri,
                "iat": iat,
                "exp": iat + 3600,
            },
        )
        assertion_str = assertion.decode("utf-8") if isinstance(assertion, bytes) else str(assertion)
        resp = await client.post(
            token_uri,
            data={
                "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                "assertion": assertion_str,
            },
        )
        if resp.status_code != 200:
            raise GoogleSheetsError(
                f"OAuth token exchange failed ({resp.status_code}): {resp.text[:200]}",
                status_code=resp.status_code,
            )
        token_payload = resp.json()
        self._cached_token = str(token_payload["access_token"])
        self._token_expires_at = now + float(token_payload.get("expires_in", 3600))
        return self._cached_token

    async def _request_with_backoff(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, str] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        last_exc: Exception | None = None

        async def _execute(client: httpx.AsyncClient) -> dict[str, Any]:
            nonlocal last_exc
            for attempt in range(self.max_retries):
                try:
                    token = await self._get_access_token(client)
                    headers = {"Authorization": f"Bearer {token}"}
                    resp = await client.request(
                        method,
                        url,
                        headers=headers,
                        params=params,
                        json=json_body,
                    )
                    if resp.status_code in {200, 201}:
                        return dict(resp.json()) if resp.text else {}

                    is_retryable = resp.status_code == 429 or resp.status_code >= 500
                    err = GoogleSheetsError(
                        f"Google Sheets HTTP {resp.status_code}: {resp.text[:250]}",
                        status_code=resp.status_code,
                    )
                    if not is_retryable or attempt == self.max_retries - 1:
                        raise err
                    last_exc = err
                except (httpx.HTTPError, OSError) as exc:
                    last_exc = exc
                    if attempt == self.max_retries - 1:
                        raise GoogleSheetsError(f"Google Sheets network failure: {exc}") from exc

                delay = self.base_backoff_sec * (2**attempt)
                if delay > 0:
                    await self._sleep(delay)

            raise GoogleSheetsError(f"Google Sheets failed after retries: {last_exc}")

        if self._external_client is not None:
            return await _execute(self._external_client)
        async with httpx.AsyncClient(timeout=self.timeout_sec) as client:
            return await _execute(client)

    def _range_a1(self, cell_range: str) -> str:
        safe_sheet = self.worksheet_name.replace("'", "''")
        return quote(f"'{safe_sheet}'!{cell_range}", safe="!':")

    async def ensure_headers(self) -> None:
        """Create the 13-column header row if row 1 is empty."""
        if self._headers_verified:
            return
        url = f"{_SHEETS_API_BASE}/{self.spreadsheet_id}/values/{self._range_a1('A1:M1')}"
        data = await self._request_with_backoff("GET", url)
        values = data.get("values") or []
        if not values or not values[0]:
            await self._request_with_backoff(
                "PUT",
                url,
                params={"valueInputOption": "USER_ENTERED"},
                json_body={"values": [list(SHEET_HEADERS)]},
            )
        self._headers_verified = True

    async def fetch_existing_rows(self) -> list[CallSheetRow]:
        """Read all existing call rows from the worksheet."""
        await self.ensure_headers()
        url = f"{_SHEETS_API_BASE}/{self.spreadsheet_id}/values/{self._range_a1('A2:M')}"
        data = await self._request_with_backoff("GET", url)
        raw_rows = data.get("values") or []
        return [
            CallSheetRow.from_sheet_values([str(cell) for cell in r])
            for r in raw_rows
            if any(str(cell).strip() for cell in r)
        ]

    async def append_call_row(
        self,
        row: CallSheetRow,
        *,
        existing_keys: set[tuple[str, str, str]] | None = None,
        allow_backup: bool = True,
    ) -> bool:
        """Append one row to Google Sheets, deduplicating and falling back to JSONL on failure.

        Returns:
            True if written to Google Sheets (or already present), False if written to backup JSONL.
        """
        try:
            await self.ensure_headers()
            keys = existing_keys
            if keys is None:
                keys = {r.dedup_key() for r in await self.fetch_existing_rows()}
            if row.dedup_key() in keys:
                logger.info("Skipping duplicate Google Sheet row for %s", row.masked_phone)
                return True

            url = (
                f"{_SHEETS_API_BASE}/{self.spreadsheet_id}/values/"
                f"{self._range_a1('A:M')}:append"
            )
            await self._request_with_backoff(
                "POST",
                url,
                params={"valueInputOption": "USER_ENTERED", "insertDataOption": "INSERT_ROWS"},
                json_body={"values": [row.to_sheet_values()]},
            )
            keys.add(row.dedup_key())
            return True
        except Exception as exc:
            if not allow_backup:
                raise
            logger.warning(
                "Google Sheets write failed after retries (%s); writing to backup queue '%s'.",
                exc,
                self.backup_queue.backup_path,
            )
            self.backup_queue.append_row(row)
            return False

    async def record_call_row(self, row: CallSheetRow) -> None:
        """Record a call row to Google Sheets with automatic local backup on outage."""
        await self.append_call_row(row, allow_backup=True)

    async def sync_backup_rows(self) -> tuple[int, int, int]:
        """Push backed-up rows from `leads_backup.jsonl` to Google Sheets without duplicates.

        Returns:
            `(pushed_count, skipped_duplicates, remaining_failed_count)`
        """
        pending = self.backup_queue.load_rows()
        if not pending:
            return 0, 0, 0

        existing_keys = {r.dedup_key() for r in await self.fetch_existing_rows()}
        pushed = 0
        skipped = 0
        remaining: list[CallSheetRow] = []

        for idx, row in enumerate(pending):
            if row.dedup_key() in existing_keys:
                skipped += 1
                continue
            try:
                await self.append_call_row(
                    row,
                    existing_keys=existing_keys,
                    allow_backup=False,
                )
                pushed += 1
            except Exception as exc:  # noqa: BLE001
                logger.warning("Backup sync halted at row %d: %s", idx + 1, exc)
                remaining.extend(pending[idx:])
                break

        self.backup_queue.rewrite_rows(remaining)
        return pushed, skipped, len(remaining)

    async def get_lead(self, lead_id: str) -> Lead | None:
        if self.sqlite_store is None:
            return None
        row = self.sqlite_store.get_by_lead_id(lead_id)
        return self.sqlite_store._row_to_lead(row) if row else None

    async def list_pending_outbound_leads(self, limit: int = 20) -> list[Lead]:
        if self.sqlite_store is None:
            return []
        leads = self.sqlite_store.list_pending_leads(limit=limit)
        if self.dnc_registry is not None:
            leads = [lead for lead in leads if not self.dnc_registry.is_dnc(lead.contact.phone_e164)]
        return leads

    async def update_lead(self, lead: Lead) -> None:
        if self.sqlite_store is not None:
            status = "done" if lead.site_visit.booked else "answered"
            if lead.compliance.dnd:
                status = "not_interested"
            elif lead.qualification.status == "callback":
                status = "callback_requested"
            self.sqlite_store.update_status(
                lead.contact.phone_e164,
                status,  # type: ignore[arg-type]
                dnd=lead.compliance.dnd,
                dnd_reason=lead.compliance.dnd_reason,
            )

    async def mark_dnd(self, lead_id: str, reason: str) -> None:
        if self.sqlite_store is not None:
            row = self.sqlite_store.get_by_lead_id(lead_id)
            self.sqlite_store.update_status(
                lead_id,
                "not_interested",
                dnd=True,
                dnd_reason=reason,
            )
            if row and self.dnc_registry is not None:
                self.dnc_registry.add(str(row["phone_e164"]), reason=reason)

    async def record_site_visit(self, lead_id: str, booking: SiteVisitBooking) -> None:
        if self.sqlite_store is not None:
            self.sqlite_store.update_status(lead_id, "done")

    async def health_check(self) -> tuple[bool, str]:
        if not self.spreadsheet_id:
            return False, "GOOGLE_SHEETS_ID is not set"
        try:
            url = f"{_SHEETS_API_BASE}/{self.spreadsheet_id}?fields=properties.title"
            data = await self._request_with_backoff("GET", url)
            title = data.get("properties", {}).get("title", "unknown")
            return True, f"Connected to sheet '{title}' ({self.worksheet_name})"
        except Exception as exc:  # noqa: BLE001
            return False, str(exc)
