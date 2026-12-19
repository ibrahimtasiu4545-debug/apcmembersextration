"""Structured JSON export and job directory layout management."""

from __future__ import annotations

import json
import re
import shutil
from collections import defaultdict
from pathlib import Path
from typing import Any

from app.config.constants import OutputFormat
from app.models.job import ExtractionJob
from app.models.member import MemberRecord, utc_now_iso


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
) -> list[Path]:
    """Create By_LGA/<LGA>/<Ward>/<PU_Name>.docx files (Word docs directly inside each Ward folder)."""
    from app.reporting.word_reporter import WordReporter

    if not members or OutputFormat.WORD not in formats:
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
    word_reporter = WordReporter()

    for (lga, ward, pu), pu_members in sorted(grouped.items()):
        ward_dir = by_lga_root / safe_folder_name(lga) / safe_folder_name(ward)
        ward_dir.mkdir(parents=True, exist_ok=True)
        pu_safe = safe_folder_name(pu)
        word_path = ward_dir / f"{pu_safe}.docx"
        word_reporter._build_photo_grid_register(
            job, pu_members, word_path, job_root_dir
        )
        created.append(word_path)

    return created
