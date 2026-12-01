"""Unit tests verifying abstract provider contracts and domain models."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from dani_voice.models.lead import Lead  # noqa: E402
from dani_voice.models.property import PropertyProject  # noqa: E402
from dani_voice.providers.base import (  # noqa: E402
    LeadStore,
    LLMProvider,
    Notifier,
    STTProvider,
    TelephonyProvider,
    TTSProvider,
)


class ProviderInterfaceTests(unittest.TestCase):
    """Verify all provider interfaces enforce abstract contracts."""

    def test_abstract_providers_cannot_be_instantiated_directly(self) -> None:
        for cls in (LLMProvider, STTProvider, TTSProvider, LeadStore, Notifier, TelephonyProvider):
            with self.assertRaises(TypeError):
                cls()  # type: ignore[abstract]

    def test_properties_json_matches_schema(self) -> None:
        props_path = Path(__file__).resolve().parents[1] / "knowledge" / "properties.json"
        import json

        raw = json.loads(props_path.read_text(encoding="utf-8"))
        self.assertIsInstance(raw, list)
        self.assertGreaterEqual(len(raw), 1)
        projects = [PropertyProject.model_validate(item) for item in raw]
        self.assertEqual(projects[0].project_id, "dani_gn_west_sector1")

    def test_sample_leads_json_matches_schema(self) -> None:
        leads_path = Path(__file__).resolve().parents[1] / "data" / "leads.sample.json"
        import json

        raw = json.loads(leads_path.read_text(encoding="utf-8"))
        self.assertIsInstance(raw, list)
        self.assertGreaterEqual(len(raw), 1)
        leads = [Lead.model_validate(item) for item in raw]
        self.assertEqual(leads[0].contact.phone_masked, "+91-98XXXXXX10")


if __name__ == "__main__":
    unittest.main()
