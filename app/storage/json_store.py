"""Structured JSON export and job directory layout management."""

from __future__ import annotations

import json
import re
import shutil
import threading
import zipfile
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Optional

from app.config.constants import OutputFormat
from app.models.job import ExtractionJob
from app.models.member import MemberRecord, utc_now_iso

DEFAULT_ZIP_INCLUDE_FOLDERS: tuple[str, ...] = ("Excel", "Word", "By_LGA")
EXPORT_METADATA_FILENAME = ".export_meta.json"


def get_job_lga_prefix(
    job: ExtractionJob,
    members: Optional[list[MemberRecord]] = None,
) -> str:
    """Return a safe LGA-based filename prefix for Excel, Word, and ZIP exports."""
    lgas: list[str] = []
    if job.config.lgas:
        lgas = sorted({x.strip() for x in job.config.lgas if x and x.strip()})
    elif members:
        lgas = sorted({(m.lga or "").strip() for m in members if (m.lga or "").strip()})

    if len(lgas) == 1:
        return safe_folder_name(lgas[0])
    if 2 <= len(lgas) <= 3:
        return "_".join(safe_folder_name(x) for x in lgas)
    return f"{safe_folder_name(job.config.state or 'Katsina')}_All_LGAs"


def write_export_metadata(job_root_dir: Path, payload: dict[str, Any]) -> None:
    """Persist export mode/quota metadata outside Excel/Word/By_LGA so ZIP bundles exclude it."""
    job_root_dir.mkdir(parents=True, exist_ok=True)
    meta_path = job_root_dir / EXPORT_METADATA_FILENAME
    meta_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def read_export_metadata(job_root_dir: Path) -> Optional[dict[str, Any]]:
    """Read last generated export metadata for a job directory, if present."""
    meta_path = job_root_dir / EXPORT_METADATA_FILENAME
    if not meta_path.is_file():
        return None
    try:
        data = json.loads(meta_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def create_job_bundle_zip(
    src_dir: Path,
    dest_zip: Path,
    include_folders: tuple[str, ...] = DEFAULT_ZIP_INCLUDE_FOLDERS,
    on_progress: Optional[Callable[[int, str], None]] = None,
) -> int:
    """Create a ZIP archive containing only the specified folders from a job export directory.

    Defaults to ("Excel", "Word", "By_LGA") to exclude JSON, Photos, and Logs.
    Returns the number of files written to the archive.
    """
    dest_zip.parent.mkdir(parents=True, exist_ok=True)
    files_to_zip: list[Path] = []
    for folder_name in include_folders:
        folder_path = src_dir / folder_name
        if not folder_path.is_dir():
            continue
        for file_path in sorted(folder_path.rglob("*")):
            if file_path.is_file():
                files_to_zip.append(file_path)

    total = len(files_to_zip)
    if on_progress:
        on_progress(0, f"Packaging ZIP (0/{total} files)...")

    last_pct = -1
    with zipfile.ZipFile(dest_zip, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as zf:
        for idx, file_path in enumerate(files_to_zip, start=1):
            zf.write(file_path, file_path.relative_to(src_dir))
            if on_progress:
                pct = int((idx / max(1, total)) * 100)
                if pct != last_pct or idx == total:
                    last_pct = pct
                    on_progress(pct, f"Packaging ZIP ({idx}/{total} files)...")

    if on_progress and total == 0:
        on_progress(100, "Packaging ZIP complete (0 files)")
    return total


def safe_folder_name(value: str, max_len: int = 70) -> str:
    """Sanitize LGA, Ward, or Polling Unit names into safe Windows folder names."""
    cleaned = re.sub(r'[<>:"/\\|?*]+', "_", (value or "").strip())
    cleaned = re.sub(r"\s+", " ", cleaned).strip(". ")
    return (cleaned[:max_len].strip(". ")) or "Unspecified"


def ensure_job_directory_structure(exports_root: Path, job_folder_name: str) -> dict[str, Path]:
    """Create the standardized folder hierarchy for an extraction job."""
    job_dir = exports_root / job_folder_name
    dirs = {
        "root": job_dir,
        "json": job_dir / "JSON",
        "excel": job_dir / "Excel",
        "word": job_dir / "Word",
        "photos": job_dir / "Photos",
        "logs": job_dir / "Logs",
    }
    for path in dirs.values():
        path.mkdir(parents=True, exist_ok=True)
    return dirs


class JsonExporter:
    """Exports extracted member records and job summaries to structured JSON files."""

    def export(
        self,
        job: ExtractionJob,
        members: list[MemberRecord],
        json_dir: Path,
    ) -> dict[str, Path]:
        json_dir.mkdir(parents=True, exist_ok=True)
        selected_fields = job.config.selected_fields

        # Deduplicate by member_id and sort by LGA -> Ward -> Polling Unit -> Member ID
        unique_map: dict[str, MemberRecord] = {}
        for m in members:
            unique_map[m.member_id] = m
        unique_members = sorted(
            unique_map.values(),
            key=lambda m: (
                (m.lga or "").upper(),
                (m.ward or "").upper(),
                (m.polling_unit or "").upper(),
                m.member_id,
            ),
        )

        serialized = [m.to_export_dict(selected_fields) for m in unique_members]

        members_path = json_dir / "members.json"
        members_path.write_text(
            json.dumps(serialized, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

        # Grouped hierarchically by LGA -> Ward -> Polling Unit
        by_lga: dict[str, dict[str, dict[str, list[dict[str, Any]]]]] = defaultdict(
            lambda: defaultdict(lambda: defaultdict(list))
        )
        for item in serialized:
            lga_key = item.get("lga") or "Unspecified_LGA"
            ward_key = item.get("ward") or "Unspecified_Ward"
            pu_key = item.get("polling_unit") or "Unspecified_Polling_Unit"
            by_lga[lga_key][ward_key][pu_key].append(item)

        by_lga_path = json_dir / "members_by_lga.json"
        by_lga_path.write_text(
            json.dumps(
                {
                    lga: {ward: dict(pus) for ward, pus in wards.items()}
                    for lga, wards in by_lga.items()
                },
                indent=2,
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        summary_payload = {
            "job_id": job.job_id,
            "job_name": job.config.job_name,
            "status": job.status.value,
            "generated_at": utc_now_iso(),
            "portal_url": job.config.portal_url,
            "state": job.config.state,
            "selected_lgas": job.config.lgas or ["ALL_AUTHORIZED"],
            "selected_fields": selected_fields,
            "records_discovered": job.records_discovered,
            "unique_records_saved": len(unique_members),
            "duplicates_detected": job.duplicates_detected,
            "failed_records_count": job.failed_records_count,
            "pages_completed": job.pages_completed,
            "started_at": job.started_at,
            "completed_at": job.completed_at,
        }
        summary_path = json_dir / "extraction_summary.json"
        summary_path.write_text(
            json.dumps(summary_payload, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

        return {
            "members": members_path,
            "members_by_lga": by_lga_path,
            "extraction_summary": summary_path,
        }


def export_hierarchical_folders(
    job: ExtractionJob,
    members: list[MemberRecord],
    job_root_dir: Path,
    formats: list[OutputFormat],
    word_reporter: Optional[Any] = None,
    on_progress: Optional[Callable[[int, str], None]] = None,
) -> list[Path]:
    """Create By_LGA/<LGA>/<Ward>/<PU_Name>.docx files (Word docs directly inside each Ward folder)."""
    from app.reporting.word_reporter import WordReporter

    if not members or OutputFormat.WORD not in formats:
        if on_progress:
            on_progress(100, "No By_LGA documents needed")
        return []

    by_lga_root = job_root_dir / "By_LGA"
    grouped: dict[tuple[str, str, str], list[MemberRecord]] = defaultdict(list)
    for m in members:
        grouped[
            (
                m.lga or "Unspecified_LGA",
                m.ward or "Unspecified_Ward",
                m.polling_unit or "Unspecified_Polling_Unit",
            )
        ].append(m)

    created: list[Path] = []
    if word_reporter is None:
        word_reporter = WordReporter()

    tasks: list[tuple[list[MemberRecord], Path]] = []
    for (lga, ward, pu), pu_members in sorted(grouped.items()):
        ward_dir = by_lga_root / safe_folder_name(lga) / safe_folder_name(ward)
        ward_dir.mkdir(parents=True, exist_ok=True)
        pu_safe = safe_folder_name(pu)
        word_path = ward_dir / f"{pu_safe}.docx"
        tasks.append((pu_members, word_path))

    total_tasks = len(tasks)
    completed = 0
    counter_lock = threading.Lock()

    def _build_one(task: tuple[list[MemberRecord], Path]) -> Path:
        nonlocal completed
        pu_members, word_path = task
        word_reporter._build_photo_grid_register(
            job, pu_members, word_path, job_root_dir
        )
        with counter_lock:
            completed += 1
            done = completed
        if on_progress:
            pct = int((done / max(1, total_tasks)) * 100)
            on_progress(pct, f"Building By_LGA PU docs ({done}/{total_tasks})...")
        return word_path

    if len(tasks) > 1:
        with ThreadPoolExecutor(max_workers=4) as executor:
            created = list(executor.map(_build_one, tasks))
    elif tasks:
        created = [_build_one(tasks[0])]

    return created
