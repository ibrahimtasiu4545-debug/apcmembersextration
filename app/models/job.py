"""Extraction job, configuration, progress, checkpoint, and failure models."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Optional

from app.config.constants import (
    DEFAULT_SELECTED_FIELDS,
    JobStatus,
    OutputFormat,
    TARGET_STATE,
    WordReportMode,
)
from app.models.member import utc_now_iso


@dataclass
class ExtractionConfig:
    """Configuration for an extraction job."""

    job_name: str
    portal_url: str
    login_url: str
    state: str = TARGET_STATE
    lgas: list[str] = field(default_factory=list)  # empty means all authorized LGAs
    wards_by_lga: dict[str, list[str]] = field(default_factory=dict)  # empty list = all wards
    selected_fields: list[str] = field(default_factory=lambda: list(DEFAULT_SELECTED_FIELDS))
    extract_details: bool = True
    capture_photos: bool = True
    output_formats: list[OutputFormat] = field(
        default_factory=lambda: [OutputFormat.JSON, OutputFormat.EXCEL, OutputFormat.WORD]
    )
    word_report_mode: WordReportMode = WordReportMode.AGGREGATE
    word_batch_size: int = 200
    page_size: int = 25
    page_delay_seconds: float = 1.5
    detail_delay_seconds: float = 1.0
    max_retries: int = 3
    headless: bool = False
    sample_limit: Optional[int] = None  # If set, stops after N records (for Sample Extraction)
    members_per_polling_unit: Optional[int] = None  # If set, extracts up to N members per polling unit per ward
    gender: Optional[str] = None  # None = All, "Male", "Female"
    age_group: Optional[str] = None  # None = All, "18-35", "36-49", "50+"
    male_count_per_pu: int = 0  # If > 0, extracts this many Males per PU
    female_count_per_pu: int = 0  # If > 0, extracts this many Females per PU
    demographic_quotas: list[dict] = field(default_factory=list)  # [{"age_group": "18-35", "males": 2, "females": 2}, ...]
    destination_dir: str = ""
    initiated_by: str = "Administrator"

    def to_dict(self) -> dict:
        data = asdict(self)
        data["output_formats"] = [
            f.value if isinstance(f, OutputFormat) else str(f) for f in self.output_formats
        ]
        data["word_report_mode"] = (
            self.word_report_mode.value
            if isinstance(self.word_report_mode, WordReportMode)
            else str(self.word_report_mode)
        )
        return data

    @classmethod
    def from_dict(cls, raw: dict) -> "ExtractionConfig":
        data = dict(raw)
        raw_formats = data.get("output_formats")
        if raw_formats is None:
            data["output_formats"] = [OutputFormat.JSON]
        else:
            data["output_formats"] = [OutputFormat(f) for f in raw_formats]
        data["word_report_mode"] = WordReportMode(data.get("word_report_mode", "AGGREGATE"))
        return cls(**data)


@dataclass
class ExtractionJob:
    """Persistent extraction job entity."""

    job_id: str
    config: ExtractionConfig
    status: JobStatus = JobStatus.PENDING
    created_at: str = field(default_factory=utc_now_iso)
    started_at: Optional[str] = None
    completed_at: Optional[str] = None
    current_lga: Optional[str] = None
    current_ward: Optional[str] = None
    current_polling_unit: Optional[str] = None
    current_ward_index: int = 0
    total_wards_in_lga: int = 0
    wards_covered_total: int = 0
    current_page: int = 0
    total_pages_estimated: int = 0
    pages_completed: int = 0
    polling_units_completed: int = 0
    total_polling_units_estimated: int = 0
    records_discovered: int = 0
    records_saved: int = 0
    duplicates_detected: int = 0
    failed_records_count: int = 0
    job_output_dir: str = ""
    error_message: Optional[str] = None


@dataclass
class PageCheckpoint:
    """Tracks each processed listing page for auditability and safe resume."""

    job_id: str
    lga: str
    ward: str
    page_number: int
    records_found: int
    records_saved: int
    duplicates_detected: int
    errors_count: int
    processed_at: str = field(default_factory=utc_now_iso)


@dataclass
class FailedRecord:
    """Tracks a member or page failure separately for review and retry."""

    job_id: str
    member_id: Optional[str]
    lga: Optional[str]
    ward: Optional[str]
    page_number: int
    stage: str
    error_message: str
    retry_count: int = 0
    resolved: bool = False
    detail_url: Optional[str] = None
    created_at: str = field(default_factory=utc_now_iso)


@dataclass
class DuplicateRecord:
    """Tracks a duplicate Member ID encountered during extraction or reconciliation."""

    job_id: str
    member_id: str
    lga: Optional[str]
    ward: Optional[str]
    page_number: int = 0
    occurrence_count: int = 1
    detected_at: str = field(default_factory=utc_now_iso)


@dataclass
class LgaReconciliation:
    """Tracks site-reported totals vs locally extracted counts for an LGA."""

    lga: str
    site_total: Optional[int] = None
    extracted_count: int = 0
    duplicates_count: int = 0
    unresolved_errors: int = 0
    ward_totals: dict[str, int] = field(default_factory=dict)
    last_checked_at: Optional[str] = None
