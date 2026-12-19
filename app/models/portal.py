"""Portal connection, authentication, and filter inspection models."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


@dataclass
class PortalStatus:
    """Result of connection, login, or navigation verification."""

    reachable: bool = False
    authenticated: bool = False
    verification_required: bool = False
    message: str = ""
    current_url: str = ""
    account_display: str = ""


@dataclass
class FilterOptions:
    """Dynamic filter options discovered from the live All Members page."""

    states: list[str] = field(default_factory=list)
    lgas: list[str] = field(default_factory=list)
    wards: list[str] = field(default_factory=list)
    page_sizes: list[int] = field(default_factory=lambda: [25])
    total_records_text: Optional[str] = None
