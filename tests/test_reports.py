"""Tests for JSON, Excel, and Word reporting modules."""

import io
import json
from pathlib import Path

import openpyxl
from docx import Document
from PIL import Image

from app.config.constants import JobStatus, WordReportMode
from app.models.job import ExtractionConfig, ExtractionJob
from app.models.member import MemberRecord
from app.reporting.excel_reporter import ExcelReporter
from app.reporting.word_reporter import WordReporter
from app.storage.image_manager import ImageManager
from app.storage.json_store import (
    JsonExporter,
    ensure_job_directory_structure,
    export_hierarchical_folders,
)


def _make_sample_png_bytes() -> bytes:
    buf = io.BytesIO()
    img = Image.new("RGB", (60, 60), color=(11, 93, 59))
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_json_excel_word_reports_generation(tmp_path: Path) -> None:
    dirs = ensure_job_directory_structure(tmp_path, "Extraction_Job_001")
    img_mgr = ImageManager(dirs["photos"])
    fname, rel_path = img_mgr.save_photo_bytes("APC-001", _make_sample_png_bytes(), dirs["root"])

    cfg = ExtractionConfig(
        job_name="Katsina Sample",
        portal_url="https://apcregistration.com",
        login_url="https://apcregistration.com/admin/login",
        lgas=["Katsina", "Daura"],
        word_report_mode=WordReportMode.BOTH,
        word_batch_size=1,
    )
    job = ExtractionJob(
        job_id="JOB-001",
        config=cfg,
        status=JobStatus.COMPLETED,
        records_discovered=2,
        records_saved=2,
        job_output_dir=str(dirs["root"]),
    )

    members = [
        MemberRecord(
            member_id="APC-001",
            full_name="Ibrahim Lawal",
            gender="Male",
            phone="08030000001",
            state="Katsina",
            lga="Katsina",
            ward="Wakilin Arewa",
            photo_filename=fname,
            photo_relative_path=rel_path,
            extraction_job_id="JOB-001",
        ),
        MemberRecord(
            member_id="APC-002",
            full_name="Fatima Umar",
            gender="Female",
            phone="08030000002",
            state="Katsina",
            lga="Daura",
            ward="Sarkin Yara",
            extraction_job_id="JOB-001",
        ),
    ]

    # JSON
    json_files = JsonExporter().export(job, members, dirs["json"])
    assert json_files["members"].exists()
    parsed = json.loads(json_files["members"].read_text(encoding="utf-8"))
    assert len(parsed) == 2

    # Excel (single workbook with Summary, LGA & Ward Summary, and one sheet per Ward)
    excel_files = ExcelReporter().generate(job, members, dirs["excel"])
    assert excel_files[0].exists()
    wb = openpyxl.load_workbook(excel_files[0])
    assert "Summary" in wb.sheetnames
    assert "LGA & Ward Summary" in wb.sheetnames
    assert any("Wakilin Arewa" in name for name in wb.sheetnames)
    assert any("Sarkin Yara" in name for name in wb.sheetnames)

    # Word (both aggregate + batched individual profiles + index)
    word_files = WordReporter().generate(job, members, dirs["word"], dirs["root"])
    assert len(word_files) >= 3
    for wf in word_files:
        p = Path(wf["path"])
        assert p.exists()
        doc = Document(str(p))
        assert len(doc.paragraphs) > 0

    # Hierarchical By_LGA/<LGA>/<Ward>/<Polling_Unit>/ folders
    from app.config.constants import OutputFormat

    hier_files = export_hierarchical_folders(
        job,
        members,
        dirs["root"],
        [OutputFormat.JSON, OutputFormat.EXCEL, OutputFormat.WORD],
    )
    assert len(hier_files) >= 2
    ward_dir = dirs["root"] / "By_LGA" / "Katsina" / "Wakilin Arewa"
    assert (ward_dir / "Unspecified_Polling_Unit.docx").exists()
    assert not (ward_dir / "Unspecified_Polling_Unit.xlsx").exists()
