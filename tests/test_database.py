"""Tests for SQLite DatabaseManager."""

from pathlib import Path

from app.config.constants import JobStatus
from app.models.job import ExtractionConfig, ExtractionJob, FailedRecord, PageCheckpoint
from app.models.member import MemberRecord
from app.storage.database import DatabaseManager


def test_database_job_member_checkpoint_and_stats(tmp_path: Path) -> None:
    db = DatabaseManager(tmp_path / "test.db")
    cfg = ExtractionConfig(
        job_name="Test Katsina Sample",
        portal_url="https://apcregistration.com",
        login_url="https://apcregistration.com/admin/login",
        lgas=["Katsina"],
    )
    job = ExtractionJob(job_id="JOB-001", config=cfg, status=JobStatus.RUNNING)
    db.create_job(job)

    m1 = MemberRecord(
        member_id="APC-KT-001",
        first_name="Amina",
        last_name="Bello",
        state="Katsina",
        lga="Katsina",
        ward="Wakilin Kudu I",
        extraction_job_id="JOB-001",
    )
    assert db.upsert_member("JOB-001", m1) is True
    # Duplicate insert returns False and does not duplicate row
    assert db.upsert_member("JOB-001", m1) is False

    db.save_page_checkpoint(
        PageCheckpoint(
            job_id="JOB-001",
            lga="Katsina",
            ward="Wakilin Kudu I",
            page_number=1,
            records_found=1,
            records_saved=1,
            duplicates_detected=0,
            errors_count=0,
        )
    )
    assert db.get_completed_pages("JOB-001", "Katsina", "Wakilin Kudu I") == {1}

    db.record_failure(
        FailedRecord(
            job_id="JOB-001",
            member_id="APC-KT-002",
            lga="Katsina",
            ward="Wakilin Kudu I",
            page_number=1,
            stage="DETAIL",
            error_message="Timeout",
        )
    )

    job.status = JobStatus.COMPLETED
    job.records_discovered = 2
    job.records_saved = 1
    job.failed_records_count = 1
    db.update_job(job)

    stats = db.get_dashboard_stats()
    assert stats["records_extracted"] == 1
    assert stats["lgas_covered"] == 1
    assert stats["wards_processed"] == 1
    assert stats["completed_jobs"] == 1
    assert stats["failed_records"] == 1


def test_next_job_sequence_number_after_deletion(tmp_path: Path) -> None:
    db = DatabaseManager(tmp_path / "seq.db")
    cfg = ExtractionConfig(
        job_name="Seq Test",
        portal_url="https://apcregistration.com",
        login_url="https://apcregistration.com/admin/login",
    )
    db.create_job(ExtractionJob(job_id="Extraction_Job_001", config=cfg))
    db.create_job(ExtractionJob(job_id="Extraction_Job_002", config=cfg))
    db.delete_job("Extraction_Job_001")
    assert db.next_job_sequence_number() == 3


def test_upsert_members_batch_preserves_existing_fields(tmp_path: Path) -> None:
    db = DatabaseManager(tmp_path / "batch.db")
    cfg = ExtractionConfig(
        job_name="Batch Test",
        portal_url="https://apcregistration.com",
        login_url="https://apcregistration.com/admin/login",
    )
    db.create_job(ExtractionJob(job_id="JOB-B1", config=cfg))

    batch1 = [
        MemberRecord(
            member_id=f"APC-{i:04d}",
            full_name=f"Member {i}",
            phone="08030000000",
            lga="CHARANCHI",
            ward="KODA",
            polling_unit="PU1",
            extraction_job_id="JOB-B1",
            detail_extracted=True,
        )
        for i in range(100)
    ]
    ins1, dup1 = db.upsert_members_batch("JOB-B1", batch1)
    assert ins1 == 100
    assert dup1 == 0

    # Re-insert with empty phone/polling_unit: existing valid fields must NOT be overwritten
    batch2 = [
        MemberRecord(
            member_id="APC-0000",
            full_name="",
            phone=None,
            lga="CHARANCHI",
            ward="KODA",
            polling_unit="",
            extraction_job_id="JOB-B1",
        ),
        MemberRecord(
            member_id="APC-0100",
            full_name="Member 100",
            phone="08039999999",
            lga="CHARANCHI",
            ward="KODA",
            polling_unit="PU2",
            extraction_job_id="JOB-B1",
        ),
    ]
    ins2, dup2 = db.upsert_members_batch("JOB-B1", batch2)
    assert ins2 == 1
    assert dup2 == 1

    m0 = db.get_members(job_id="JOB-B1", search="APC-0000")[0]
    assert m0.full_name == "Member 0"
    assert m0.phone == "08030000000"
    assert m0.polling_unit == "PU1"

    ok, msg = db.verify_integrity()
    assert ok is True and msg == "ok"


def test_lga_coverage_summary_34_lgas(tmp_path: Path) -> None:
    db = DatabaseManager(tmp_path / "cov.db")
    cfg = ExtractionConfig(
        job_name="Cov Test",
        portal_url="https://apcregistration.com",
        login_url="https://apcregistration.com/admin/login",
        lgas=["BAKORI"],
    )
    db.create_job(ExtractionJob(job_id="JOB-C1", config=cfg, status=JobStatus.COMPLETED))
    db.upsert_members_batch(
        "JOB-C1",
        [
            MemberRecord(member_id="M1", lga="BAKORI", ward="BAKORI A", polling_unit="PU1"),
            MemberRecord(member_id="M2", lga="CHARANCHI", ward="KODA", polling_unit="PU2"),
        ],
    )
    summary = db.get_lga_coverage_summary()
    assert len(summary) == 34
    by_lga = {x["lga"]: x for x in summary}
    assert by_lga["BAKORI"]["status"] == "COMPLETED"
    assert by_lga["BAKORI"]["unique_members"] == 1
    assert by_lga["CHARANCHI"]["status"] == "PARTIAL / IN_PROGRESS"
    assert by_lga["ZANGO"]["status"] == "PENDING"


def test_get_latest_unfinished_job_prioritizes_running(tmp_path: Path) -> None:
    db = DatabaseManager(tmp_path / "resume.db")
    cfg = ExtractionConfig(
        job_name="Resume Test",
        portal_url="https://apcregistration.com",
        login_url="https://apcregistration.com/admin/login",
    )
    assert db.get_latest_unfinished_job() is None

    db.create_job(
        ExtractionJob(
            job_id="Extraction_Job_001",
            config=cfg,
            status=JobStatus.COMPLETED,
            created_at="2026-12-20T01:00:00+00:00",
        )
    )
    db.create_job(
        ExtractionJob(
            job_id="Extraction_Job_002",
            config=cfg,
            status=JobStatus.CANCELLED,
            created_at="2026-12-20T02:00:00+00:00",
        )
    )
    db.create_job(
        ExtractionJob(
            job_id="Extraction_Job_003",
            config=cfg,
            status=JobStatus.FAILED,
            created_at="2026-12-20T03:00:00+00:00",
        )
    )
    # Completed/cancelled/failed are not auto-resumed
    assert db.get_latest_unfinished_job() is None

    db.create_job(
        ExtractionJob(
            job_id="Extraction_Job_004",
            config=cfg,
            status=JobStatus.PAUSED,
            created_at="2026-12-20T04:00:00+00:00",
        )
    )
    unfinished = db.get_latest_unfinished_job()
    assert unfinished is not None and unfinished.job_id == "Extraction_Job_004"

    db.create_job(
        ExtractionJob(
            job_id="Extraction_Job_005",
            config=cfg,
            status=JobStatus.RUNNING,
            created_at="2026-12-20T03:30:00+00:00",
        )
    )
    # Interrupted RUNNING job takes priority over PAUSED
    unfinished = db.get_latest_unfinished_job()
    assert unfinished is not None and unfinished.job_id == "Extraction_Job_005"


def test_ward_catalog_duplicates_reconciliation_and_resolve(tmp_path: Path) -> None:
    from app.models.job import DuplicateRecord

    db = DatabaseManager(tmp_path / "rec.db")
    cfg = ExtractionConfig(
        job_name="Katsina Reconcile Test",
        portal_url="https://apcregistration.com",
        login_url="https://apcregistration.com/admin/login",
        lgas=["KATSINA"],
    )
    db.create_job(ExtractionJob(job_id="JOB-R1", config=cfg, status=JobStatus.COMPLETED_WITH_ERRORS))

    # Ward catalog merges saved catalog + members table
    db.save_ward_catalog("KATSINA", ["WAKILIN GABAS I", "WAKILIN KUDU I"])
    db.upsert_members_batch(
        "JOB-R1",
        [
            MemberRecord(member_id="KT-001", lga="KATSINA", ward="WAKILIN GABAS I"),
            MemberRecord(member_id="KT-002", lga="KATSINA", ward="WAKILIN YAMMA I"),
        ],
    )
    wards = db.get_wards_for_lga("KATSINA")
    assert wards == ["WAKILIN GABAS I", "WAKILIN KUDU I", "WAKILIN YAMMA I"]

    # Duplicates tracking via batch + duplicate_records
    ins, dup_cnt, dup_recs = db.upsert_members_batch_with_dups(
        "JOB-R1",
        [
            MemberRecord(member_id="KT-001", lga="KATSINA", ward="WAKILIN GABAS I"),
            MemberRecord(member_id="KT-003", lga="KATSINA", ward="WAKILIN GABAS I"),
        ],
    )
    assert ins == 1
    assert dup_cnt == 1
    assert len(dup_recs) == 1 and dup_recs[0].member_id == "KT-001"

    db.record_duplicates(
        "JOB-R1",
        [DuplicateRecord(job_id="JOB-R1", member_id="KT-001", lga="KATSINA", ward="WAKILIN GABAS I", page_number=2)],
    )
    stored_dups = db.get_duplicate_records(job_id="JOB-R1")
    assert len(stored_dups) == 1
    assert stored_dups[0].member_id == "KT-001"
    assert db.get_duplicate_counts_by_lga_ward("JOB-R1")[("KATSINA", "WAKILIN GABAS I")] == 1

    # Reconciliation & error resolution
    db.save_lga_reconciliation("KATSINA", site_total=4, ward_totals={"WAKILIN GABAS I": 3, "WAKILIN YAMMA I": 1})
    db.record_failure(
        FailedRecord(
            job_id="JOB-R1",
            member_id="KT-004",
            lga="KATSINA",
            ward="WAKILIN GABAS I",
            page_number=1,
            stage="NETWORK",
            error_message="ERR_INTERNET_DISCONNECTED",
            detail_url="https://apcregistration.com/admin/members/4",
        )
    )
    cov = {x["lga"]: x for x in db.get_lga_coverage_summary()}
    assert cov["KATSINA"]["site_total"] == 4
    assert cov["KATSINA"]["unique_members"] == 3
    assert cov["KATSINA"]["missing_count"] == 1
    assert cov["KATSINA"]["duplicates"] == 1
    assert cov["KATSINA"]["unresolved_errors"] == 1
    assert cov["KATSINA"]["status"] == "HAS ERRORS"

    # Now recover KT-004 and mark resolved -> EXACT MATCH
    db.upsert_members_batch(
        "JOB-R1",
        [MemberRecord(member_id="KT-004", lga="KATSINA", ward="WAKILIN GABAS I")],
    )
    resolved_cnt = db.mark_failed_records_resolved(member_ids=["KT-004"], lga="KATSINA")
    assert resolved_cnt == 1

    cov_after = {x["lga"]: x for x in db.get_lga_coverage_summary()}
    assert cov_after["KATSINA"]["unique_members"] == 4
    assert cov_after["KATSINA"]["missing_count"] == 0
    assert cov_after["KATSINA"]["unresolved_errors"] == 0
    assert cov_after["KATSINA"]["status"] == "EXACT MATCH"
