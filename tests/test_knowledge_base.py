"""Unit tests for grounded KnowledgeBase lookups over knowledge/properties.json."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from dani_voice.core.knowledge_base import KnowledgeBase


class KnowledgeBaseTests(unittest.TestCase):
    """Verify read-only grounded lookups from knowledge/properties.json."""

    def test_loads_default_properties_and_preserves_nulls(self) -> None:
        kb = KnowledgeBase.load()
        projects = kb.list_all()
        self.assertGreaterEqual(len(projects), 1)
        proj = kb.get_by_id("dani_gn_west_sector1")
        self.assertIsNotNone(proj)
        assert proj is not None
        self.assertIsNone(proj.starting_price_display)
        self.assertIsNone(proj.rera_number)

    def test_search_matches_micro_market_and_configuration(self) -> None:
        kb = KnowledgeBase.load()
        results = kb.search("3BHK flat in Greater Noida West")
        self.assertGreaterEqual(len(results), 1)
        self.assertEqual(results[0]["project_id"], "dani_gn_west_sector1")


if __name__ == "__main__":
    unittest.main()
