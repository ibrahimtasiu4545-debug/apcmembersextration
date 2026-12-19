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
