"""Core extraction engine orchestrating portal navigation, pagination, checkpoints, retries, and reporting."""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Callable, Optional

from app.browser.playwright_service import PlaywrightService
from app.browser.portal_client import PortalClient
from app.config.constants import JobStatus, KATSINA_LGAS, OutputFormat
from app.core.exceptions import (
    JobCancelledError,
    JobPausedError,
    SessionExpiredError,
    VerificationRequiredError,
)
from app.core.logging_config import create_job_file_handler
from app.extraction.quota_filter import apply_offline_quotas
from app.extraction.validator import RecordValidator
from app.models.job import ExtractionJob, FailedRecord, PageCheckpoint
from app.models.member import MemberRecord, utc_now_iso
from app.reporting.excel_reporter import ExcelReporter
from app.reporting.word_reporter import WordReporter
from app.storage.database import DatabaseManager
from app.storage.image_manager import ImageManager
from app.storage.json_store import (
    JsonExporter,
    ensure_job_directory_structure,
    export_hierarchical_folders,
)

logger = logging.getLogger("apc_system.engine")


class ExtractionEngine:
    """Executes extraction jobs with checkpointing, retry backoff, pause/resume/cancel, and reporting."""

    def __init__(
        self,
        db: DatabaseManager,
        exports_root: Path,
        session_state_path: Optional[Path] = None,
    ) -> None:
        self.db = db
        self.exports_root = exports_root
        self.session_state_path = session_state_path
        self.validator = RecordValidator()
        self._pause_requested = False
        self._cancel_requested = False

    def request_pause(self) -> None:
        self._pause_requested = True

    def request_cancel(self) -> None:
        self._cancel_requested = True

    def _check_control_flags(self) -> None:
        if self._cancel_requested:
            raise JobCancelledError("Extraction cancelled by administrator.")
        if self._pause_requested:
            raise JobPausedError("Extraction paused at safe checkpoint.")

    def run_job(
        self,
        job: ExtractionJob,
        username: str,
        password: str,
        on_progress: Optional[Callable[[ExtractionJob], None]] = None,
        on_log: Optional[Callable[[str], None]] = None,
        on_verification_required: Optional[Callable[[str], bool]] = None,
    ) -> ExtractionJob:
        """Run or resume an extraction job."""
        self._pause_requested = False
        self._cancel_requested = False

        dirs = ensure_job_directory_structure(self.exports_root, job.job_id)
        job.job_output_dir = str(dirs["root"])
        if not job.started_at:
            job.started_at = utc_now_iso()
        job.status = JobStatus.RUNNING
        job.error_message = None
        self.db.update_job(job)

        job_log_handler = create_job_file_handler(dirs["logs"] / "extraction_log.txt")
        root_logger = logging.getLogger("apc_system")
        root_logger.addHandler(job_log_handler)

        def emit_log(msg: str) -> None:
            logger.info(msg)
            if on_log:
                on_log(msg)

        def emit_progress() -> None:
            self.db.update_job(job)
            if on_progress:
                on_progress(job)

        self.db.add_audit_entry(
            actor=job.config.initiated_by,
            action="START_EXTRACTION_JOB",
            job_id=job.job_id,
            scope_summary=f"{job.config.state} | LGAs: {', '.join(job.config.lgas) or 'All Authorized'}",
            fields_summary=", ".join(job.config.selected_fields),
            status=JobStatus.RUNNING.value,
        )

        browser = PlaywrightService(
            headless=job.config.headless,
            storage_state_path=self.session_state_path,
        )
        image_mgr = ImageManager(dirs["photos"])

        try:
            browser.start()
            client = PortalClient(browser)

            emit_log(f"Connecting to portal: {job.config.login_url}")
            self._with_retries(
                lambda: client.login(
                    login_url=job.config.login_url,
                    username=username,
                    password=password,
                    wait_for_manual_verification=on_verification_required,
                ),
                max_retries=job.config.max_retries,
                delay=3.0,
            )
            emit_log("Authentication verified. Navigating to Members -> All Members.")
            self._with_retries(
                lambda: client.navigate_to_all_members(),
                max_retries=job.config.max_retries,
                delay=2.0,
            )

            filter_opts = client.inspect_filter_options()
            target_lgas = job.config.lgas or filter_opts.lgas or KATSINA_LGAS
            if filter_opts.lgas and job.config.lgas:
                # Filter to only LGAs actually authorized/present for this account
                available_lower = {x.lower(): x for x in filter_opts.lgas}
                authorized_lgas = [
                    available_lower[l.lower()]
                    for l in target_lgas
                    if l.lower() in available_lower
                ]
                if authorized_lgas:
                    target_lgas = authorized_lgas

            emit_log(f"Geographical scope resolved: {len(target_lgas)} LGA(s).")
            sample_limit = job.config.sample_limit

            for lga in target_lgas:
                self._check_control_flags()
                job.current_lga = lga
                job.current_ward = None
                emit_progress()

                configured_wards = job.config.wards_by_lga.get(lga, [])
                if not configured_wards:
                    try:
                        portal_wards = self._with_retries(
                            lambda: client.get_wards_for_lga(job.config.state, lga),
                            max_retries=job.config.max_retries,
                            delay=2.0,
                        )
                    except Exception as exc:
                        emit_log(f"Could not load wards for {lga}: {exc}; processing LGA as single scope.")
                        portal_wards = []
                    target_wards = portal_wards if portal_wards else [""]
                else:
                    target_wards = configured_wards

                job.total_wards_in_lga = len(target_wards)
                job.current_ward_index = 0
                emit_progress()

                for ward_idx, ward in enumerate(target_wards, start=1):
                    self._check_control_flags()
                    job.current_ward_index = ward_idx
                    job.current_ward = ward or "All Wards"
                    job.current_polling_unit = "All Polling Units (Bulk Ward Extraction)"

                    # Option B: Extract each Ward once (All Polling Units, All Genders, All Ages)
                    # at high page size (100), then apply demographic/PU quotas offline!
                    has_offline_quotas = bool(
                        job.config.demographic_quotas
                        or job.config.members_per_polling_unit
                        or job.config.male_count_per_pu > 0
                        or job.config.female_count_per_pu > 0
                    )
                    effective_page_size = 100 if has_offline_quotas else job.config.page_size
                    # If user only filtered a single gender/age without quotas, we can pass it directly;
                    # otherwise extract all so offline quotas have the full dataset.
                    portal_gender = "" if has_offline_quotas else (job.config.gender or "")
                    portal_age = "" if has_offline_quotas else (job.config.age_group or "")

                    cp_ward_key = ward or "ALL"
                    if self.db.is_scope_completed(job.job_id, lga, cp_ward_key):
                        emit_log(f"Skipping already-completed Ward: {lga} / {job.current_ward}")
                        job.wards_covered_total += 1
                        emit_progress()
                        continue

                    emit_log(
                        f"Extracting Ward {ward_idx}/{len(target_wards)}: {lga} / {job.current_ward} "
                        f"(Page Size={effective_page_size})"
                    )
                    emit_progress()

                    self._with_retries(
                        lambda: client.apply_filters(
                            state=job.config.state,
                            lga=lga,
                            ward=ward or None,
                            polling_unit=None,
                            gender=portal_gender,
                            age_group=portal_age,
                            page_size=effective_page_size,
                        ),
                        max_retries=job.config.max_retries,
                        delay=2.0,
                    )

                    completed_pages = self.db.get_completed_pages(job.job_id, lga, cp_ward_key)
                    prev_page_ids: set[str] = set()

                    while True:
                        self._check_control_flags()
                        curr_page, total_pages, _ = client.get_pagination_info()
                        job.current_page = curr_page
                        job.total_pages_estimated = max(job.total_pages_estimated, total_pages)
                        emit_progress()

                        if curr_page not in completed_pages:
                            rows_with_links = self._with_retries(
                                lambda: client.extract_current_page_rows(job.config.portal_url),
                                max_retries=job.config.max_retries,
                                delay=job.config.page_delay_seconds,
                            )

                            current_ids = {r.member_id for r, _ in rows_with_links}
                            if current_ids and current_ids == prev_page_ids:
                                emit_log(f"Repeated page content detected at page {curr_page}; stopping ward pagination.")
                                break
                            prev_page_ids = current_ids

                            found_cnt = len(rows_with_links)
                            saved_cnt = 0
                            dup_cnt = 0
                            err_cnt = 0
                            job.records_discovered += found_cnt

                            # Trim batch if sample_limit is set
                            if sample_limit:
                                remaining = max(0, sample_limit - job.records_saved)
                                rows_with_links = rows_with_links[:remaining]

                            for base_record, _ in rows_with_links:
                                base_record.extraction_job_id = job.job_id
                                if not base_record.lga:
                                    base_record.lga = lga
                                if not base_record.ward and ward:
                                    base_record.ward = ward

                            # Fast concurrent detail fetch in batches of 5
                            detail_errors: dict[str, str] = {}
                            if job.config.extract_details:
                                detail_items = [
                                    (rec, href) for rec, href in rows_with_links if href
                                ]
                                if detail_items:
                                    batch_results = client.extract_member_details_batch(
                                        items=detail_items,
                                        selected_fields=job.config.selected_fields,
                                        capture_photo=job.config.capture_photos,
                                        image_manager=image_mgr,
                                        job_root_dir=dirs["root"],
                                        batch_size=5,
                                    )
                                    for rec, err in batch_results:
                                        if err:
                                            detail_errors[rec.member_id] = err

                            for base_record, detail_href in rows_with_links:
                                self._check_control_flags()
                                try:
                                    if base_record.member_id in detail_errors:
                                        raise RuntimeError(detail_errors[base_record.member_id])

                                    is_valid, val_err = self.validator.validate_and_normalize(
                                        base_record, job.config.selected_fields
                                    )
                                    if not is_valid:
                                        raise ValueError(val_err or "Validation failed")

                                    inserted = self.db.upsert_member(job.job_id, base_record)
                                    if inserted:
                                        saved_cnt += 1
                                        job.records_saved += 1
                                    else:
                                        dup_cnt += 1
                                        job.duplicates_detected += 1

                                    if sample_limit and job.records_saved >= sample_limit:
                                        break
                                except (JobPausedError, JobCancelledError, SessionExpiredError, VerificationRequiredError):
                                    raise
                                except Exception as exc:
                                    err_cnt += 1
                                    job.failed_records_count += 1
                                    self.db.record_failure(
                                        FailedRecord(
                                            job_id=job.job_id,
                                            member_id=base_record.member_id,
                                            lga=lga,
                                            ward=ward,
                                            page_number=curr_page,
                                            stage="DETAIL" if detail_href else "LISTING",
                                            error_message=str(exc),
                                        )
                                    )
                                    emit_log(f"Error on member {base_record.member_id}: {exc}")

                            self.db.save_page_checkpoint(
                                PageCheckpoint(
                                    job_id=job.job_id,
                                    lga=lga,
                                    ward=cp_ward_key,
                                    page_number=curr_page,
                                    records_found=found_cnt,
                                    records_saved=saved_cnt,
                                    duplicates_detected=dup_cnt,
                                    errors_count=err_cnt,
                                )
                            )
                            job.pages_completed += 1
                            emit_progress()

                        if sample_limit and job.records_saved >= sample_limit:
                            emit_log(f"Sample limit of {sample_limit} records reached.")
                            break

                        if job.config.page_delay_seconds > 0:
                            time.sleep(job.config.page_delay_seconds)
                        if not client.go_next_page():
                            break

                    self.db.mark_scope_completed(job.job_id, lga, cp_ward_key)
                    job.wards_covered_total += 1
                    emit_progress()
                    if sample_limit and job.records_saved >= sample_limit:
                        break
                if sample_limit and job.records_saved >= sample_limit:
                    break

            job.completed_at = utc_now_iso()
            job.status = (
                JobStatus.COMPLETED_WITH_ERRORS
                if job.failed_records_count > 0
                else JobStatus.COMPLETED
            )
            emit_progress()

            # Generate configured reports
            report_paths = self.generate_reports_for_job(job)
            self.db.add_audit_entry(
                actor=job.config.initiated_by,
                action="COMPLETE_EXTRACTION_JOB",
                job_id=job.job_id,
                scope_summary=f"{job.records_saved} saved, {job.failed_records_count} failed",
                status=job.status.value,
                report_locations="; ".join(report_paths),
            )
            emit_log(f"Job {job.job_id} finished with status {job.status.value}.")
            return job

        except JobPausedError:
            job.status = JobStatus.PAUSED
            emit_progress()
            emit_log(f"Job {job.job_id} paused safely.")
            return job
        except JobCancelledError:
            job.status = JobStatus.CANCELLED
            job.completed_at = utc_now_iso()
            emit_progress()
            emit_log(f"Job {job.job_id} cancelled safely.")
            return job
        except VerificationRequiredError as exc:
            job.status = JobStatus.WAITING_VERIFICATION
            job.error_message = str(exc)
            emit_progress()
            emit_log(f"Verification required: {exc}")
            return job
        except SessionExpiredError as exc:
            job.status = JobStatus.PAUSED
            job.error_message = f"Session expired: {exc}"
            emit_progress()
            emit_log(f"Session expired; job paused for reauthentication.")
            return job
        except Exception as exc:
            job.status = JobStatus.FAILED
            job.error_message = str(exc)
            job.completed_at = utc_now_iso()
            emit_progress()
            emit_log(f"Job {job.job_id} interrupted/failed: {exc}")
            # Save partial reports for records already extracted so nothing is lost
            if job.records_saved > 0:
                try:
                    self.generate_reports_for_job(job)
                    emit_log(f"Partial reports saved for {job.records_saved} extracted records. You can Resume this job anytime.")
                except Exception as rep_exc:
                    emit_log(f"Could not save partial reports: {rep_exc}")
            return job
        finally:
            browser.stop()
            root_logger.removeHandler(job_log_handler)
            job_log_handler.close()

    def generate_reports_for_job(
        self,
        job: ExtractionJob,
        formats: Optional[list[OutputFormat]] = None,
    ) -> list[str]:
        """Generate JSON, Excel, and/or Word outputs from stored DB records without revisiting portal."""
        target_formats = formats or job.config.output_formats
        dirs = ensure_job_directory_structure(self.exports_root, job.job_id)
        all_members = self.db.get_members(job_id=job.job_id, limit=1_500_000)
        # Apply offline demographic & per-PU quotas for Excel/Word/By_LGA reports
        # while keeping the full raw dataset in SQLite and JSON/
        filtered_members = apply_offline_quotas(all_members, job.config)
        created_paths: list[str] = []

        if OutputFormat.JSON in target_formats:
            json_files = JsonExporter().export(job, all_members, dirs["json"])
            for rtype, path in json_files.items():
                self.db.record_generated_report(
                    job_id=job.job_id,
                    report_type=f"JSON_{rtype.upper()}",
                    file_path=str(path),
                    coverage=job.config.state,
                    record_count=len(all_members),
                )
                created_paths.append(str(path))

        if OutputFormat.EXCEL in target_formats:
            excel_files = ExcelReporter().generate(job, filtered_members, dirs["excel"])
            for path in excel_files:
                self.db.record_generated_report(
                    job_id=job.job_id,
                    report_type="EXCEL",
                    file_path=str(path),
                    coverage=job.config.state,
                    record_count=len(filtered_members),
                )
                created_paths.append(str(path))

        if OutputFormat.WORD in target_formats:
            word_docs = WordReporter().generate(job, filtered_members, dirs["word"], dirs["root"])
            for doc_info in word_docs:
                self.db.record_generated_report(
                    job_id=job.job_id,
                    report_type=doc_info["report_type"],
                    file_path=doc_info["path"],
                    coverage=doc_info["coverage"],
                    record_count=int(doc_info["count"]),
                )
                created_paths.append(doc_info["path"])

        # Also generate LGA -> Ward -> Polling Unit folder hierarchy from quota-filtered members
        hierarchical_paths = export_hierarchical_folders(
            job, filtered_members, dirs["root"], target_formats
        )
        created_paths.extend(str(p) for p in hierarchical_paths)

        return created_paths

    @staticmethod
    def _with_retries(func, max_retries: int, delay: float):
        attempt = 0
        while True:
            try:
                return func()
            except (JobPausedError, JobCancelledError, SessionExpiredError, VerificationRequiredError):
                raise
            except Exception:
                attempt += 1
                if attempt > max_retries:
                    raise
                time.sleep(delay * (2 ** (attempt - 1)))
