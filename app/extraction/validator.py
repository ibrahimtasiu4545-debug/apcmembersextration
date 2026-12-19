"""Data validation, Member ID verification, and record sanitization."""

from __future__ import annotations

from typing import Optional

from app.config.constants import SENSITIVE_DETAIL_FIELDS
from app.models.member import MemberRecord


class RecordValidator:
    """Validates extracted member records and enforces field authorization rules."""

    @staticmethod
    def clean_value(value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        cleaned = " ".join(str(value).strip().split())
        if cleaned in ("", "-", "N/A", "null", "None"):
            return None
        return cleaned

    def validate_and_normalize(
        self,
        record: MemberRecord,
        selected_fields: list[str],
    ) -> tuple[bool, Optional[str]]:
        """Validate Member ID, required associations, and strip unauthorized fields.

        Returns (is_valid, error_message).
        """
        record.member_id = (self.clean_value(record.member_id) or "").strip()
        if not record.member_id:
            return False, "Missing required Member ID."

        # Normalize all string attributes
        for attr in (
            "first_name",
            "middle_name",
            "last_name",
            "full_name",
            "title",
            "gender",
            "date_of_birth",
            "marital_status",
            "phone",
            "alternate_phone",
            "email",
            "address",
            "occupation",
            "religion",
            "tribe",
            "state",
            "lga",
            "ward",
            "polling_unit",
            "inec_id",
            "registration_date",
            "payment_status",
            "bank",
            "account_name",
            "account_number",
        ):
            setattr(record, attr, self.clean_value(getattr(record, attr)))

        # Construct full_name if missing from detail page
        if not record.full_name:
            parts = [p for p in (record.first_name, record.middle_name, record.last_name) if p]
            if parts:
                record.full_name = " ".join(parts)

        # Strip sensitive financial fields unless explicitly selected
        for sensitive_field in SENSITIVE_DETAIL_FIELDS:
            if sensitive_field not in selected_fields:
                setattr(record, sensitive_field, None)

        return True, None
