"""Core extraction engine orchestrating portal navigation, pagination, checkpoints, retries, and reporting."""

from __future__ import annotations

import difflib
import logging
import time
from pathlib import Path
from typing import Any, Callable, Optional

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
from app.extraction.concurrency import AdaptiveConcurrencyController
from app.extraction.metrics import JobTelemetry, PerformanceMonitor, StageTimings, classify_error
from app.extraction.quota_filter import apply_offline_quotas
from app.extraction.validator import RecordValidator
from app.models.job import (
    DuplicateRecord,
    ExtractionConfig,
    ExtractionJob,
    FailedRecord,
    PageCheckpoint,
)
from app.models.member import MemberRecord, utc_now_iso
from app.reporting.excel_reporter import ExcelReporter
from app.reporting.word_reporter import WordReporter
from app.storage.database import DatabaseManager
from app.storage.image_manager import ImageManager
from app.storage.json_store import (
    JsonExporter,
    ensure_job_directory_structure,
    export_hierarchical_folders,
    write_export_metadata,
)
from app.storage.photo_pipeline import PhotoPipeline

logger = logging.getLogger("apc_system.engine")


class ExtractionEngine:
    """Executes extraction jobs with checkpointing, retry backoff, pause/resume/cancel, and reporting."""

    def __init__(
        self,
        db: DatabaseManager,
        exports_root: Path,
        session_state_path: Optional[Path] = None,
        db_batch_size: int = 100,
    ) -> None:
        self.db = db
        self.exports_root = exports_root
        self.session_state_path = session_state_path
        self.db_batch_size = max(1, db_batch_size)
        self.validator = RecordValidator()
        self.last_timings: Optional[StageTimings] = None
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
        on_telemetry: Optional[Callable[[JobTelemetry], None]] = None,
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
            block_non_essential_assets=True,
        )
        image_mgr = ImageManager(dirs["photos"], max_dimension=320, jpeg_quality=80)
        photo_pipeline = PhotoPipeline(image_mgr, max_workers=3, max_queue_size=300)
        photo_pipeline.start()
        concurrency_ctrl = AdaptiveConcurrencyController(initial=5, minimum=2, maximum=15)
        monitor = PerformanceMonitor(job.job_id, db_batch_size=self.db_batch_size)
        self.last_timings = monitor.timings
        records_parsed_total = 0
        last_batch_status = "Idle"
        last_cp_label = "—"
        db_write_errors = 0

        def emit_telemetry() -> None:
            if not on_telemetry:
                return
            cur_rpm, avg_rpm, elapsed = monitor.compute_speeds()
            eta_sec, eta_disp, eta_comp, eta_conf = monitor.compute_eta(
                cur_rpm,
                avg_rpm,
                elapsed,
                sample_limit=job.config.sample_limit,
                total_saved=job.records_saved,
            )
            cm = concurrency_ctrl.snapshot()
            enq = photo_pipeline.enqueued_count
            proc = photo_pipeline.processed_count
            photo_pct = (proc / enq * 100.0) if enq > 0 else (100.0 if job.records_saved > 0 else 0.0)
            ward_pct = 0.0
            if monitor.ward_total_records and monitor.ward_total_records > 0:
                ward_pct = min(
                    100.0,
                    (monitor.ward_records_processed / monitor.ward_total_records) * 100.0,
                )
            elif job.total_pages_estimated > 0:
                ward_pct = min(100.0, (job.current_page / job.total_pages_estimated) * 100.0)
            on_telemetry(
                JobTelemetry(
                    job_id=job.job_id,
                    records_fetched=job.records_discovered,
                    records_parsed=records_parsed_total,
                    records_committed=job.records_saved,
                    duplicates_skipped=job.duplicates_detected,
                    records_failed=job.failed_records_count,
                    records_retrying=cm.retry_count,
                    current_rpm=cur_rpm,
                    avg_rpm=avg_rpm,
                    elapsed_seconds=elapsed,
                    eta_seconds=eta_sec,
                    eta_display=eta_disp,
                    eta_completion_time=eta_comp,
                    eta_confidence=eta_conf,
                    ward_progress_pct=round(ward_pct, 1),
                    current_concurrency=cm.current_concurrency,
                    min_concurrency=concurrency_ctrl.minimum,
                    max_concurrency=concurrency_ctrl.maximum,
                    max_concurrency_reached=cm.max_concurrency_reached,
                    avg_detail_ms=cm.avg_item_ms,
                    requests_ok=cm.successful_requests,
                    requests_failed=cm.failed_requests,
                    requests_retried=cm.retry_count,
                    photos_discovered=enq,
                    photos_processed=proc,
                    photos_pending=photo_pipeline.pending_count,
                    photos_failed=photo_pipeline.failed_count,
                    photo_completion_pct=round(photo_pct, 1),
                    db_batch_size=self.db_batch_size,
                    db_last_batch_status=last_batch_status,
                    db_write_errors=db_write_errors,
                    last_checkpoint=last_cp_label,
                    db_persistence_status="WAL Active",
                )
            )

        try:
            browser.start()
            client = PortalClient(browser)

            emit_log(f"Connecting to portal: {job.config.login_url}")
            t0 = time.perf_counter()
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
            monitor.timings.login_seconds += time.perf_counter() - t0
            emit_log("Authentication verified. Navigating to Members -> All Members.")
            t1 = time.perf_counter()
            self._with_retries(
                lambda: client.navigate_to_all_members(),
                max_retries=job.config.max_retries,
                delay=2.0,
            )
            monitor.timings.navigation_seconds += time.perf_counter() - t1
            monitor.mark_extraction_loop_start()

            filter_opts = client.inspect_filter_options()
            target_lgas = job.config.lgas or filter_opts.lgas or KATSINA_LGAS
            if filter_opts.lgas and job.config.lgas:
                # Filter to only LGAs actually authorized/present for this account (with fuzzy fallback)
                available_lower = {x.lower(): x for x in filter_opts.lgas}
                available_keys = list(available_lower.keys())
                authorized_lgas: list[str] = []
                for l in target_lgas:
                    lk = l.lower()
                    if lk in available_lower:
                        authorized_lgas.append(available_lower[lk])
                    else:
                        matches = difflib.get_close_matches(lk, available_keys, n=1, cutoff=0.8)
                        if matches:
                            resolved = available_lower[matches[0]]
                            emit_log(f"Matched LGA '{l}' to live portal option '{resolved}'.")
                            authorized_lgas.append(resolved)
                if authorized_lgas:
                    target_lgas = authorized_lgas

            emit_log(f"Geographical scope resolved: {len(target_lgas)} LGA(s).")
            sample_limit = job.config.sample_limit

            for lga in target_lgas:
                self._check_control_flags()
                job.current_lga = lga
                job.current_ward = None
                emit_progress()

                # Capture the portal's exact total count for this LGA for end-of-day reconciliation
                try:
                    site_lga_total = self._with_retries(
                        lambda: client.get_lga_site_total(job.config.state, lga),
                        max_retries=job.config.max_retries,
                        delay=2.0,
                        check_control=self._check_control_flags,
                    )
                    if site_lga_total is not None:
                        self.db.save_lga_reconciliation(lga, site_lga_total)
                        emit_log(f"Site total for {lga}: {site_lga_total:,} members.")
                except (JobPausedError, JobCancelledError, SessionExpiredError, VerificationRequiredError):
                    raise
                except Exception as exc:
                    emit_log(f"Could not read site total for {lga}: {exc}")

                configured_wards = job.config.wards_by_lga.get(lga, [])
                if not configured_wards:
                    try:
                        portal_wards = self._with_retries(
                            lambda: client.get_wards_for_lga(job.config.state, lga),
                            max_retries=job.config.max_retries,
                            delay=2.0,
                            check_control=self._check_control_flags,
                        )
                        if portal_wards:
                            self.db.save_ward_catalog(lga, portal_wards)
                    except (JobPausedError, JobCancelledError, SessionExpiredError, VerificationRequiredError):
                        raise
                    except Exception as exc:
                        cached_wards = self.db.get_wards_for_lga(lga)
                        if cached_wards:
                            emit_log(
                                f"Could not load live wards for {lga} ({exc}); using {len(cached_wards)} cached ward(s)."
                            )
                            portal_wards = cached_wards
                        else:
                            emit_log(f"Could not load wards for {lga}: {exc}; processing LGA as single scope.")
                            portal_wards = []
                    target_wards = portal_wards if portal_wards else [""]
                else:
                    self.db.save_ward_catalog(lga, configured_wards)
                    target_wards = configured_wards

                job.total_wards_in_lga = len(target_wards)
                job.current_ward_index = 0
                emit_progress()

                for ward_idx, ward in enumerate(target_wards, start=1):
                    self._check_control_flags()
                    job.current_ward_index = ward_idx
                    job.current_ward = ward or "All Wards"
                    job.current_polling_unit = "All Polling Units (Bulk Ward Extraction)"
                    monitor.start_new_ward(ward_idx, len(target_wards))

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

                    t_flt = time.perf_counter()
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
                    monitor.timings.filter_seconds += time.perf_counter() - t_flt

                    completed_pages = self.db.get_completed_pages(job.job_id, lga, cp_ward_key)
                    prev_page_ids: set[str] = set()

                    while True:
                        self._check_control_flags()
                        curr_page, total_pages, total_ward_recs = client.get_pagination_info()
                        if total_ward_recs is not None:
                            monitor.ward_total_records = total_ward_recs
                            if ward:
                                self.db.update_ward_site_total(lga, ward, total_ward_recs)
                        job.current_page = curr_page
                        job.total_pages_estimated = max(job.total_pages_estimated, total_pages)
                        emit_progress()
                        emit_telemetry()

                        if curr_page not in completed_pages:
                            t_pg = time.perf_counter()
                            rows_with_links = self._with_retries(
                                lambda: client.extract_current_page_rows(job.config.portal_url),
                                max_retries=job.config.max_retries,
                                delay=job.config.page_delay_seconds,
                            )
                            monitor.timings.pagination_seconds += time.perf_counter() - t_pg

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
                                    t_det = time.perf_counter()
                                    batch_results = client.extract_member_details_batch(
                                        items=detail_items,
                                        selected_fields=job.config.selected_fields,
                                        capture_photo=job.config.capture_photos,
                                        image_manager=image_mgr,
                                        job_root_dir=dirs["root"],
                                        batch_size=concurrency_ctrl.current,
                                        photo_pipeline=photo_pipeline,
                                        concurrency_controller=concurrency_ctrl,
                                    )
                                    monitor.timings.detail_fetch_seconds += time.perf_counter() - t_det
                                    for rec, err in batch_results:
                                        if err:
                                            detail_errors[rec.member_id] = err

                                    # Automatic recovery retry pass for transient network/detail errors
                                    if detail_errors:
                                        for retry_attempt in range(1, 3):
                                            self._check_control_flags()
                                            retry_items = [
                                                (rec, href)
                                                for rec, href in detail_items
                                                if rec.member_id in detail_errors
                                            ]
                                            if not retry_items:
                                                break
                                            wait_s = 3.0 * retry_attempt
                                            emit_log(
                                                f"Retrying {len(retry_items)} failed detail fetch(es) "
                                                f"in {lga}/{job.current_ward} p.{curr_page} (attempt {retry_attempt}/2)..."
                                            )
                                            self._sleep_with_control(wait_s)
                                            retry_results = client.extract_member_details_batch(
                                                items=retry_items,
                                                selected_fields=job.config.selected_fields,
                                                capture_photo=job.config.capture_photos,
                                                image_manager=image_mgr,
                                                job_root_dir=dirs["root"],
                                                batch_size=max(2, concurrency_ctrl.current // 2),
                                                photo_pipeline=photo_pipeline,
                                                concurrency_controller=concurrency_ctrl,
                                            )
                                            for rec, err in retry_results:
                                                if not err:
                                                    detail_errors.pop(rec.member_id, None)
                                                else:
                                                    detail_errors[rec.member_id] = err

                            validated_batch: list[MemberRecord] = []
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

                                    validated_batch.append(base_record)
                                    records_parsed_total += 1
                                except (JobPausedError, JobCancelledError, SessionExpiredError, VerificationRequiredError):
                                    raise
                                except Exception as exc:
                                    err_cnt += 1
                                    job.failed_records_count += 1
                                    stage_cat = classify_error(
                                        "DETAIL" if detail_href else "LISTING", str(exc)
                                    )
                                    self.db.record_failure(
                                        FailedRecord(
                                            job_id=job.job_id,
                                            member_id=base_record.member_id,
                                            lga=lga,
                                            ward=ward,
                                            page_number=curr_page,
                                            stage=stage_cat,
                                            error_message=str(exc),
                                            detail_url=detail_href,
                                        )
                                    )
                                    emit_log(f"Error [{stage_cat}] on member {base_record.member_id}: {exc}")

                            # Persist validated records in controlled atomic SQLite batches
                            t_db = time.perf_counter()
                            for b_start in range(0, len(validated_batch), self.db_batch_size):
                                b_chunk = validated_batch[b_start : b_start + self.db_batch_size]
                                try:
                                    ins_cnt, dup_chunk_cnt, dup_recs = self.db.upsert_members_batch_with_dups(
                                        job.job_id, b_chunk
                                    )
                                    saved_cnt += ins_cnt
                                    dup_cnt += dup_chunk_cnt
                                    job.records_saved += ins_cnt
                                    job.duplicates_detected += dup_chunk_cnt
                                    if dup_recs:
                                        self.db.record_duplicates(
                                            job.job_id,
                                            [
                                                DuplicateRecord(
                                                    job_id=job.job_id,
                                                    member_id=d.member_id,
                                                    lga=d.lga or lga,
                                                    ward=d.ward or ward,
                                                    page_number=curr_page,
                                                )
                                                for d in dup_recs
                                            ],
                                        )
                                    last_batch_status = f"Committed {len(b_chunk)} rows ({ins_cnt} new, {dup_chunk_cnt} dup)"
                                except Exception as db_exc:
                                    db_write_errors += 1
                                    last_batch_status = f"Batch error: {db_exc}"
                                    raise
                            monitor.timings.db_write_seconds += time.perf_counter() - t_db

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
                            last_cp_label = f"{cp_ward_key} p.{curr_page}"
                            job.pages_completed += 1
                            monitor.record_page_processed(found_cnt)
                            emit_progress()
                            emit_telemetry()

                        if sample_limit and job.records_saved >= sample_limit:
                            emit_log(f"Sample limit of {sample_limit} records reached.")
                            break

                        if job.config.page_delay_seconds > 0:
                            time.sleep(job.config.page_delay_seconds)
                        t_next = time.perf_counter()
                        has_next = client.go_next_page()
                        monitor.timings.pagination_seconds += time.perf_counter() - t_next
                        if not has_next:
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

            # Drain all queued background photo tasks before generating Word/Excel reports
            t_ph = time.perf_counter()
            photo_pipeline.shutdown(wait=True)
            monitor.timings.photo_drain_seconds += time.perf_counter() - t_ph
            emit_telemetry()
            for failed_mid, failed_reason in photo_pipeline.pop_failed_tasks():
                self.db.record_failure(
                    FailedRecord(
                        job_id=job.job_id,
                        member_id=failed_mid,
                        lga=job.current_lga,
                        ward=job.current_ward,
                        page_number=job.current_page,
                        stage="PHOTO",
                        error_message=failed_reason,
                    )
                )
            cm = concurrency_ctrl.snapshot()
            emit_log(
                f"Photo pipeline finished: {photo_pipeline.processed_count} processed, "
                f"{photo_pipeline.failed_count} failed | "
                f"Concurrency: final={cm.current_concurrency}, max={cm.max_concurrency_reached}, "
                f"avg_detail_ms={cm.avg_item_ms}"
            )

            # Generate configured reports (or skip if DB-only mode)
            if job.config.output_formats:
                report_paths = self.generate_reports_for_job(job)
                report_locations_str = "; ".join(report_paths)
            else:
                emit_log(
                    "Extraction saved to database only (no auto-generated reports). "
                    "Use Download Records to export Excel/Word anytime."
                )
                report_locations_str = "Database only"

            self.db.add_audit_entry(
                actor=job.config.initiated_by,
                action="COMPLETE_EXTRACTION_JOB",
                job_id=job.job_id,
                scope_summary=f"{job.records_saved} saved, {job.failed_records_count} failed",
                status=job.status.value,
                report_locations=report_locations_str,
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
            if job.records_saved > 0 and job.config.output_formats:
                try:
                    self.generate_reports_for_job(job)
                    emit_log(f"Partial reports saved for {job.records_saved} extracted records. You can Resume this job anytime.")
                except Exception as rep_exc:
                    emit_log(f"Could not save partial reports: {rep_exc}")
            return job
        finally:
            photo_pipeline.shutdown(wait=True)
            browser.stop()
            root_logger.removeHandler(job_log_handler)
            job_log_handler.close()

    def generate_reports_for_job(
        self,
        job: ExtractionJob,
        formats: Optional[list[OutputFormat]] = None,
        ignore_quotas: bool = False,
        quota_config_override: Optional[ExtractionConfig] = None,
        export_mode_meta: Optional[dict[str, Any]] = None,
        on_progress: Optional[Callable[[int, str], None]] = None,
    ) -> list[str]:
        """Generate JSON, Excel, and/or Word outputs from stored DB records without revisiting portal."""
        target_formats = formats if formats is not None else job.config.output_formats
        if not target_formats:
            if on_progress:
                on_progress(100, "No report formats selected")
            return []

        weights: list[tuple[str, int]] = []
        if OutputFormat.JSON in target_formats:
            weights.append(("JSON", 5))
        if OutputFormat.EXCEL in target_formats:
            weights.append(("EXCEL", 10))
        if OutputFormat.WORD in target_formats:
            weights.append(("WORD", 40))
            weights.append(("BY_LGA", 45))
        total_weight = sum(w for _, w in weights) or 1
        spans: dict[str, tuple[float, float]] = {}
        cursor = 0.0
        for name, w in weights:
            width = (w / total_weight) * 100.0
            spans[name] = (cursor, cursor + width)
            cursor += width

        def _stage_cb(stage: str) -> Callable[[int, str], None]:
            start_pct, end_pct = spans.get(stage, (0.0, 100.0))

            def _emit(pct: int, msg: str) -> None:
                if on_progress:
                    clamped = max(0, min(100, pct))
                    mapped = int(start_pct + (clamped / 100.0) * (end_pct - start_pct))
                    on_progress(min(99, mapped), msg)

            return _emit

        if on_progress:
            on_progress(0, "Loading member records from database...")

        dirs = ensure_job_directory_structure(self.exports_root, job.job_id)
        all_members = self.db.get_members(job_id=job.job_id, limit=1_500_000)

        # Apply offline demographic & per-PU quotas unless explicitly generating an unfiltered export
        if ignore_quotas:
            filtered_members = list(all_members)
        elif quota_config_override is not None:
            filtered_members = apply_offline_quotas(all_members, quota_config_override)
        else:
            filtered_members = apply_offline_quotas(all_members, job.config)

        created_paths: list[str] = []

        if OutputFormat.JSON in target_formats:
            cb = _stage_cb("JSON")
            cb(10, "Writing JSON exports...")
            self.db.delete_generated_reports(job.job_id, ["JSON"])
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
            cb(100, "JSON exports complete")

        if OutputFormat.EXCEL in target_formats:
            cb = _stage_cb("EXCEL")
            for stale_xlsx in dirs["excel"].glob("*.xlsx"):
                if stale_xlsx.is_file():
                    stale_xlsx.unlink()
            self.db.delete_generated_reports(job.job_id, ["EXCEL"])
            excel_files = ExcelReporter().generate(
                job,
                filtered_members,
                dirs["excel"],
                on_progress=cb,
                reconciliations=self.db.get_all_lga_reconciliations(),
                duplicate_records=self.db.get_duplicate_records(job_id=job.job_id),
                dup_counts_by_lga_ward=self.db.get_duplicate_counts_by_lga_ward(job_id=job.job_id),
            )
            for path in excel_files:
                self.db.record_generated_report(
                    job_id=job.job_id,
                    report_type="EXCEL",
                    file_path=str(path),
                    coverage=job.config.state,
                    record_count=len(filtered_members),
                )
                created_paths.append(str(path))

        word_reporter: Optional[WordReporter] = None
        if OutputFormat.WORD in target_formats:
            cb_word = _stage_cb("WORD")
            for stale_doc in dirs["word"].glob("*.docx"):
                if stale_doc.is_file():
                    stale_doc.unlink()
            self.db.delete_generated_reports(job.job_id, ["WORD"])
            word_reporter = WordReporter()
            word_docs = word_reporter.generate(
                job,
                filtered_members,
                dirs["word"],
                dirs["root"],
                on_progress=cb_word,
            )
            for doc_info in word_docs:
                self.db.record_generated_report(
                    job_id=job.job_id,
                    report_type=doc_info["report_type"],
                    file_path=doc_info["path"],
                    coverage=doc_info["coverage"],
                    record_count=int(doc_info["count"]),
                )
                created_paths.append(doc_info["path"])

        # Also generate LGA -> Ward -> Polling Unit folder hierarchy from selected members
        cb_lga = _stage_cb("BY_LGA") if OutputFormat.WORD in target_formats else None
        hierarchical_paths = export_hierarchical_folders(
            job,
            filtered_members,
            dirs["root"],
            target_formats,
            word_reporter=word_reporter,
            on_progress=cb_lga,
        )
        created_paths.extend(str(p) for p in hierarchical_paths)

        if OutputFormat.EXCEL in target_formats or OutputFormat.WORD in target_formats:
            default_mode = "ALL" if ignore_quotas else "JOB_QUOTA"
            default_sig = (
                "ALL"
                if ignore_quotas
                else (
                    f"OVERRIDE:{quota_config_override.demographic_quotas}|"
                    f"{quota_config_override.members_per_polling_unit}"
                    if quota_config_override is not None
                    else f"JOB:{job.config.demographic_quotas}|{job.config.members_per_polling_unit}"
                )
            )
            meta_payload: dict[str, Any] = {
                "mode": (export_mode_meta or {}).get("mode", default_mode),
                "signature": (export_mode_meta or {}).get("signature", default_sig),
                "record_count": len(filtered_members),
                "total_saved": len(all_members),
                "formats": [f.value for f in target_formats],
                "generated_at": utc_now_iso(),
            }
            write_export_metadata(dirs["root"], meta_payload)

        if on_progress:
            on_progress(100, "Reports generated")
        return created_paths

    def verify_and_resolve_lgas(
        self,
        lgas: list[str],
        login_url: str,
        portal_url: str,
        state: str,
        username: str,
        password: str,
        resolve_missing: bool = True,
        headless: bool = False,
        capture_photos: bool = True,
        on_log: Optional[Callable[[str], None]] = None,
        on_progress: Optional[Callable[[int, str], None]] = None,
    ) -> dict[str, Any]:
        """Verify each LGA against the live site total and optionally extract missing/failed records.

        Ensures every extracted LGA reaches parity with the site's exact figure, resolves
        unresolved errors caused by internet interruptions, and records any site duplicates.
        """
        self._pause_requested = False
        self._cancel_requested = False

        def emit_log(msg: str) -> None:
            logger.info(msg)
            if on_log:
                on_log(msg)

        def emit_prog(pct: int, msg: str) -> None:
            if on_progress:
                on_progress(max(0, min(100, pct)), msg)

        browser = PlaywrightService(
            headless=headless,
            storage_state_path=self.session_state_path,
            block_non_essential_assets=True,
        )
        summary: dict[str, Any] = {
            "lgas_checked": 0,
            "records_recovered": 0,
            "errors_resolved": 0,
            "duplicates_found": 0,
            "lga_results": [],
        }

        try:
            emit_prog(2, "Launching browser & signing into portal...")
            browser.start()
            client = PortalClient(browser)
            self._with_retries(
                lambda: client.login(login_url=login_url, username=username, password=password),
                max_retries=4,
                delay=3.0,
                check_control=self._check_control_flags,
            )
            self._with_retries(
                lambda: client.navigate_to_all_members(),
                max_retries=4,
                delay=2.0,
                check_control=self._check_control_flags,
            )

            filter_opts = client.inspect_filter_options()
            available_lower = {x.lower(): x for x in filter_opts.lgas}
            available_keys = list(available_lower.keys())

            total_lgas = max(1, len(lgas))
            for lga_idx, raw_lga in enumerate(lgas, start=1):
                self._check_control_flags()
                lk = raw_lga.strip().lower()
                portal_lga = available_lower.get(lk)
                if not portal_lga and available_keys:
                    matches = difflib.get_close_matches(lk, available_keys, n=1, cutoff=0.8)
                    portal_lga = available_lower[matches[0]] if matches else raw_lga
                portal_lga = portal_lga or raw_lga

                base_pct = int(((lga_idx - 1) / total_lgas) * 90) + 5
                emit_prog(base_pct, f"Checking site total for {portal_lga} ({lga_idx}/{total_lgas})...")
                emit_log(f"--- Reconciling LGA {lga_idx}/{total_lgas}: {portal_lga} ---")

                site_lga_total = self._with_retries(
                    lambda: client.get_lga_site_total(state, portal_lga),
                    max_retries=4,
                    delay=2.5,
                    check_control=self._check_control_flags,
                )
                self.db.save_lga_reconciliation(portal_lga, site_lga_total)
                local_lga_ids = self.db.get_existing_member_ids(lga=portal_lga)
                unresolved_lga = self.db.get_failed_records(unresolved_only=True, lga=portal_lga)

                emit_log(
                    f"{portal_lga}: Site Total = {site_lga_total if site_lga_total is not None else 'Unknown'} | "
                    f"Local Unique = {len(local_lga_ids):,} | Unresolved Errors = {len(unresolved_lga)}"
                )

                portal_wards = self._with_retries(
                    lambda: client.get_wards_for_lga(state, portal_lga),
                    max_retries=4,
                    delay=2.0,
                    check_control=self._check_control_flags,
                )
                if portal_wards:
                    self.db.save_ward_catalog(portal_lga, portal_wards)

                lga_recovered = 0
                lga_resolved = 0
                lga_dups = 0
                ward_totals: dict[str, int] = {}

                if resolve_missing and (
                    (site_lga_total is not None and len(local_lga_ids) < site_lga_total)
                    or len(unresolved_lga) > 0
                ):
                    target_job_id = self.db.get_latest_job_id_for_lga(portal_lga)
                    if not target_job_id:
                        seq = self.db.next_job_sequence_number()
                        target_job_id = f"Extraction_Job_{seq:03d}"
                        rec_cfg = ExtractionConfig(
                            job_name=f"{portal_lga} Recovery",
                            portal_url=portal_url,
                            login_url=login_url,
                            state=state,
                            lgas=[portal_lga],
                            output_formats=[],
                            capture_photos=capture_photos,
                            headless=headless,
                        )
                        rec_job = ExtractionJob(
                            job_id=target_job_id,
                            config=rec_cfg,
                            status=JobStatus.RUNNING,
                            started_at=utc_now_iso(),
                        )
                        self.db.create_job(rec_job)
                    target_job = self.db.get_job(target_job_id)
                    dirs = ensure_job_directory_structure(self.exports_root, target_job_id)
                    image_mgr = ImageManager(dirs["photos"], max_dimension=320, jpeg_quality=80)
                    photo_pipeline = PhotoPipeline(image_mgr, max_workers=3, max_queue_size=300)
                    photo_pipeline.start()
                    concurrency_ctrl = AdaptiveConcurrencyController(initial=5, minimum=2, maximum=12)

                    try:
                        local_ward_counts = self.db.get_member_counts_by_ward(portal_lga)
                        unresolved_by_ward: dict[str, set[str]] = {}
                        for fr in unresolved_lga:
                            wk = (fr.ward or "").strip().upper()
                            unresolved_by_ward.setdefault(wk, set())
                            if fr.member_id:
                                unresolved_by_ward[wk].add(fr.member_id)

                        wards_to_scan = portal_wards if portal_wards else [""]
                        for w_idx, ward in enumerate(wards_to_scan, start=1):
                            self._check_control_flags()
                            ward_label = ward or "All Wards"
                            w_pct = base_pct + int((w_idx / max(1, len(wards_to_scan))) * (85 / total_lgas))
                            emit_prog(w_pct, f"Checking {portal_lga} / {ward_label} ({w_idx}/{len(wards_to_scan)})...")

                            self._with_retries(
                                lambda: client.apply_filters(
                                    state=state,
                                    lga=portal_lga,
                                    ward=ward or None,
                                    gender="",
                                    age_group="",
                                    page_size=100,
                                ),
                                max_retries=4,
                                delay=2.0,
                                check_control=self._check_control_flags,
                            )
                            _, _, site_ward_total = client.get_pagination_info()
                            if ward and site_ward_total is not None:
                                ward_totals[ward] = site_ward_total
                                self.db.update_ward_site_total(portal_lga, ward, site_ward_total)

                            wk = ward.strip().upper()
                            local_w_cnt = local_ward_counts.get(wk, 0) if ward else len(local_lga_ids)
                            ward_failed_ids = unresolved_by_ward.get(wk, set())

                            if (
                                site_ward_total is not None
                                and local_w_cnt >= site_ward_total
                                and not ward_failed_ids
                            ):
                                emit_log(
                                    f"  [OK] {portal_lga} / {ward_label}: Local {local_w_cnt:,} == Site {site_ward_total:,}"
                                )
                                continue

                            emit_log(
                                f"  [RESOLVING] {portal_lga} / {ward_label}: Local {local_w_cnt:,} vs "
                                f"Site {site_ward_total if site_ward_total is not None else '?'} "
                                f"(Unresolved errors: {len(ward_failed_ids)})"
                            )
                            seen_in_ward: set[str] = set()
                            prev_page_ids: set[str] = set()
                            while True:
                                self._check_control_flags()
                                curr_page, _, _ = client.get_pagination_info()
                                rows_with_links = self._with_retries(
                                    lambda: client.extract_current_page_rows(portal_url),
                                    max_retries=4,
                                    delay=2.0,
                                    check_control=self._check_control_flags,
                                )
                                current_ids = {r.member_id for r, _ in rows_with_links}
                                if current_ids and current_ids == prev_page_ids:
                                    break
                                prev_page_ids = current_ids

                                missing_items: list[tuple[MemberRecord, Optional[str]]] = []
                                page_site_dups: list[DuplicateRecord] = []
                                for rec, href in rows_with_links:
                                    if rec.member_id in seen_in_ward:
                                        lga_dups += 1
                                        page_site_dups.append(
                                            DuplicateRecord(
                                                job_id=target_job_id,
                                                member_id=rec.member_id,
                                                lga=portal_lga,
                                                ward=ward or rec.ward,
                                                page_number=curr_page,
                                            )
                                        )
                                        continue
                                    seen_in_ward.add(rec.member_id)

                                    if rec.member_id not in local_lga_ids or rec.member_id in ward_failed_ids:
                                        rec.extraction_job_id = target_job_id
                                        if not rec.lga:
                                            rec.lga = portal_lga
                                        if not rec.ward and ward:
                                            rec.ward = ward
                                        missing_items.append((rec, href))

                                if page_site_dups:
                                    self.db.record_duplicates(target_job_id, page_site_dups)

                                if missing_items:
                                    detail_items = [(r, h) for r, h in missing_items if h]
                                    detail_errors: dict[str, str] = {}
                                    selected_fields = (
                                        target_job.config.selected_fields
                                        if target_job
                                        else ExtractionConfig(
                                            job_name="", portal_url=portal_url, login_url=login_url
                                        ).selected_fields
                                    )
                                    if detail_items:
                                        batch_res = client.extract_member_details_batch(
                                            items=detail_items,
                                            selected_fields=selected_fields,
                                            capture_photo=capture_photos,
                                            image_manager=image_mgr,
                                            job_root_dir=dirs["root"],
                                            batch_size=concurrency_ctrl.current,
                                            photo_pipeline=photo_pipeline,
                                            concurrency_controller=concurrency_ctrl,
                                        )
                                        for rec, err in batch_res:
                                            if err:
                                                detail_errors[rec.member_id] = err

                                    valid_recs: list[MemberRecord] = []
                                    for rec, _ in missing_items:
                                        if rec.member_id in detail_errors:
                                            continue
                                        ok, _ = self.validator.validate_and_normalize(rec, selected_fields)
                                        if ok:
                                            valid_recs.append(rec)

                                    if valid_recs:
                                        ins_cnt, dup_cnt, _ = self.db.upsert_members_batch_with_dups(
                                            target_job_id, valid_recs
                                        )
                                        saved_ids = [r.member_id for r in valid_recs]
                                        local_lga_ids.update(saved_ids)
                                        lga_recovered += ins_cnt
                                        lga_dups += dup_cnt
                                        resolved_now = self.db.mark_failed_records_resolved(
                                            member_ids=saved_ids, lga=portal_lga
                                        )
                                        lga_resolved += resolved_now
                                        if target_job:
                                            target_job.records_saved += ins_cnt
                                            target_job.duplicates_detected += dup_cnt
                                            target_job.failed_records_count = max(
                                                0, target_job.failed_records_count - resolved_now
                                            )
                                            self.db.update_job(target_job)

                                if not client.go_next_page():
                                    break

                            # If all members of this ward are now present in DB, mark any remaining
                            # unresolved errors for those saved member_ids as resolved
                            if ward_failed_ids:
                                already_present = [mid for mid in ward_failed_ids if mid in local_lga_ids]
                                if already_present:
                                    lga_resolved += self.db.mark_failed_records_resolved(
                                        member_ids=already_present, lga=portal_lga
                                    )
                    finally:
                        photo_pipeline.shutdown(wait=True)

                    # Re-check final job status if errors were cleared
                    if target_job:
                        rem_errs = len(self.db.get_failed_records(job_id=target_job.job_id, unresolved_only=True))
                        target_job.failed_records_count = rem_errs
                        if rem_errs == 0 and target_job.status in (
                            JobStatus.COMPLETED_WITH_ERRORS,
                            JobStatus.RUNNING,
                        ):
                            target_job.status = JobStatus.COMPLETED
                        if not target_job.completed_at:
                            target_job.completed_at = utc_now_iso()
                        self.db.update_job(target_job)
                elif not resolve_missing and portal_wards:
                    # Also record ward-level site totals when only verifying
                    for ward in portal_wards:
                        self._check_control_flags()
                        try:
                            self._with_retries(
                                lambda: client.apply_filters(
                                    state=state,
                                    lga=portal_lga,
                                    ward=ward,
                                    gender="",
                                    age_group="",
                                ),
                                max_retries=3,
                                delay=1.5,
                                check_control=self._check_control_flags,
                            )
                            _, _, w_tot = client.get_pagination_info()
                            if w_tot is not None:
                                ward_totals[ward] = w_tot
                        except Exception:
                            continue

                if ward_totals:
                    self.db.save_lga_reconciliation(portal_lga, site_lga_total, ward_totals)

                final_local = len(self.db.get_existing_member_ids(lga=portal_lga))
                final_errs = len(self.db.get_failed_records(unresolved_only=True, lga=portal_lga))
                summary["lgas_checked"] += 1
                summary["records_recovered"] += lga_recovered
                summary["errors_resolved"] += lga_resolved
                summary["duplicates_found"] += lga_dups
                summary["lga_results"].append(
                    {
                        "lga": portal_lga,
                        "site_total": site_lga_total,
                        "local_total": final_local,
                        "recovered": lga_recovered,
                        "errors_resolved": lga_resolved,
                        "remaining_errors": final_errs,
                        "duplicates": lga_dups,
                    }
                )
                emit_log(
                    f"Completed {portal_lga}: Site={site_lga_total} | Local={final_local:,} | "
                    f"Recovered={lga_recovered:,} | Errors Resolved={lga_resolved} | Remaining Errors={final_errs}"
                )

            emit_prog(100, "Reconciliation & error resolution complete.")
            return summary
        finally:
            browser.stop()

    def _sleep_with_control(self, seconds: float) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self._check_control_flags()
            time.sleep(min(0.5, max(0.05, end - time.monotonic())))

    @staticmethod
    def _is_network_error(exc: Exception) -> bool:
        msg = str(exc).lower()
        return any(
            k in msg
            for k in (
                "err_internet_disconnected",
                "err_connection_timed_out",
                "err_connection_reset",
                "err_connection_refused",
                "err_name_not_resolved",
                "err_network_changed",
                "net::err_",
                "timed out",
                "timeout",
                "failed to fetch",
                "connection reset",
                "connection aborted",
                "temporarily unavailable",
            )
        )

    @classmethod
    def _with_retries(
        cls,
        func,
        max_retries: int,
        delay: float,
        check_control: Optional[Callable[[], None]] = None,
    ):
        attempt = 0
        while True:
            if check_control:
                check_control()
            try:
                return func()
            except (JobPausedError, JobCancelledError, SessionExpiredError, VerificationRequiredError):
                raise
            except Exception as exc:
                attempt += 1
                effective_max = max(max_retries, 6) if cls._is_network_error(exc) else max_retries
                if attempt > effective_max:
                    raise
                backoff = min(30.0, delay * (2 ** (attempt - 1)))
                logger.warning(
                    "Transient error (%s); retrying in %.1fs (attempt %d/%d)...",
                    exc,
                    backoff,
                    attempt,
                    effective_max,
                )
                end = time.monotonic() + backoff
                while time.monotonic() < end:
                    if check_control:
                        check_control()
                    time.sleep(min(0.5, max(0.05, end - time.monotonic())))
