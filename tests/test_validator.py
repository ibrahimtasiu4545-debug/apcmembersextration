"""Tests for RecordValidator."""

from app.config.constants import DEFAULT_SELECTED_FIELDS
from app.extraction.validator import RecordValidator
from app.models.member import MemberRecord


def test_validator_strips_unauthorized_sensitive_fields() -> None:
    validator = RecordValidator()
    rec = MemberRecord(
        member_id="  APC-100  ",
        first_name="Musa",
        last_name="Sani",
        bank="First Bank",
        account_name="Musa Sani",
        account_number="0123456789",
    )
    ok, err = validator.validate_and_normalize(rec, DEFAULT_SELECTED_FIELDS)
    assert ok is True
    assert err is None
    assert rec.member_id == "APC-100"
    assert rec.full_name == "Musa Sani"
    assert rec.bank is None
    assert rec.account_name is None
    assert rec.account_number is None


def test_validator_rejects_missing_member_id() -> None:
    validator = RecordValidator()
    rec = MemberRecord(member_id="   ")
    ok, err = validator.validate_and_normalize(rec, DEFAULT_SELECTED_FIELDS)
    assert ok is False
    assert err is not None
