"""Data retention and administrative deletion controls."""

from __future__ import annotations

import logging
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.storage.database import DatabaseManager

logger = logging.getLogger("apc_system.retention")


class RetentionManager:
    """Handles administrative deletion of jobs/exports and retention policy enforcement."""

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db

    def delete_job_and_exports(self, job_id: str, actor: str = "Administrator") -> bool:
        """Delete a job's database records and its local export directory."""
        job = self.db.get_job(job_id)
        if not job:
            return False

        output_dir = Path(job.job_output_dir) if job.job_output_dir else None
        if output_dir and output_dir.exists() and output_dir.is_dir():
            shutil.rmtree(output_dir, ignore_errors=True)
            logger.info("Deleted export folder for job %s: %s", job_id, output_dir)

        self.db.delete_job(job_id)
        self.db.add_audit_entry(
            actor=actor,
            action="DELETE_JOB_AND_EXPORTS",
            job_id=job_id,
            scope_summary=job.config.job_name,
            status="DELETED",
        )
        return True

    def purge_expired_jobs(self, retention_days: int, actor: str = "SystemRetention") -> int:
        """Delete jobs older than retention_days. Returns number of purged jobs."""
        if retention_days <= 0:
            return 0
        cutoff = datetime.now(timezone.utc) - timedelta(days=retention_days)
        purged = 0
        for job in self.db.list_jobs(limit=1000):
            try:
                created = datetime.fromisoformat(job.created_at)
                if created.tzinfo is None:
                    created = created.replace(tzinfo=timezone.utc)
                if created < cutoff:
                    if self.delete_job_and_exports(job.job_id, actor=actor):
                        purged += 1
            except Exception as exc:
                logger.warning("Skipping retention check for %s: %s", job.job_id, exc)
        return purged
