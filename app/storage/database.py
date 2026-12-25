"""SQLite database repository for extraction jobs, members, checkpoints, failures, reports, and audit logs."""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Optional

from app.config.constants import JobStatus
from app.models.job import (
    DuplicateRecord,
    ExtractionConfig,
    ExtractionJob,
    FailedRecord,
    LgaReconciliation,
    PageCheckpoint,
)
from app.models.member import MemberRecord, utc_now_iso


class DatabaseManager:
    """Thread-safe SQLite manager for application state and extraction data."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._initialize_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            conn = sqlite3.connect(str(self.db_path), timeout=30.0)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.execute("PRAGMA busy_timeout=30000;")
            conn.execute("PRAGMA foreign_keys=ON;")
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def _initialize_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS extraction_jobs (
                    job_id TEXT PRIMARY KEY,
                    job_name TEXT NOT NULL,
                    config_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    started_at TEXT,
                    completed_at TEXT,
                    current_lga TEXT,
                    current_ward TEXT,
                    current_polling_unit TEXT,
                    current_ward_index INTEGER DEFAULT 0,
                    total_wards_in_lga INTEGER DEFAULT 0,
                    wards_covered_total INTEGER DEFAULT 0,
                    current_page INTEGER DEFAULT 0,
                    total_pages_estimated INTEGER DEFAULT 0,
                    pages_completed INTEGER DEFAULT 0,
                    polling_units_completed INTEGER DEFAULT 0,
                    total_polling_units_estimated INTEGER DEFAULT 0,
                    records_discovered INTEGER DEFAULT 0,
                    records_saved INTEGER DEFAULT 0,
                    duplicates_detected INTEGER DEFAULT 0,
                    failed_records_count INTEGER DEFAULT 0,
                    job_output_dir TEXT DEFAULT '',
                    error_message TEXT
                );

                CREATE TABLE IF NOT EXISTS members (
                    job_id TEXT NOT NULL,
                    member_id TEXT NOT NULL,
                    first_name TEXT,
                    middle_name TEXT,
                    last_name TEXT,
                    full_name TEXT,
                    title TEXT,
                    gender TEXT,
                    date_of_birth TEXT,
                    marital_status TEXT,
                    phone TEXT,
                    alternate_phone TEXT,
                    email TEXT,
                    address TEXT,
                    occupation TEXT,
                    religion TEXT,
                    tribe TEXT,
                    state TEXT,
                    lga TEXT,
                    ward TEXT,
                    polling_unit TEXT,
                    inec_id TEXT,
                    registration_date TEXT,
                    payment_status TEXT,
                    bank TEXT,
                    account_name TEXT,
                    account_number TEXT,
                    photo_filename TEXT,
                    photo_relative_path TEXT,
                    extracted_at TEXT NOT NULL,
                    source_portal TEXT,
                    detail_extracted INTEGER DEFAULT 0,
                    PRIMARY KEY (job_id, member_id),
                    FOREIGN KEY (job_id) REFERENCES extraction_jobs(job_id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_members_lga_ward ON members(job_id, lga, ward);
                CREATE INDEX IF NOT EXISTS idx_members_member_id ON members(member_id);

                CREATE TABLE IF NOT EXISTS page_checkpoints (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_id TEXT NOT NULL,
                    lga TEXT NOT NULL,
                    ward TEXT NOT NULL,
                    page_number INTEGER NOT NULL,
                    records_found INTEGER DEFAULT 0,
                    records_saved INTEGER DEFAULT 0,
                    duplicates_detected INTEGER DEFAULT 0,
                    errors_count INTEGER DEFAULT 0,
                    processed_at TEXT NOT NULL,
                    UNIQUE (job_id, lga, ward, page_number),
                    FOREIGN KEY (job_id) REFERENCES extraction_jobs(job_id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS failed_records (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_id TEXT NOT NULL,
                    member_id TEXT,
                    lga TEXT,
                    ward TEXT,
                    page_number INTEGER DEFAULT 0,
                    stage TEXT NOT NULL,
                    error_message TEXT NOT NULL,
                    retry_count INTEGER DEFAULT 0,
                    resolved INTEGER DEFAULT 0,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (job_id) REFERENCES extraction_jobs(job_id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS generated_reports (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_id TEXT NOT NULL,
                    report_type TEXT NOT NULL,
                    file_path TEXT NOT NULL,
                    coverage TEXT DEFAULT '',
                    record_count INTEGER DEFAULT 0,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (job_id) REFERENCES extraction_jobs(job_id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS audit_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_id TEXT,
                    actor TEXT NOT NULL,
                    action TEXT NOT NULL,
                    scope_summary TEXT,
                    fields_summary TEXT,
                    status TEXT,
                    report_locations TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS ward_catalog (
                    lga TEXT NOT NULL,
                    ward TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (lga, ward)
                );

                CREATE TABLE IF NOT EXISTS duplicate_records (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_id TEXT NOT NULL,
                    member_id TEXT NOT NULL,
                    lga TEXT DEFAULT '',
                    ward TEXT DEFAULT '',
                    page_number INTEGER DEFAULT 0,
                    occurrence_count INTEGER DEFAULT 1,
                    detected_at TEXT NOT NULL,
                    UNIQUE (job_id, member_id, lga, ward),
                    FOREIGN KEY (job_id) REFERENCES extraction_jobs(job_id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_duplicates_lga ON duplicate_records(lga, ward);

                CREATE TABLE IF NOT EXISTS lga_reconciliation (
                    lga TEXT PRIMARY KEY,
                    site_total INTEGER,
                    ward_totals_json TEXT DEFAULT '{}',
                    last_checked_at TEXT
                );

                CREATE TABLE IF NOT EXISTS match_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source_files TEXT NOT NULL,
                    file_count INTEGER DEFAULT 1,
                    scope_lga TEXT DEFAULT 'All Extracted LGAs',
                    total_uploaded INTEGER DEFAULT 0,
                    matched_count INTEGER DEFAULT 0,
                    possible_count INTEGER DEFAULT 0,
                    unmatched_count INTEGER DEFAULT 0,
                    match_rate REAL DEFAULT 0.0,
                    report_path TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
            )
            # Safe additive migrations for existing DBs
            existing_cols = {
                r["name"]
                for r in conn.execute("PRAGMA table_info(extraction_jobs)").fetchall()
            }
            for col_name, col_def in (
                ("current_polling_unit", "TEXT"),
                ("current_ward_index", "INTEGER DEFAULT 0"),
                ("total_wards_in_lga", "INTEGER DEFAULT 0"),
                ("wards_covered_total", "INTEGER DEFAULT 0"),
                ("polling_units_completed", "INTEGER DEFAULT 0"),
                ("total_polling_units_estimated", "INTEGER DEFAULT 0"),
            ):
                if col_name not in existing_cols:
                    conn.execute(
                        f"ALTER TABLE extraction_jobs ADD COLUMN {col_name} {col_def}"
                    )

            failed_cols = {
                r["name"]
                for r in conn.execute("PRAGMA table_info(failed_records)").fetchall()
            }
            if "detail_url" not in failed_cols:
                conn.execute("ALTER TABLE failed_records ADD COLUMN detail_url TEXT")

    # ---- Job Operations ----

    def create_job(self, job: ExtractionJob) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO extraction_jobs (
                    job_id, job_name, config_json, status, created_at, started_at,
                    completed_at, current_lga, current_ward, current_page,
                    total_pages_estimated, pages_completed, records_discovered,
                    records_saved, duplicates_detected, failed_records_count,
                    job_output_dir, error_message
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    job.job_id,
                    job.config.job_name,
                    json.dumps(job.config.to_dict()),
                    job.status.value,
                    job.created_at,
                    job.started_at,
                    job.completed_at,
                    job.current_lga,
                    job.current_ward,
                    job.current_page,
                    job.total_pages_estimated,
                    job.pages_completed,
                    job.records_discovered,
                    job.records_saved,
                    job.duplicates_detected,
                    job.failed_records_count,
                    job.job_output_dir,
                    job.error_message,
                ),
            )

    def update_job(self, job: ExtractionJob) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE extraction_jobs SET
                    status = ?,
                    started_at = ?,
                    completed_at = ?,
                    current_lga = ?,
                    current_ward = ?,
                    current_polling_unit = ?,
                    current_ward_index = ?,
                    total_wards_in_lga = ?,
                    wards_covered_total = ?,
                    current_page = ?,
                    total_pages_estimated = ?,
                    pages_completed = ?,
                    polling_units_completed = ?,
                    total_polling_units_estimated = ?,
                    records_discovered = ?,
                    records_saved = ?,
                    duplicates_detected = ?,
                    failed_records_count = ?,
                    job_output_dir = ?,
                    error_message = ?
                WHERE job_id = ?
                """,
                (
                    job.status.value,
                    job.started_at,
                    job.completed_at,
                    job.current_lga,
                    job.current_ward,
                    job.current_polling_unit,
                    job.current_ward_index,
                    job.total_wards_in_lga,
                    job.wards_covered_total,
                    job.current_page,
                    job.total_pages_estimated,
                    job.pages_completed,
                    job.polling_units_completed,
                    job.total_polling_units_estimated,
                    job.records_discovered,
                    job.records_saved,
                    job.duplicates_detected,
                    job.failed_records_count,
                    job.job_output_dir,
                    job.error_message,
                    job.job_id,
                ),
            )

    def get_job(self, job_id: str) -> Optional[ExtractionJob]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM extraction_jobs WHERE job_id = ?", (job_id,)
            ).fetchone()
            return self._row_to_job(row) if row else None

    def list_jobs(self, limit: int = 100) -> list[ExtractionJob]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM extraction_jobs ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
            return [self._row_to_job(r) for r in rows]

    def get_latest_unfinished_job(self) -> Optional[ExtractionJob]:
        """Return the most recent unfinished job (prioritizing interrupted RUNNING jobs)."""
        unfinished_statuses = (
            JobStatus.RUNNING.value,
            JobStatus.PENDING.value,
            JobStatus.WAITING_VERIFICATION.value,
            JobStatus.PAUSED.value,
        )
        placeholders = ", ".join("?" for _ in unfinished_statuses)
        with self._connect() as conn:
            row = conn.execute(
                f"""
                SELECT * FROM extraction_jobs
                WHERE status IN ({placeholders})
                ORDER BY
                    CASE status
                        WHEN 'RUNNING' THEN 0
                        WHEN 'PENDING' THEN 1
                        WHEN 'WAITING_VERIFICATION' THEN 2
                        WHEN 'PAUSED' THEN 3
                        ELSE 4
                    END ASC,
                    COALESCE(started_at, created_at) DESC
                LIMIT 1
                """,
                unfinished_statuses,
            ).fetchone()
            return self._row_to_job(row) if row else None

    def delete_job(self, job_id: str) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM extraction_jobs WHERE job_id = ?", (job_id,))

    def next_job_sequence_number(self) -> int:
        with self._connect() as conn:
            rows = conn.execute("SELECT job_id FROM extraction_jobs").fetchall()
        max_num = 0
        for r in rows:
            jid = str(r["job_id"])
            if jid.startswith("Extraction_Job_"):
                tail = jid.replace("Extraction_Job_", "", 1)
                if tail.isdigit():
                    max_num = max(max_num, int(tail))
        candidate = max(max_num + 1, len(rows) + 1)
        while self.get_job(f"Extraction_Job_{candidate:03d}") is not None:
            candidate += 1
        return candidate

    @staticmethod
    def _row_to_job(row: sqlite3.Row) -> ExtractionJob:
        cfg = ExtractionConfig.from_dict(json.loads(row["config_json"]))
        return ExtractionJob(
            job_id=row["job_id"],
            config=cfg,
            status=JobStatus(row["status"]),
            created_at=row["created_at"],
            started_at=row["started_at"],
            completed_at=row["completed_at"],
            current_lga=row["current_lga"],
            current_ward=row["current_ward"],
            current_polling_unit=row["current_polling_unit"] if "current_polling_unit" in row.keys() else None,
            current_ward_index=row["current_ward_index"] if "current_ward_index" in row.keys() else 0,
            total_wards_in_lga=row["total_wards_in_lga"] if "total_wards_in_lga" in row.keys() else 0,
            wards_covered_total=row["wards_covered_total"] if "wards_covered_total" in row.keys() else 0,
            current_page=row["current_page"],
            total_pages_estimated=row["total_pages_estimated"],
            pages_completed=row["pages_completed"],
            polling_units_completed=row["polling_units_completed"] if "polling_units_completed" in row.keys() else 0,
            total_polling_units_estimated=row["total_polling_units_estimated"] if "total_polling_units_estimated" in row.keys() else 0,
            records_discovered=row["records_discovered"],
            records_saved=row["records_saved"],
            duplicates_detected=row["duplicates_detected"],
            failed_records_count=row["failed_records_count"],
            job_output_dir=row["job_output_dir"] or "",
            error_message=row["error_message"],
        )

    # ---- Member Operations ----

    def member_exists(self, job_id: str, member_id: str) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM members WHERE job_id = ? AND member_id = ?",
                (job_id, member_id),
            ).fetchone()
            return row is not None

    def upsert_member(self, job_id: str, record: MemberRecord) -> bool:
        """Insert or update member. Returns True if newly inserted, False if duplicate updated."""
        is_new = not self.member_exists(job_id, record.member_id)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO members (
                    job_id, member_id, first_name, middle_name, last_name, full_name,
                    title, gender, date_of_birth, marital_status, phone, alternate_phone,
                    email, address, occupation, religion, tribe, state, lga, ward,
                    polling_unit, inec_id, registration_date, payment_status,
                    bank, account_name, account_number,
                    photo_filename, photo_relative_path, extracted_at, source_portal, detail_extracted
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(job_id, member_id) DO UPDATE SET
                    first_name = COALESCE(excluded.first_name, members.first_name),
                    middle_name = COALESCE(excluded.middle_name, members.middle_name),
                    last_name = COALESCE(excluded.last_name, members.last_name),
                    full_name = COALESCE(excluded.full_name, members.full_name),
                    title = COALESCE(excluded.title, members.title),
                    gender = COALESCE(excluded.gender, members.gender),
                    date_of_birth = COALESCE(excluded.date_of_birth, members.date_of_birth),
                    marital_status = COALESCE(excluded.marital_status, members.marital_status),
                    phone = COALESCE(excluded.phone, members.phone),
                    alternate_phone = COALESCE(excluded.alternate_phone, members.alternate_phone),
                    email = COALESCE(excluded.email, members.email),
                    address = COALESCE(excluded.address, members.address),
                    occupation = COALESCE(excluded.occupation, members.occupation),
                    religion = COALESCE(excluded.religion, members.religion),
                    tribe = COALESCE(excluded.tribe, members.tribe),
                    state = COALESCE(excluded.state, members.state),
                    lga = COALESCE(excluded.lga, members.lga),
                    ward = COALESCE(excluded.ward, members.ward),
                    polling_unit = COALESCE(excluded.polling_unit, members.polling_unit),
                    inec_id = COALESCE(excluded.inec_id, members.inec_id),
                    registration_date = COALESCE(excluded.registration_date, members.registration_date),
                    payment_status = COALESCE(excluded.payment_status, members.payment_status),
                    bank = COALESCE(excluded.bank, members.bank),
                    account_name = COALESCE(excluded.account_name, members.account_name),
                    account_number = COALESCE(excluded.account_number, members.account_number),
                    photo_filename = COALESCE(excluded.photo_filename, members.photo_filename),
                    photo_relative_path = COALESCE(excluded.photo_relative_path, members.photo_relative_path),
                    extracted_at = excluded.extracted_at,
                    source_portal = COALESCE(excluded.source_portal, members.source_portal),
                    detail_extracted = MAX(members.detail_extracted, excluded.detail_extracted)
                """,
                (
                    job_id,
                    record.member_id,
                    record.first_name,
                    record.middle_name,
                    record.last_name,
                    record.full_name,
                    record.title,
                    record.gender,
                    record.date_of_birth,
                    record.marital_status,
                    record.phone,
                    record.alternate_phone,
                    record.email,
                    record.address,
                    record.occupation,
                    record.religion,
                    record.tribe,
                    record.state,
                    record.lga,
                    record.ward,
                    record.polling_unit,
                    record.inec_id,
                    record.registration_date,
                    record.payment_status,
                    record.bank,
                    record.account_name,
                    record.account_number,
                    record.photo_filename,
                    record.photo_relative_path,
                    record.extracted_at,
                    record.source_portal,
                    1 if record.detail_extracted else 0,
                ),
            )
        return is_new

    def upsert_members_batch(
        self,
        job_id: str,
        records: list[MemberRecord],
    ) -> tuple[int, int]:
        """Persist a batch of MemberRecords in a single atomic SQLite transaction.

        Preserves existing non-empty fields on conflict (never overwrites valid data
        with NULL or empty strings). Returns (newly_inserted_count, duplicate_count).
        """
        inserted, dup_count, _ = self.upsert_members_batch_with_dups(job_id, records)
        return inserted, dup_count

    def upsert_members_batch_with_dups(
        self,
        job_id: str,
        records: list[MemberRecord],
    ) -> tuple[int, int, list[MemberRecord]]:
        """Persist a batch of MemberRecords and also return duplicate MemberRecords encountered."""
        if not records:
            return 0, 0, []

        # Deduplicate within the incoming batch while counting in-batch duplicates
        unique_map: dict[str, MemberRecord] = {}
        duplicate_recs: list[MemberRecord] = []
        in_batch_dups = 0
        for rec in records:
            if rec.member_id in unique_map:
                in_batch_dups += 1
                duplicate_recs.append(rec)
            unique_map[rec.member_id] = rec

        unique_records = list(unique_map.values())
        member_ids = [r.member_id for r in unique_records]

        with self._connect() as conn:
            existing_ids: set[str] = set()
            for start in range(0, len(member_ids), 500):
                chunk_ids = member_ids[start : start + 500]
                placeholders = ",".join("?" for _ in chunk_ids)
                rows = conn.execute(
                    f"SELECT member_id FROM members WHERE job_id = ? AND member_id IN ({placeholders})",
                    [job_id, *chunk_ids],
                ).fetchall()
                existing_ids.update(str(r["member_id"]) for r in rows)

            for rec in unique_records:
                if rec.member_id in existing_ids:
                    duplicate_recs.append(rec)

            params = [
                (
                    job_id,
                    r.member_id,
                    r.first_name,
                    r.middle_name,
                    r.last_name,
                    r.full_name,
                    r.title,
                    r.gender,
                    r.date_of_birth,
                    r.marital_status,
                    r.phone,
                    r.alternate_phone,
                    r.email,
                    r.address,
                    r.occupation,
                    r.religion,
                    r.tribe,
                    r.state,
                    r.lga,
                    r.ward,
                    r.polling_unit,
                    r.inec_id,
                    r.registration_date,
                    r.payment_status,
                    r.bank,
                    r.account_name,
                    r.account_number,
                    r.photo_filename,
                    r.photo_relative_path,
                    r.extracted_at,
                    r.source_portal,
                    1 if r.detail_extracted else 0,
                )
                for r in unique_records
            ]

            conn.executemany(
                """
                INSERT INTO members (
                    job_id, member_id, first_name, middle_name, last_name, full_name,
                    title, gender, date_of_birth, marital_status, phone, alternate_phone,
                    email, address, occupation, religion, tribe, state, lga, ward,
                    polling_unit, inec_id, registration_date, payment_status,
                    bank, account_name, account_number,
                    photo_filename, photo_relative_path, extracted_at, source_portal, detail_extracted
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(job_id, member_id) DO UPDATE SET
                    first_name = COALESCE(NULLIF(excluded.first_name, ''), members.first_name),
                    middle_name = COALESCE(NULLIF(excluded.middle_name, ''), members.middle_name),
                    last_name = COALESCE(NULLIF(excluded.last_name, ''), members.last_name),
                    full_name = COALESCE(NULLIF(excluded.full_name, ''), members.full_name),
                    title = COALESCE(NULLIF(excluded.title, ''), members.title),
                    gender = COALESCE(NULLIF(excluded.gender, ''), members.gender),
                    date_of_birth = COALESCE(NULLIF(excluded.date_of_birth, ''), members.date_of_birth),
                    marital_status = COALESCE(NULLIF(excluded.marital_status, ''), members.marital_status),
                    phone = COALESCE(NULLIF(excluded.phone, ''), members.phone),
                    alternate_phone = COALESCE(NULLIF(excluded.alternate_phone, ''), members.alternate_phone),
                    email = COALESCE(NULLIF(excluded.email, ''), members.email),
                    address = COALESCE(NULLIF(excluded.address, ''), members.address),
                    occupation = COALESCE(NULLIF(excluded.occupation, ''), members.occupation),
                    religion = COALESCE(NULLIF(excluded.religion, ''), members.religion),
                    tribe = COALESCE(NULLIF(excluded.tribe, ''), members.tribe),
                    state = COALESCE(NULLIF(excluded.state, ''), members.state),
                    lga = COALESCE(NULLIF(excluded.lga, ''), members.lga),
                    ward = COALESCE(NULLIF(excluded.ward, ''), members.ward),
                    polling_unit = COALESCE(NULLIF(excluded.polling_unit, ''), members.polling_unit),
                    inec_id = COALESCE(NULLIF(excluded.inec_id, ''), members.inec_id),
                    registration_date = COALESCE(NULLIF(excluded.registration_date, ''), members.registration_date),
                    payment_status = COALESCE(NULLIF(excluded.payment_status, ''), members.payment_status),
                    bank = COALESCE(NULLIF(excluded.bank, ''), members.bank),
                    account_name = COALESCE(NULLIF(excluded.account_name, ''), members.account_name),
                    account_number = COALESCE(NULLIF(excluded.account_number, ''), members.account_number),
                    photo_filename = COALESCE(NULLIF(excluded.photo_filename, ''), members.photo_filename),
                    photo_relative_path = COALESCE(NULLIF(excluded.photo_relative_path, ''), members.photo_relative_path),
                    extracted_at = excluded.extracted_at,
                    source_portal = COALESCE(NULLIF(excluded.source_portal, ''), members.source_portal),
                    detail_extracted = MAX(members.detail_extracted, excluded.detail_extracted)
                """,
                params,
            )

        db_dups = len(existing_ids)
        inserted = len(unique_records) - db_dups
        return inserted, db_dups + in_batch_dups, duplicate_recs

    def verify_integrity(self) -> tuple[bool, str]:
        """Run SQLite quick_check to verify database integrity."""
        with self._connect() as conn:
            res = conn.execute("PRAGMA quick_check").fetchone()[0]
            return res == "ok", str(res)

    def create_backup(self, backup_path: Path) -> Path:
        """Create a consistent online SQLite backup using sqlite3.Connection.backup()."""
        backup_path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            src = sqlite3.connect(str(self.db_path), timeout=30.0)
            dst = sqlite3.connect(str(backup_path))
            try:
                src.backup(dst)
            finally:
                dst.close()
                src.close()
        return backup_path

    def get_members(
        self,
        job_id: Optional[str] = None,
        lga: Optional[str] = None,
        ward: Optional[str] = None,
        search: Optional[str] = None,
        limit: int = 5000,
        offset: int = 0,
    ) -> list[MemberRecord]:
        clauses: list[str] = []
        params: list[Any] = []
        if job_id:
            clauses.append("job_id = ?")
            params.append(job_id)
        if lga:
            clauses.append("lga = ?")
            params.append(lga)
        if ward:
            clauses.append("ward = ?")
            params.append(ward)
        if search:
            clauses.append(
                "(member_id LIKE ? OR full_name LIKE ? OR first_name LIKE ? OR last_name LIKE ? OR phone LIKE ?)"
            )
            like = f"%{search}%"
            params.extend([like, like, like, like, like])

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        query = f"SELECT * FROM members {where_sql} ORDER BY lga, ward, polling_unit, member_id LIMIT ? OFFSET ?"
        params.extend([limit, offset])

        with self._connect() as conn:
            rows = conn.execute(query, params).fetchall()
            return [self._row_to_member(r) for r in rows]

    def get_all_unique_members(self) -> list[MemberRecord]:
        """Return all extracted members across all jobs, deduplicated by member_id (merging richest fields)."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM members
                ORDER BY detail_extracted DESC, extracted_at DESC
                """
            ).fetchall()

        merged: dict[str, MemberRecord] = {}
        merge_fields = (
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
            "photo_filename",
            "photo_relative_path",
            "source_portal",
        )
        for r in rows:
            rec = self._row_to_member(r)
            existing = merged.get(rec.member_id)
            if existing is None:
                merged[rec.member_id] = rec
            else:
                for f in merge_fields:
                    if not getattr(existing, f, None) and getattr(rec, f, None):
                        setattr(existing, f, getattr(rec, f))
                if rec.detail_extracted:
                    existing.detail_extracted = True

        return sorted(
            merged.values(),
            key=lambda m: (
                (m.lga or "").upper(),
                (m.ward or "").upper(),
                (m.polling_unit or "").upper(),
                m.member_id,
            ),
        )

    @staticmethod
    def _row_to_member(row: sqlite3.Row) -> MemberRecord:
        return MemberRecord(
            member_id=row["member_id"],
            first_name=row["first_name"],
            middle_name=row["middle_name"],
            last_name=row["last_name"],
            full_name=row["full_name"],
            title=row["title"],
            gender=row["gender"],
            date_of_birth=row["date_of_birth"],
            marital_status=row["marital_status"],
            phone=row["phone"],
            alternate_phone=row["alternate_phone"],
            email=row["email"],
            address=row["address"],
            occupation=row["occupation"],
            religion=row["religion"],
            tribe=row["tribe"],
            state=row["state"],
            lga=row["lga"],
            ward=row["ward"],
            polling_unit=row["polling_unit"],
            inec_id=row["inec_id"],
            registration_date=row["registration_date"],
            payment_status=row["payment_status"],
            bank=row["bank"],
            account_name=row["account_name"],
            account_number=row["account_number"],
            photo_filename=row["photo_filename"],
            photo_relative_path=row["photo_relative_path"],
            extraction_job_id=row["job_id"],
            extracted_at=row["extracted_at"],
            source_portal=row["source_portal"],
            detail_extracted=bool(row["detail_extracted"]),
        )

    # ---- Checkpoints & Failures ----

    def save_page_checkpoint(self, cp: PageCheckpoint) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO page_checkpoints (
                    job_id, lga, ward, page_number, records_found,
                    records_saved, duplicates_detected, errors_count, processed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(job_id, lga, ward, page_number) DO UPDATE SET
                    records_found = excluded.records_found,
                    records_saved = excluded.records_saved,
                    duplicates_detected = excluded.duplicates_detected,
                    errors_count = excluded.errors_count,
                    processed_at = excluded.processed_at
                """,
                (
                    cp.job_id,
                    cp.lga,
                    cp.ward,
                    cp.page_number,
                    cp.records_found,
                    cp.records_saved,
                    cp.duplicates_detected,
                    cp.errors_count,
                    cp.processed_at,
                ),
            )

    def get_completed_pages(self, job_id: str, lga: str, ward: str) -> set[int]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT page_number FROM page_checkpoints WHERE job_id = ? AND lga = ? AND ward = ? AND page_number > 0",
                (job_id, lga, ward),
            ).fetchall()
            return {int(r["page_number"]) for r in rows}

    def mark_scope_completed(self, job_id: str, lga: str, scope_key: str) -> None:
        """Record sentinel page_number = -1 to mark an entire PU/demographic pass completed for fast resume."""
        self.save_page_checkpoint(
            PageCheckpoint(
                job_id=job_id,
                lga=lga,
                ward=scope_key,
                page_number=-1,
                records_found=0,
                records_saved=0,
                duplicates_detected=0,
                errors_count=0,
            )
        )

    def is_scope_completed(self, job_id: str, lga: str, scope_key: str) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM page_checkpoints WHERE job_id = ? AND lga = ? AND ward = ? AND page_number = -1",
                (job_id, lga, scope_key),
            ).fetchone()
            return row is not None

    def record_failure(self, failure: FailedRecord) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO failed_records (
                    job_id, member_id, lga, ward, page_number, stage,
                    error_message, retry_count, resolved, detail_url, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    failure.job_id,
                    failure.member_id,
                    failure.lga,
                    failure.ward,
                    failure.page_number,
                    failure.stage,
                    failure.error_message,
                    failure.retry_count,
                    1 if failure.resolved else 0,
                    failure.detail_url,
                    failure.created_at,
                ),
            )

    def get_failed_records(
        self,
        job_id: Optional[str] = None,
        unresolved_only: bool = False,
        lga: Optional[str] = None,
        ward: Optional[str] = None,
    ) -> list[FailedRecord]:
        clauses: list[str] = []
        params: list[Any] = []
        if job_id:
            clauses.append("job_id = ?")
            params.append(job_id)
        if unresolved_only:
            clauses.append("resolved = 0")
        if lga:
            clauses.append("UPPER(TRIM(lga)) = UPPER(TRIM(?))")
            params.append(lga)
        if ward:
            clauses.append("UPPER(TRIM(ward)) = UPPER(TRIM(?))")
            params.append(ward)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        limit_sql = "" if job_id else " LIMIT 2000"
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM failed_records {where_sql} ORDER BY created_at DESC{limit_sql}",
                params,
            ).fetchall()
            return [
                FailedRecord(
                    job_id=r["job_id"],
                    member_id=r["member_id"],
                    lga=r["lga"],
                    ward=r["ward"],
                    page_number=r["page_number"],
                    stage=r["stage"],
                    error_message=r["error_message"],
                    retry_count=r["retry_count"],
                    resolved=bool(r["resolved"]),
                    detail_url=r["detail_url"] if "detail_url" in r.keys() else None,
                    created_at=r["created_at"],
                )
                for r in rows
            ]

    def mark_failed_records_resolved(
        self,
        member_ids: Optional[list[str]] = None,
        job_id: Optional[str] = None,
        lga: Optional[str] = None,
        ward: Optional[str] = None,
    ) -> int:
        """Mark matching unresolved failed_records as resolved. Returns count updated."""
        clauses: list[str] = ["resolved = 0"]
        params: list[Any] = []
        if job_id:
            clauses.append("job_id = ?")
            params.append(job_id)
        if lga:
            clauses.append("UPPER(TRIM(lga)) = UPPER(TRIM(?))")
            params.append(lga)
        if ward:
            clauses.append("UPPER(TRIM(ward)) = UPPER(TRIM(?))")
            params.append(ward)
        total_updated = 0
        with self._connect() as conn:
            if member_ids is not None:
                if not member_ids:
                    return 0
                for start in range(0, len(member_ids), 400):
                    chunk = member_ids[start : start + 400]
                    ph = ",".join("?" for _ in chunk)
                    cur = conn.execute(
                        f"UPDATE failed_records SET resolved = 1 WHERE {' AND '.join(clauses)} AND member_id IN ({ph})",
                        [*params, *chunk],
                    )
                    total_updated += cur.rowcount
            else:
                cur = conn.execute(
                    f"UPDATE failed_records SET resolved = 1 WHERE {' AND '.join(clauses)}",
                    params,
                )
                total_updated = cur.rowcount
        return total_updated

    # ---- Ward Catalog, Duplicates & Site Reconciliation ----

    def save_ward_catalog(self, lga: str, wards: list[str]) -> None:
        clean_lga = lga.strip().upper()
        if not clean_lga or not wards:
            return
        now = utc_now_iso()
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO ward_catalog (lga, ward, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(lga, ward) DO UPDATE SET updated_at = excluded.updated_at
                """,
                [(clean_lga, w.strip(), now) for w in wards if w and w.strip()],
            )

    def get_wards_for_lga(self, lga: str) -> list[str]:
        """Return known wards for an LGA from ward_catalog merged with extracted members."""
        clean_lga = lga.strip().upper()
        if not clean_lga:
            return []
        wards_set: dict[str, str] = {}
        with self._connect() as conn:
            for r in conn.execute(
                "SELECT ward FROM ward_catalog WHERE UPPER(TRIM(lga)) = ?", (clean_lga,)
            ).fetchall():
                w = (r["ward"] or "").strip()
                if w:
                    wards_set[w.upper()] = w
            for r in conn.execute(
                "SELECT DISTINCT ward FROM members WHERE UPPER(TRIM(lga)) = ? AND ward IS NOT NULL AND TRIM(ward) != ''",
                (clean_lga,),
            ).fetchall():
                w = (r["ward"] or "").strip()
                if w and w.upper() not in wards_set:
                    wards_set[w.upper()] = w
        return sorted(wards_set.values(), key=lambda x: x.upper())

    def get_wards_for_lgas(self, lgas: list[str]) -> dict[str, list[str]]:
        return {lga: self.get_wards_for_lga(lga) for lga in lgas}

    def record_duplicates(
        self,
        job_id: str,
        duplicates: list[DuplicateRecord],
    ) -> None:
        if not duplicates:
            return
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO duplicate_records (
                    job_id, member_id, lga, ward, page_number, occurrence_count, detected_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(job_id, member_id, lga, ward) DO UPDATE SET
                    occurrence_count = duplicate_records.occurrence_count + excluded.occurrence_count,
                    page_number = excluded.page_number,
                    detected_at = excluded.detected_at
                """,
                [
                    (
                        d.job_id or job_id,
                        d.member_id,
                        (d.lga or "").strip(),
                        (d.ward or "").strip(),
                        d.page_number,
                        max(1, d.occurrence_count),
                        d.detected_at,
                    )
                    for d in duplicates
                    if d.member_id
                ],
            )

    def get_duplicate_records(
        self,
        job_id: Optional[str] = None,
        lga: Optional[str] = None,
        limit: int = 2000,
    ) -> list[DuplicateRecord]:
        clauses: list[str] = []
        params: list[Any] = []
        if job_id:
            clauses.append("job_id = ?")
            params.append(job_id)
        if lga:
            clauses.append("UPPER(TRIM(lga)) = UPPER(TRIM(?))")
            params.append(lga)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM duplicate_records {where_sql} ORDER BY detected_at DESC LIMIT ?",
                params,
            ).fetchall()
            return [
                DuplicateRecord(
                    job_id=r["job_id"],
                    member_id=r["member_id"],
                    lga=r["lga"] or None,
                    ward=r["ward"] or None,
                    page_number=int(r["page_number"] or 0),
                    occurrence_count=int(r["occurrence_count"] or 1),
                    detected_at=r["detected_at"],
                )
                for r in rows
            ]

    def get_duplicate_counts_by_lga_ward(
        self,
        job_id: Optional[str] = None,
    ) -> dict[tuple[str, str], int]:
        """Return duplicate counts per (UPPER(lga), UPPER(ward)) combining duplicate_records & page_checkpoints."""
        counts: dict[tuple[str, str], int] = {}
        with self._connect() as conn:
            if job_id:
                cp_rows = conn.execute(
                    """
                    SELECT UPPER(TRIM(lga)) AS lga_k, UPPER(TRIM(ward)) AS ward_k,
                           COALESCE(SUM(duplicates_detected), 0) AS dup_cnt
                    FROM page_checkpoints
                    WHERE job_id = ? AND page_number > 0
                    GROUP BY UPPER(TRIM(lga)), UPPER(TRIM(ward))
                    """,
                    (job_id,),
                ).fetchall()
                dr_rows = conn.execute(
                    """
                    SELECT UPPER(TRIM(lga)) AS lga_k, UPPER(TRIM(ward)) AS ward_k,
                           COALESCE(SUM(occurrence_count), 0) AS dup_cnt
                    FROM duplicate_records
                    WHERE job_id = ?
                    GROUP BY UPPER(TRIM(lga)), UPPER(TRIM(ward))
                    """,
                    (job_id,),
                ).fetchall()
            else:
                cp_rows = conn.execute(
                    """
                    SELECT UPPER(TRIM(lga)) AS lga_k, UPPER(TRIM(ward)) AS ward_k,
                           COALESCE(SUM(duplicates_detected), 0) AS dup_cnt
                    FROM page_checkpoints
                    WHERE page_number > 0
                    GROUP BY UPPER(TRIM(lga)), UPPER(TRIM(ward))
                    """
                ).fetchall()
                dr_rows = conn.execute(
                    """
                    SELECT UPPER(TRIM(lga)) AS lga_k, UPPER(TRIM(ward)) AS ward_k,
                           COALESCE(SUM(occurrence_count), 0) AS dup_cnt
                    FROM duplicate_records
                    GROUP BY UPPER(TRIM(lga)), UPPER(TRIM(ward))
                    """
                ).fetchall()
            for r in cp_rows:
                k = (r["lga_k"] or "", r["ward_k"] or "")
                counts[k] = max(counts.get(k, 0), int(r["dup_cnt"] or 0))
            for r in dr_rows:
                k = (r["lga_k"] or "", r["ward_k"] or "")
                counts[k] = max(counts.get(k, 0), int(r["dup_cnt"] or 0))
        return counts

    def save_lga_reconciliation(
        self,
        lga: str,
        site_total: Optional[int],
        ward_totals: Optional[dict[str, int]] = None,
    ) -> None:
        clean_lga = lga.strip().upper()
        if not clean_lga:
            return
        now = utc_now_iso()
        with self._connect() as conn:
            existing = conn.execute(
                "SELECT site_total, ward_totals_json FROM lga_reconciliation WHERE lga = ?",
                (clean_lga,),
            ).fetchone()
            merged_wards: dict[str, int] = {}
            if existing and existing["ward_totals_json"]:
                try:
                    merged_wards = json.loads(existing["ward_totals_json"])
                except Exception:
                    merged_wards = {}
            if ward_totals:
                for w, cnt in ward_totals.items():
                    if w and cnt is not None:
                        merged_wards[w.strip()] = int(cnt)
            final_site_total = (
                int(site_total)
                if site_total is not None
                else (existing["site_total"] if existing else None)
            )
            conn.execute(
                """
                INSERT INTO lga_reconciliation (lga, site_total, ward_totals_json, last_checked_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(lga) DO UPDATE SET
                    site_total = COALESCE(excluded.site_total, lga_reconciliation.site_total),
                    ward_totals_json = excluded.ward_totals_json,
                    last_checked_at = excluded.last_checked_at
                """,
                (clean_lga, final_site_total, json.dumps(merged_wards), now),
            )

    def update_ward_site_total(self, lga: str, ward: str, site_total: int) -> None:
        if not lga or not ward:
            return
        self.save_lga_reconciliation(lga=lga, site_total=None, ward_totals={ward: int(site_total)})

    def get_all_lga_reconciliations(self) -> dict[str, LgaReconciliation]:
        result: dict[str, LgaReconciliation] = {}
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM lga_reconciliation").fetchall()
            for r in rows:
                try:
                    wt = json.loads(r["ward_totals_json"] or "{}")
                except Exception:
                    wt = {}
                result[str(r["lga"]).strip().upper()] = LgaReconciliation(
                    lga=r["lga"],
                    site_total=r["site_total"],
                    ward_totals=wt if isinstance(wt, dict) else {},
                    last_checked_at=r["last_checked_at"],
                )
        return result

    def get_existing_member_ids(
        self,
        lga: Optional[str] = None,
        ward: Optional[str] = None,
        job_id: Optional[str] = None,
    ) -> set[str]:
        clauses: list[str] = []
        params: list[Any] = []
        if job_id:
            clauses.append("job_id = ?")
            params.append(job_id)
        if lga:
            clauses.append("UPPER(TRIM(lga)) = UPPER(TRIM(?))")
            params.append(lga)
        if ward:
            clauses.append("UPPER(TRIM(ward)) = UPPER(TRIM(?))")
            params.append(ward)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT DISTINCT member_id FROM members {where_sql}",
                params,
            ).fetchall()
            return {str(r["member_id"]) for r in rows}

    def get_member_counts_by_ward(self, lga: str) -> dict[str, int]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT UPPER(TRIM(ward)) AS ward_k, COUNT(DISTINCT member_id) AS cnt
                FROM members
                WHERE UPPER(TRIM(lga)) = UPPER(TRIM(?)) AND ward IS NOT NULL AND TRIM(ward) != ''
                GROUP BY UPPER(TRIM(ward))
                """,
                (lga,),
            ).fetchall()
            return {str(r["ward_k"]): int(r["cnt"]) for r in rows}

    def get_latest_job_id_for_lga(self, lga: str) -> Optional[str]:
        """Find the most recent extraction job that contains members or config for this LGA."""
        clean = lga.strip().upper()
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT m.job_id
                FROM members m
                JOIN extraction_jobs j ON j.job_id = m.job_id
                WHERE UPPER(TRIM(m.lga)) = ?
                ORDER BY j.created_at DESC
                LIMIT 1
                """,
                (clean,),
            ).fetchone()
            if row:
                return str(row["job_id"])
        for job in self.list_jobs(limit=200):
            if any(l.strip().upper() == clean for l in job.config.lgas):
                return job.job_id
        return None

    # ---- Reports & Audit Log ----

    def record_generated_report(
        self,
        job_id: str,
        report_type: str,
        file_path: str,
        coverage: str = "",
        record_count: int = 0,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO generated_reports (
                    job_id, report_type, file_path, coverage, record_count, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (job_id, report_type, file_path, coverage, record_count, utc_now_iso()),
            )

    def list_generated_reports(self, job_id: Optional[str] = None) -> list[dict[str, Any]]:
        with self._connect() as conn:
            if job_id:
                rows = conn.execute(
                    "SELECT * FROM generated_reports WHERE job_id = ? ORDER BY created_at DESC",
                    (job_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM generated_reports ORDER BY created_at DESC LIMIT 500"
                ).fetchall()
            return [dict(r) for r in rows]

    def delete_generated_reports(
        self,
        job_id: str,
        report_type_prefixes: Optional[list[str]] = None,
    ) -> None:
        with self._connect() as conn:
            if not report_type_prefixes:
                conn.execute("DELETE FROM generated_reports WHERE job_id = ?", (job_id,))
            else:
                clauses = " OR ".join("report_type LIKE ?" for _ in report_type_prefixes)
                params = [job_id, *(f"{p}%" for p in report_type_prefixes)]
                conn.execute(
                    f"DELETE FROM generated_reports WHERE job_id = ? AND ({clauses})",
                    params,
                )

    def add_audit_entry(
        self,
        actor: str,
        action: str,
        job_id: Optional[str] = None,
        scope_summary: str = "",
        fields_summary: str = "",
        status: str = "",
        report_locations: str = "",
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO audit_log (
                    job_id, actor, action, scope_summary, fields_summary,
                    status, report_locations, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    job_id,
                    actor,
                    action,
                    scope_summary,
                    fields_summary,
                    status,
                    report_locations,
                    utc_now_iso(),
                ),
            )

    def list_audit_entries(self, limit: int = 200) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM audit_log ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(r) for r in rows]

    # ---- Data Matching History ----

    def record_match_history(
        self,
        source_files: list[str],
        scope_lga: str,
        total_uploaded: int,
        matched_count: int,
        possible_count: int,
        unmatched_count: int,
        report_path: str,
    ) -> int:
        match_rate = round((matched_count / max(1, total_uploaded)) * 100.0, 1)
        files_label = ", ".join(source_files)
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO match_history (
                    source_files, file_count, scope_lga, total_uploaded,
                    matched_count, possible_count, unmatched_count,
                    match_rate, report_path, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    files_label,
                    len(source_files),
                    scope_lga or "All Extracted LGAs",
                    int(total_uploaded),
                    int(matched_count),
                    int(possible_count),
                    int(unmatched_count),
                    match_rate,
                    report_path,
                    utc_now_iso(),
                ),
            )
            return int(cur.lastrowid or 0)

    def list_match_history(self, limit: int = 200) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM match_history ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(r) for r in rows]

    def delete_match_history(self, entry_id: int) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM match_history WHERE id = ?", (entry_id,))

    # ---- Dashboard Metrics (100% live DB-backed, never hardcoded) ----

    def get_dashboard_stats(self) -> dict[str, int]:
        with self._connect() as conn:
            records_extracted = conn.execute(
                "SELECT COUNT(DISTINCT member_id) FROM members"
            ).fetchone()[0]
            total_processed = conn.execute(
                "SELECT COALESCE(SUM(records_discovered), 0) FROM extraction_jobs"
            ).fetchone()[0]
            lgas_covered = conn.execute(
                "SELECT COUNT(DISTINCT lga) FROM members WHERE lga IS NOT NULL AND lga != ''"
            ).fetchone()[0]
            wards_processed = conn.execute(
                "SELECT COUNT(*) FROM (SELECT DISTINCT lga, ward FROM members WHERE ward IS NOT NULL AND ward != '')"
            ).fetchone()[0]
            completed_jobs = conn.execute(
                "SELECT COUNT(*) FROM extraction_jobs WHERE status IN (?, ?)",
                (JobStatus.COMPLETED.value, JobStatus.COMPLETED_WITH_ERRORS.value),
            ).fetchone()[0]
            failed_records = conn.execute(
                "SELECT COUNT(*) FROM failed_records WHERE resolved = 0"
            ).fetchone()[0]
            pending_jobs = conn.execute(
                "SELECT COUNT(*) FROM extraction_jobs WHERE status IN (?, ?, ?)",
                (JobStatus.PENDING.value, JobStatus.PAUSED.value, JobStatus.RUNNING.value),
            ).fetchone()[0]
            available_reports = conn.execute(
                "SELECT COUNT(*) FROM generated_reports"
            ).fetchone()[0]
            duplicates_detected = conn.execute(
                "SELECT COALESCE(SUM(duplicates_detected), 0) FROM extraction_jobs"
            ).fetchone()[0]

            return {
                "records_extracted": int(records_extracted or 0),
                "total_processed": int(total_processed or 0),
                "lgas_covered": int(lgas_covered or 0),
                "wards_processed": int(wards_processed or 0),
                "completed_jobs": int(completed_jobs or 0),
                "failed_records": int(failed_records or 0),
                "pending_jobs": int(pending_jobs or 0),
                "available_reports": int(available_reports or 0),
                "duplicates_detected": int(duplicates_detected or 0),
            }

    def get_lga_coverage_summary(self) -> list[dict[str, Any]]:
        """Reconcile extraction coverage across all 34 authorized Katsina LGAs against site totals."""
        from app.config.constants import KATSINA_LGAS

        with self._connect() as conn:
            member_rows = conn.execute(
                """
                SELECT UPPER(TRIM(lga)) AS lga_key,
                       COUNT(DISTINCT member_id) AS unique_members,
                       COUNT(DISTINCT CASE WHEN ward IS NOT NULL AND ward != '' THEN ward END) AS wards_count,
                       COUNT(DISTINCT CASE WHEN polling_unit IS NOT NULL AND polling_unit != '' THEN polling_unit END) AS pu_count
                FROM members
                WHERE lga IS NOT NULL AND lga != ''
                GROUP BY UPPER(TRIM(lga))
                """
            ).fetchall()
            member_map = {r["lga_key"]: dict(r) for r in member_rows}

            fail_rows = conn.execute(
                """
                SELECT UPPER(TRIM(lga)) AS lga_key, COUNT(*) AS fail_cnt
                FROM failed_records
                WHERE resolved = 0 AND lga IS NOT NULL AND lga != ''
                GROUP BY UPPER(TRIM(lga))
                """
            ).fetchall()
            fail_map = {r["lga_key"]: int(r["fail_cnt"]) for r in fail_rows}

            cp_dup_rows = conn.execute(
                """
                SELECT UPPER(TRIM(lga)) AS lga_key,
                       COALESCE(SUM(duplicates_detected), 0) AS dup_cnt
                FROM page_checkpoints
                WHERE page_number > 0 AND lga IS NOT NULL AND lga != ''
                GROUP BY UPPER(TRIM(lga))
                """
            ).fetchall()
            dup_map = {r["lga_key"]: int(r["dup_cnt"] or 0) for r in cp_dup_rows}

            dr_dup_rows = conn.execute(
                """
                SELECT UPPER(TRIM(lga)) AS lga_key,
                       COALESCE(SUM(occurrence_count), 0) AS dup_cnt
                FROM duplicate_records
                WHERE lga IS NOT NULL AND lga != ''
                GROUP BY UPPER(TRIM(lga))
                """
            ).fetchall()
            for r in dr_dup_rows:
                k = r["lga_key"]
                dup_map[k] = max(dup_map.get(k, 0), int(r["dup_cnt"] or 0))

            # Check jobs that explicitly targeted each LGA and completed
            completed_lgas: set[str] = set()
            for job in self.list_jobs(limit=500):
                if job.status in (JobStatus.COMPLETED, JobStatus.COMPLETED_WITH_ERRORS):
                    for l in job.config.lgas:
                        completed_lgas.add(l.strip().upper())

        reconciliations = self.get_all_lga_reconciliations()

        summary: list[dict[str, Any]] = []
        for lga in KATSINA_LGAS:
            key = lga.strip().upper()
            m_info = member_map.get(key, {})
            unique_members = int(m_info.get("unique_members", 0) or 0)
            wards_count = int(m_info.get("wards_count", 0) or 0)
            pu_count = int(m_info.get("pu_count", 0) or 0)
            errors = fail_map.get(key, 0)
            duplicates = dup_map.get(key, 0)
            rec = reconciliations.get(key)
            site_total = rec.site_total if rec else None
            missing_count: Optional[int] = None
            if site_total is not None:
                missing_count = max(0, site_total - unique_members)

            if site_total is not None and unique_members >= site_total and errors == 0:
                status = "EXACT MATCH"
            elif errors > 0:
                status = "HAS ERRORS"
            elif site_total is not None and unique_members < site_total and unique_members > 0:
                status = "MISSING RECORDS"
            elif key in completed_lgas and unique_members > 0:
                status = "COMPLETED"
            elif unique_members > 0:
                status = "PARTIAL / IN_PROGRESS"
            else:
                status = "PENDING"

            summary.append(
                {
                    "lga": lga,
                    "status": status,
                    "wards": wards_count,
                    "polling_units": pu_count,
                    "unique_members": unique_members,
                    "site_total": site_total,
                    "duplicates": duplicates,
                    "missing_count": missing_count,
                    "unresolved_errors": errors,
                    "last_checked_at": rec.last_checked_at if rec else None,
                }
            )
        return summary
