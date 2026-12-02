"""End-to-end tests for `scripts/simulate_call.py` (online, offline backup, and opt-out)."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
for p in (SRC_DIR, SCRIPTS_DIR):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import simulate_call  # type: ignore[import-not-found]


class SimulateCallE2ETests(unittest.IsolatedAsyncioTestCase):
    """Verify full CSV -> call -> Sheet/backup -> transcript -> alert pipeline."""

    async def test_online_hot_lead_writes_sheet_transcript_and_alert(self) -> None:
        sample_csv = PROJECT_ROOT / "data" / "leads.sample.csv"
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            result = await simulate_call.run_simulation(
                csv_path=sample_csv,
                offline=False,
                scenario="hot",
                work_dir=work,
            )
            self.assertEqual(len(result["sheet_rows"]), 2)  # header + 1 call row
            self.assertEqual(len(result["sheet_rows"][1]), 13)
            self.assertTrue(result["artifacts"].transcript_path.is_file())
            self.assertTrue(result["artifacts"].alert_sent)
            self.assertEqual(len(result["notifier_sent"]), 1)
            self.assertFalse(result["backup_jsonl"].exists())

    async def test_offline_case_lands_in_backup_jsonl(self) -> None:
        sample_csv = PROJECT_ROOT / "data" / "leads.sample.csv"
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            result = await simulate_call.run_simulation(
                csv_path=sample_csv,
                offline=True,
                scenario="hot",
                work_dir=work,
            )
            self.assertEqual(len(result["sheet_rows"]), 0)
            self.assertTrue(result["backup_jsonl"].is_file())
            backup_text = result["backup_jsonl"].read_text(encoding="utf-8")
            self.assertIn("+91-98XXXXXX10", backup_text)
            self.assertNotIn("9876543210", backup_text)
            self.assertTrue(result["artifacts"].transcript_path.is_file())

    async def test_opt_out_scenario_records_dnc(self) -> None:
        sample_csv = PROJECT_ROOT / "data" / "leads.sample.csv"
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            result = await simulate_call.run_simulation(
                csv_path=sample_csv,
                offline=False,
                scenario="opt_out",
                work_dir=work,
            )
            self.assertTrue(result["artifacts"].dnc_added)
            self.assertEqual(result["artifacts"].local_status, "not_interested")
            self.assertTrue(result["dnc_csv"].is_file())


if __name__ == "__main__":
    unittest.main()
