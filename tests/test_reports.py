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

    # Excel (single workbook with LGA-prefixed filename, Summary, LGA & Ward Summary, and one sheet per Ward)
    excel_files = ExcelReporter().generate(job, members, dirs["excel"])
    assert excel_files[0].exists()
    assert excel_files[0].name == "Daura_Katsina_APC_Membership_Report.xlsx"
    wb = openpyxl.load_workbook(excel_files[0])
    assert "Summary" in wb.sheetnames
    assert "LGA & Ward Summary" in wb.sheetnames
    assert any("Wakilin Arewa" in name for name in wb.sheetnames)
    assert any("Sarkin Yara" in name for name in wb.sheetnames)

    # Verify Summary sheet includes Site Total, Duplicates Detected, and Parity Status
    summary_ws = wb["Summary"]
    summary_labels = {
        summary_ws.cell(row=r, column=1).value: summary_ws.cell(row=r, column=2).value
        for r in range(1, summary_ws.max_row + 1)
    }
    assert "Site Total (Portal)" in summary_labels
    assert "Duplicates Detected" in summary_labels
    assert "Site Parity Status" in summary_labels

    # Verify LGA & Ward Summary sheet includes Site Total, Duplicates Found, Missing, Match Status
    lw_ws = wb["LGA & Ward Summary"]
    lw_headers = [lw_ws.cell(row=1, column=c).value for c in range(1, 9)]
    assert lw_headers == [
        "LGA",
        "Ward",
        "Polling Units",
        "Site Total",
        "Extracted",
        "Duplicates Found",
        "Missing / Variance",
        "Match Status",
    ]

    # Word (both aggregate + batched individual profiles + index)
    word_files = WordReporter().generate(job, members, dirs["word"], dirs["root"])
    assert len(word_files) >= 3
    for wf in word_files:
        p = Path(wf["path"])
        assert p.exists()
        doc = Document(str(p))
        assert len(doc.paragraphs) > 0
    assert (dirs["word"] / "Daura_Katsina_APC_Membership_Report.docx").exists()
    assert (dirs["word"] / "Daura_Katsina_Profiles_Index.docx").exists()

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


def test_create_job_bundle_zip_only_includes_reports_folders(tmp_path: Path) -> None:
    import zipfile

    from app.storage.json_store import create_job_bundle_zip

    job_dir = tmp_path / "Extraction_Job_099"
    for rel in (
        "Excel/report.xlsx",
        "Word/report.docx",
        "By_LGA/CHARANCHI/BANYE/PU1.docx",
        "JSON/members.json",
        "Photos/APC001.jpg",
        "Logs/extraction_log.txt",
        ".export_meta.json",
    ):
        p = job_dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"test-content")

    dest_zip = tmp_path / "bundle.zip"
    count = create_job_bundle_zip(job_dir, dest_zip)
    assert count == 3
    with zipfile.ZipFile(dest_zip, "r") as zf:
        names = sorted(zf.namelist())
    assert names == [
        "By_LGA/CHARANCHI/BANYE/PU1.docx",
        "Excel/report.xlsx",
        "Word/report.docx",
    ]


def test_word_reporter_resizes_oversized_photo_and_splits_docs(tmp_path: Path) -> None:
    import random
    import zipfile

    dirs = ensure_job_directory_structure(tmp_path, "Extraction_Job_Split")

    # Build a noisy >40 KB JPEG to trigger in-memory resizing without touching the file on disk
    rng = random.Random(42)
    img = Image.new("RGB", (800, 800))
    pixels = [(rng.randint(0, 255), rng.randint(0, 255), rng.randint(0, 255)) for _ in range(800 * 800)]
    img.putdata(pixels)
    photo_path = dirs["photos"] / "APC-BIG.jpg"
    img.save(photo_path, format="JPEG", quality=95)
    orig_size = photo_path.stat().st_size
    assert orig_size > WordReporter.EMBED_PHOTO_MAX_BYTES
    orig_mtime = photo_path.stat().st_mtime_ns

    # Plant a stale single report file that should be removed when splitting triggers
    stale_single = dirs["word"] / "APC_Membership_Report.docx"
    stale_single.write_bytes(b"stale")

    cfg = ExtractionConfig(
        job_name="Split Test",
        portal_url="https://apcregistration.com",
        login_url="https://apcregistration.com/admin/login",
        lgas=["CHARANCHI"],
        word_report_mode=WordReportMode.AGGREGATE,
    )
    job = ExtractionJob(
        job_id="JOB-SPLIT",
        config=cfg,
        status=JobStatus.COMPLETED,
        job_output_dir=str(dirs["root"]),
    )

    members = [
        MemberRecord(
            member_id=f"APC-{i:03d}",
            full_name=f"Member {i}",
            lga="CHARANCHI",
            ward="BANYE",
            polling_unit="PU A" if i <= 3 else "PU B",
            photo_filename="APC-BIG.jpg" if i == 1 else None,
            photo_relative_path="Photos/APC-BIG.jpg" if i == 1 else None,
            extraction_job_id="JOB-SPLIT",
        )
        for i in range(1, 6)
    ]

    reporter = WordReporter(max_members_per_doc=2)
    docs = reporter.generate(job, members, dirs["word"], dirs["root"])

    assert not stale_single.exists()
    assert len(docs) == 3  # PU A (3 -> 2 + 1), PU B (2 -> 2)
    assert sum(int(d["count"]) for d in docs) == 5
    assert Path(docs[0]["path"]).name == "CHARANCHI_BANYE_APC_Membership_Report_Part_1.docx"
    assert Path(docs[1]["path"]).name == "CHARANCHI_BANYE_APC_Membership_Report_Part_2.docx"
    assert Path(docs[2]["path"]).name == "CHARANCHI_BANYE_APC_Membership_Report_Part_3.docx"
    for d in docs:
        p = Path(d["path"])
        assert p.exists()
        assert Document(str(p)) is not None

    # Verify PU A parts both show true full PU total (3), and PU B shows (2)
    doc_part1_text = "\n".join(p.text for p in Document(docs[0]["path"]).paragraphs)
    doc_part2_text = "\n".join(p.text for p in Document(docs[1]["path"]).paragraphs)
    doc_part3_text = "\n".join(p.text for p in Document(docs[2]["path"]).paragraphs)
    assert "PU: PU A   |   Total Members: 3" in doc_part1_text
    assert "PU: PU A   |   Total Members: 3" in doc_part2_text
    assert "PU: PU B   |   Total Members: 2" in doc_part3_text

    # Verify original file on disk was NOT modified
    assert photo_path.stat().st_size == orig_size
    assert photo_path.stat().st_mtime_ns == orig_mtime

    # Verify embedded image inside first doc is significantly smaller than original
    first_doc_path = Path(docs[0]["path"])
    with zipfile.ZipFile(first_doc_path, "r") as zf:
        media_sizes = [zi.file_size for zi in zf.infolist() if zi.filename.startswith("word/media/")]
    assert len(media_sizes) == 1
    assert media_sizes[0] < orig_size


def test_generate_reports_ignore_quotas_exports_all_members(tmp_path: Path) -> None:
    from app.config.constants import OutputFormat
    from app.extraction.engine import ExtractionEngine
    from app.storage.database import DatabaseManager

    db = DatabaseManager(tmp_path / "test.db")
    exports_root = tmp_path / "exports"
    cfg = ExtractionConfig(
        job_name="Quota Override Test",
        portal_url="https://apcregistration.com",
        login_url="https://apcregistration.com/admin/login",
        lgas=["CHARANCHI"],
        output_formats=[OutputFormat.EXCEL],
        demographic_quotas=[{"age_group": "ANY", "males": 1, "females": 1}],
        members_per_polling_unit=2,
    )
    job = ExtractionJob(
        job_id="JOB-QUOTA-TEST",
        config=cfg,
        status=JobStatus.COMPLETED,
        job_output_dir=str(exports_root / "JOB-QUOTA-TEST"),
    )
    db.create_job(job)
    members = [
        MemberRecord(
            member_id=f"APC-Q-{i}",
            full_name=f"Member {i}",
            gender="Male" if i % 2 else "Female",
            lga="CHARANCHI",
            ward="DOKA",
            polling_unit="PU 1",
            extraction_job_id=job.job_id,
        )
        for i in range(1, 7)
    ]
    db.upsert_members_batch(job.job_id, members)

    import copy

    from app.storage.json_store import read_export_metadata

    engine = ExtractionEngine(db, exports_root)
    job_excel_dir = exports_root / job.job_id / "Excel"
    job_excel_dir.mkdir(parents=True, exist_ok=True)
    stale_xlsx = job_excel_dir / "OLD_APC_Membership_Report.xlsx"
    stale_xlsx.write_bytes(b"stale")

    # Default (quota-filtered): 2 members
    engine.generate_reports_for_job(job, formats=[OutputFormat.EXCEL], ignore_quotas=False)
    assert not stale_xlsx.exists()
    excel_path = job_excel_dir / "CHARANCHI_APC_Membership_Report.xlsx"
    assert excel_path.exists()
    wb_filtered = openpyxl.load_workbook(excel_path)
    assert wb_filtered["Summary"]["B12"].value == 2

    # Custom quota override: 4 members (without mutating job.config)
    custom_cfg = copy.deepcopy(job.config)
    custom_cfg.demographic_quotas = [{"age_group": "ANY", "males": 2, "females": 2}]
    custom_cfg.members_per_polling_unit = 4
    engine.generate_reports_for_job(
        job,
        formats=[OutputFormat.EXCEL],
        ignore_quotas=False,
        quota_config_override=custom_cfg,
        export_mode_meta={"mode": "CUSTOM_QUOTA", "signature": "CUSTOM:4"},
    )
    wb_custom = openpyxl.load_workbook(excel_path)
    assert wb_custom["Summary"]["B12"].value == 4
    assert job.config.members_per_polling_unit == 2  # Original job config untouched
    meta = read_export_metadata(exports_root / job.job_id)
    assert meta is not None
    assert meta["mode"] == "CUSTOM_QUOTA"
    assert meta["signature"] == "CUSTOM:4"
    assert meta["record_count"] == 4

    # Unfiltered: all 6 members, stale EXCEL history row replaced
    engine.generate_reports_for_job(job, formats=[OutputFormat.EXCEL], ignore_quotas=True)
    wb_unfiltered = openpyxl.load_workbook(excel_path)
    assert wb_unfiltered["Summary"]["B12"].value == 6
    excel_reports = [r for r in db.list_generated_reports(job.job_id) if r["report_type"] == "EXCEL"]
    assert len(excel_reports) == 1
    assert excel_reports[0]["record_count"] == 6
    meta_all = read_export_metadata(exports_root / job.job_id)
    assert meta_all is not None and meta_all["mode"] == "ALL" and meta_all["signature"] == "ALL"


def test_progress_callbacks_and_db_only_config(tmp_path: Path) -> None:
    from app.config.constants import OutputFormat
    from app.extraction.engine import ExtractionEngine
    from app.storage.database import DatabaseManager
    from app.storage.json_store import create_job_bundle_zip

    # DB-only config preserves explicit empty output_formats list
    raw_cfg = {
        "job_name": "MALUMFASHI",
        "portal_url": "https://apcregistration.com",
        "login_url": "https://apcregistration.com/admin/login",
        "state": "Katsina",
        "lgas": ["MALUFASHI"],
        "output_formats": [],
    }
    parsed_cfg = ExtractionConfig.from_dict(raw_cfg)
    assert parsed_cfg.output_formats == []

    # Verify on_progress emits non-decreasing percentages ending at 100
    db = DatabaseManager(tmp_path / "prog.db")
    exports_root = tmp_path / "exports"
    cfg = ExtractionConfig(
        job_name="Progress Test",
        portal_url="https://apcregistration.com",
        login_url="https://apcregistration.com/admin/login",
        lgas=["CHARANCHI"],
        output_formats=[OutputFormat.EXCEL, OutputFormat.WORD],
    )
    job = ExtractionJob(
        job_id="JOB-PROG",
        config=cfg,
        status=JobStatus.COMPLETED,
        job_output_dir=str(exports_root / "JOB-PROG"),
    )
    db.create_job(job)
    members = [
        MemberRecord(
            member_id=f"APC-P-{i}",
            full_name=f"Member {i}",
            gender="Male",
            lga="CHARANCHI",
            ward=f"WARD_{i % 2}",
            polling_unit=f"PU_{i % 2}",
            extraction_job_id=job.job_id,
        )
        for i in range(1, 5)
    ]
    db.upsert_members_batch(job.job_id, members)

    def _assert_progress(events: list[int]) -> None:
        assert len(events) >= 2
        assert events == sorted(events)
        assert events[-1] == 100
        assert all(0 <= p <= 100 for p in events)

    excel_events: list[int] = []
    ExcelReporter().generate(
        job,
        members,
        exports_root / "e_direct",
        on_progress=lambda p, _m: excel_events.append(p),
    )
    _assert_progress(excel_events)

    word_events: list[int] = []
    WordReporter(max_members_per_doc=2).generate(
        job,
        members,
        exports_root / "w_direct",
        exports_root,
        on_progress=lambda p, _m: word_events.append(p),
    )
    _assert_progress(word_events)

    hier_events: list[int] = []
    export_hierarchical_folders(
        job,
        members,
        exports_root / "h_direct",
        [OutputFormat.WORD],
        on_progress=lambda p, _m: hier_events.append(p),
    )
    _assert_progress(hier_events)

    engine_events: list[int] = []
    ExtractionEngine(db, exports_root).generate_reports_for_job(
        job,
        formats=[OutputFormat.EXCEL, OutputFormat.WORD],
        ignore_quotas=True,
        on_progress=lambda p, _m: engine_events.append(p),
    )
    _assert_progress(engine_events)

    zip_events: list[int] = []
    create_job_bundle_zip(
        exports_root / job.job_id,
        tmp_path / "prog.zip",
        on_progress=lambda p, _m: zip_events.append(p),
    )
    _assert_progress(zip_events)


def test_master_exporter_complete_excel_word_and_zip(tmp_path: Path) -> None:
    import zipfile

    from app.reporting.master_exporter import MasterExporter
    from app.storage.database import DatabaseManager

    db = DatabaseManager(tmp_path / "master.db")
    cfg = ExtractionConfig(
        job_name="Statewide Test",
        portal_url="https://apcregistration.com",
        login_url="https://apcregistration.com/admin/login",
        lgas=["KATSINA", "DAURA"],
    )
    db.create_job(ExtractionJob(job_id="JOB-M1", config=cfg, status=JobStatus.COMPLETED))
    db.upsert_members_batch(
        "JOB-M1",
        [
            MemberRecord(
                member_id="KT-1",
                full_name="Musa Bello",
                gender="Male",
                date_of_birth="1995-04-10",
                phone="08031111111",
                email="musa@example.com",
                bank="First Bank",
                account_name="Musa Bello",
                account_number="3012345678",
                inec_id="90F5B1234567890",
                lga="KATSINA",
                ward="WAKILIN GABAS I",
                polling_unit="PU 01",
                photo_filename="KT-1.jpg",
            ),
            MemberRecord(
                member_id="DR-1",
                full_name="Aisha Sani",
                gender="Female",
                date_of_birth="1985-08-20",
                phone="08032222222",
                lga="DAURA",
                ward="SARKIN YARA",
                polling_unit="PU 02",
            ),
        ],
    )
    db.save_lga_reconciliation("KATSINA", site_total=1, ward_totals={"WAKILIN GABAS I": 1})

    exporter = MasterExporter(db)
    dest_zip = tmp_path / "Katsina_Complete.zip"
    res = exporter.export_complete_bundle(dest_zip, tmp_path / "staging")

    assert res["total_members"] == 2
    assert res["total_lgas"] == 2
    assert res["with_email"] == 1
    assert res["with_account"] == 1
    assert dest_zip.exists()

    with zipfile.ZipFile(dest_zip, "r") as zf:
        names = sorted(zf.namelist())
    assert len(names) == 2
    assert any(n.endswith(".xlsx") for n in names)
    assert any(n.endswith(".docx") for n in names)

    wb = openpyxl.load_workbook(res["excel_path"])
    assert "Executive Summary" in wb.sheetnames
    assert "LGA Summary" in wb.sheetnames
    assert "LGA & Ward Summary" in wb.sheetnames
    assert "With Account & Email" in wb.sheetnames
    assert "KATSINA" in wb.sheetnames
    assert "DAURA" in wb.sheetnames

    doc = Document(str(res["word_path"]))
    assert len(doc.tables) >= 4
