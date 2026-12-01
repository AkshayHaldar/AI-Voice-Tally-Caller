"""Grounded read-only property knowledge base backed by `knowledge/properties.json`."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from dani_voice.config import PROJECT_ROOT
from dani_voice.models.property import PropertyProject

DEFAULT_PROPERTIES_PATH = PROJECT_ROOT / "knowledge" / "properties.json"


class KnowledgeBase:
    """Provides verified Dani Enterprises property facts; never invents missing fields."""

    def __init__(self, projects: list[PropertyProject]) -> None:
        self._projects = projects

    @classmethod
    def load(cls, path: Path | str = DEFAULT_PROPERTIES_PATH) -> KnowledgeBase:
        """Load and validate property records from JSON."""
        target = Path(path)
        if not target.is_file():
            return cls([])
        raw = json.loads(target.read_text(encoding="utf-8"))
        projects = [PropertyProject.model_validate(item) for item in raw]
        return cls(projects)

    def list_all(self) -> list[PropertyProject]:
        """Return all verified property records."""
        return list(self._projects)

    def get_by_id(self, project_id: str) -> PropertyProject | None:
        """Look up a project by exact `project_id`."""
        for project in self._projects:
            if project.project_id == project_id:
                return project
        return None

    def search(self, query: str, *, limit: int = 3) -> list[dict[str, Any]]:
        """Return verified property dicts matching keywords in `query` (or top entries)."""
        if not self._projects:
            return []
        tokens = [tok for tok in query.lower().replace(",", " ").split() if len(tok) >= 2]
        if not tokens:
            return [p.model_dump(mode="json") for p in self._projects[:limit]]

        scored: list[tuple[int, PropertyProject]] = []
        for project in self._projects:
            haystack = " ".join(
                [
                    project.project_id,
                    project.name,
                    project.micro_market,
                    " ".join(project.property_types),
                    " ".join(project.configurations),
                    " ".join(project.highlights),
                    project.site_visit_address or "",
                ]
            ).lower()
            hits = sum(1 for tok in tokens if tok in haystack)
            if hits > 0:
                scored.append((hits, project))

        if not scored:
            return [p.model_dump(mode="json") for p in self._projects[:limit]]

        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [proj.model_dump(mode="json") for _, proj in scored[:limit]]
