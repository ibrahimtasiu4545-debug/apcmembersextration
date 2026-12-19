"""Member record and metadata models."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class MemberRecord:
    """Normalized member record extracted from listing and/or detail pages."""

    member_id: str
    first_name: Optional[str] = None
    middle_name: Optional[str] = None
    last_name: Optional[str] = None
    full_name: Optional[str] = None
    title: Optional[str] = None
    gender: Optional[str] = None
    date_of_birth: Optional[str] = None
    marital_status: Optional[str] = None
    phone: Optional[str] = None
    alternate_phone: Optional[str] = None
    email: Optional[str] = None
    address: Optional[str] = None
    occupation: Optional[str] = None
    religion: Optional[str] = None
    tribe: Optional[str] = None
    state: Optional[str] = None
    lga: Optional[str] = None
    ward: Optional[str] = None
    polling_unit: Optional[str] = None
    inec_id: Optional[str] = None
    registration_date: Optional[str] = None
    payment_status: Optional[str] = None
    # Sensitive financial fields (only populated when explicitly authorized)
    bank: Optional[str] = None
    account_name: Optional[str] = None
    account_number: Optional[str] = None
    # Photo & extraction metadata
    photo_filename: Optional[str] = None
    photo_relative_path: Optional[str] = None
    extraction_job_id: Optional[str] = None
    extracted_at: str = field(default_factory=utc_now_iso)
    source_portal: Optional[str] = None
    detail_extracted: bool = False

    def to_export_dict(self, selected_fields: list[str]) -> dict[str, Any]:
        """Return a dictionary containing only authorized selected fields plus metadata."""
        data: dict[str, Any] = {"member_id": self.member_id}
        for key in selected_fields:
            if hasattr(self, key):
                data[key] = getattr(self, key)
        data["_metadata"] = {
            "extraction_job_id": self.extraction_job_id,
            "extracted_at": self.extracted_at,
            "source_portal": self.source_portal,
            "photo_filename": self.photo_filename,
            "photo_relative_path": self.photo_relative_path,
            "detail_extracted": self.detail_extracted,
        }
        return data

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
