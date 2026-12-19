"""Tests for offline demographic and per-polling-unit quota filtering."""

from app.extraction.quota_filter import apply_offline_quotas, compute_age, matches_age_group
from app.models.job import ExtractionConfig
from app.models.member import MemberRecord


def test_age_computation_and_buckets() -> None:
    age = compute_age("2000-01-01")
    assert age is not None and age >= 25
    assert matches_age_group("2000-01-01", "18-35") is True
    assert matches_age_group("1985-05-10", "36-49") is True
    assert matches_age_group("1960-01-01", "50+") is True


def test_apply_offline_quotas_per_pu() -> None:
    members = [
        MemberRecord(member_id="M1", lga="BAURE", ward="BAURE A", polling_unit="PU1", gender="Male", date_of_birth="2000-01-01"),
        MemberRecord(member_id="M2", lga="BAURE", ward="BAURE A", polling_unit="PU1", gender="Male", date_of_birth="2001-01-01"),
        MemberRecord(member_id="M3", lga="BAURE", ward="BAURE A", polling_unit="PU1", gender="Male", date_of_birth="2002-01-01"),
        MemberRecord(member_id="F1", lga="BAURE", ward="BAURE A", polling_unit="PU1", gender="Female", date_of_birth="1999-01-01"),
        MemberRecord(member_id="M4", lga="BAURE", ward="BAURE A", polling_unit="PU1", gender="Male", date_of_birth="1985-01-01"),
        MemberRecord(member_id="F2", lga="BAURE", ward="BAURE A", polling_unit="PU1", gender="Female", date_of_birth="1986-01-01"),
        MemberRecord(member_id="F3", lga="BAURE", ward="BAURE A", polling_unit="PU1", gender="Female", date_of_birth="1987-01-01"),
    ]
    cfg = ExtractionConfig(
        job_name="Baure Offline Quota",
        portal_url="https://apcregistration.com",
        login_url="https://apcregistration.com/admin/login",
        demographic_quotas=[
            {"age_group": "18-35", "males": 2, "females": 1},
            {"age_group": "36-49", "males": 1, "females": 1},
        ],
    )
    selected = apply_offline_quotas(members, cfg)
    ids = [m.member_id for m in selected]
    assert ids == ["M1", "M2", "F1", "M4", "F2"]


def test_apply_offline_any_age_random_selection() -> None:
    members = [
        MemberRecord(member_id="M1", lga="BAURE", ward="W1", polling_unit="PU1", gender="Male", date_of_birth=None),
        MemberRecord(member_id="M2", lga="BAURE", ward="W1", polling_unit="PU1", gender="Male", date_of_birth="1970-01-01"),
        MemberRecord(member_id="M3", lga="BAURE", ward="W1", polling_unit="PU1", gender="Male", date_of_birth="2003-01-01"),
        MemberRecord(member_id="F1", lga="BAURE", ward="W1", polling_unit="PU1", gender="Female", date_of_birth=None),
        MemberRecord(member_id="F2", lga="BAURE", ward="W1", polling_unit="PU1", gender="Female", date_of_birth="1995-01-01"),
    ]
    cfg = ExtractionConfig(
        job_name="Any Age Random",
        portal_url="https://apcregistration.com",
        login_url="https://apcregistration.com/admin/login",
        demographic_quotas=[{"age_group": "ANY", "males": 2, "females": 1}],
    )
    selected = apply_offline_quotas(members, cfg)
    assert len(selected) == 3
    assert sum(1 for m in selected if m.gender == "Male") == 2
    assert sum(1 for m in selected if m.gender == "Female") == 1


def test_apply_offline_top_up_when_no_females() -> None:
    members = [
        MemberRecord(member_id=f"M{i}", lga="BAURE", ward="W1", polling_unit="PU1", gender="Male", date_of_birth="1998-01-01")
        for i in range(1, 13)
    ]
    cfg = ExtractionConfig(
        job_name="Top Up Test",
        portal_url="https://apcregistration.com",
        login_url="https://apcregistration.com/admin/login",
        demographic_quotas=[{"age_group": "ANY", "males": 5, "females": 5}],
    )
    selected = apply_offline_quotas(members, cfg)
    assert len(selected) == 10
