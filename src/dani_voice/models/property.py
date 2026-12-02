"""Pydantic schema for verified Dani Enterprises properties in knowledge/properties.json."""

from __future__ import annotations

from pydantic import BaseModel, Field


class PropertyProject(BaseModel):
    """Verified property record; unknown commercial/legal facts must remain None."""

    project_id: str
    name: str
    micro_market: str
    property_types: list[str] = Field(default_factory=list)
    configurations: list[str] = Field(default_factory=list)
    starting_price_display: str | None = None
    rera_number: str | None = None
    possession_status: str | None = None
    highlights: list[str] = Field(default_factory=list)
    site_visit_address: str | None = None
    size_sqft: str | None = None
    price_min: float | None = None
    price_max: float | None = None
    amenities: list[str] = Field(default_factory=list)
    status: str | None = None
