"""Unit tests for external Excel/CSV member matching against APC SQLite database."""

from pathlib import Path

import openpyxl

from app.config.constants import JobStatus
from app.matching.matcher import (
    MemberMatcher,
    auto_detect_columns,
    normalize_account,
    normalize_name,
    normalize_phone,
)
from app.models.job import ExtractionConfig, ExtractionJob
from app.models.member import MemberRecord
from app.storage.database import DatabaseManager


def test_normalizers() -> None:
    assert normalize_phone("+234 806-405-7560") == "08064057560"
    assert normalize_phone("8064057560") == "08064057560"
    assert normalize_phone("08064057560") == "08064057560"
    assert normalize_phone("12345") == ""

    assert normalize_account("3172975149.0") == "3172975149"
    assert normalize_account("3172-975-149") == "3172975149"
    assert normalize_account("123") == ""

    assert normalize_name("  Sani Ja'e-Bello  ") == "SANI JA E BELLO"


def test_member_matcher_tiers_and_excel_export(tmp_path: Path) -> None:
    db = DatabaseManager(tmp_path / "match.db")
    cfg = ExtractionConfig(
        job_name="KANKIA",
        portal_url="https://apcregistration.com",
        login_url="https://apcregistration.com/admin/login",
        lgas=["KANKIA"],
    )
    db.create_job(ExtractionJob(job_id="JOB-1", config=cfg, status=JobStatus.COMPLETED))
    db.upsert_members_batch(
        "JOB-1",
        [
            MemberRecord(
                member_id="APC-K-001",
                full_name="MURTALA GAYE",
                gender="Male",
                date_of_birth="1988-05-14",
                phone="08064057560",
                alternate_phone="08091234567",
                email="murtala@example.com",
                occupation="Farmer",
                inec_id="90F5B999888777",
                account_number="3172975149",
                bank="FIRST BANK",
                lga="KANKIA",
                ward="GACHI",
                polling_unit="PU 01",
            ),
            MemberRecord(
                member_id="APC-K-002",
                full_name="IBRAHIM MUSA",
                phone="08030000002",
                lga="KANKIA",
                ward="GACHI",
                polling_unit="PU 02",
            ),
            MemberRecord(
                member_id="APC-K-003",
                full_name="MUHAMMAD DIKKO",
                phone="08030000003",
                lga="KANKIA",
                ward="GACHI",
                polling_unit="PU 03",
            ),
        ],
    )

    # Create sample uploaded Excel matching KANKIA.xlsx structure
    src_xlsx = tmp_path / "sample_kankia.xlsx"
    wb_in = openpyxl.Workbook()
    ws_in = wb_in.active
    ws_in.title = "KANKIA"
    ws_in.append(["S/N", "NAME", "LGA", "WARD", "PU", "PHONE NUMBER", "ACCOUNT NUMBER", "BANK NAME"])
    # 1. Account + Phone + Name match
    ws_in.append([1, "MURTALA GAYE", "KANKIA", "GACHI", "001", "+2348064057560", "3172975149", "FIRST BANK"])
    # 2. Exact Name (word order swapped, same ward, different phone)
    ws_in.append([2, "MUSA IBRAHIM", "KANKIA", "GACHI", "002", "09099999999", "9999999999", "OPAY"])
    # 3. Fuzzy / Close spelling match (same ward) -> Possible Matches (Review)
    ws_in.append([3, "MOHAMMED DIKKO", "KANKIA", "GACHI", "003", "09088888888", "8888888888", "OPAY"])
    # 4. Completely unmatched
    ws_in.append([4, "UNKNOWN PERSON XYZ", "KANKIA", "GACHI", "004", "07011111111", "1111111111", "ZENITH"])
    wb_in.save(str(src_xlsx))

    mapping = auto_detect_columns(["S/N", "NAME", "LGA", "WARD", "PU", "PHONE NUMBER", "ACCOUNT NUMBER", "BANK NAME"])
    assert mapping.name_col == "NAME"
    assert mapping.phone_col == "PHONE NUMBER"
    assert mapping.account_col == "ACCOUNT NUMBER"
    assert mapping.lga_col == "LGA"
    assert mapping.ward_col == "WARD"

    matcher = MemberMatcher(db)
    report = matcher.match_file(src_xlsx, sheet_name="KANKIA", scope_lga="KANKIA", include_fuzzy_names=True)

    assert report.total_uploaded == 4
    assert len(report.matched) == 2
    assert report.matched[0].matched_member.member_id == "APC-K-001"
    assert "Account" in report.matched[0].match_type and "Phone" in report.matched[0].match_type
    assert report.matched[1].matched_member.member_id == "APC-K-002"
    assert "Exact Name" in report.matched[1].match_type

    assert len(report.possible) == 1
    assert report.possible[0].matched_member.member_id == "APC-K-003"

    assert len(report.unmatched) == 1

    out_xlsx = tmp_path / "matched_out.xlsx"
    matcher.export_match_report_excel(report, out_xlsx)
    assert out_xlsx.exists()
    wb_out = openpyxl.load_workbook(out_xlsx)
    assert wb_out.sheetnames == [
        "Summary",
        "Matched Members",
        "Possible Matches (Review)",
        "Unmatched Members",
    ]
    ws_m = wb_out["Matched Members"]
    m_headers = [ws_m.cell(row=1, column=c).value for c in range(1, ws_m.max_column + 1)]
    for col_name in ("APC Date of Birth", "APC Alternate Phone", "APC Email", "APC Occupation", "APC Gender", "APC INEC ID"):
        assert col_name in m_headers
    row2 = {m_headers[c - 1]: ws_m.cell(row=2, column=c).value for c in range(1, len(m_headers) + 1)}
    assert row2["APC Date of Birth"] == "1988-05-14"
    assert row2["APC Alternate Phone"] == "08091234567"
    assert row2["APC Email"] == "murtala@example.com"
    assert row2["APC Occupation"] == "Farmer"


def test_multi_file_matching_and_match_history(tmp_path: Path) -> None:
    db = DatabaseManager(tmp_path / "multi.db")
    cfg = ExtractionConfig(
        job_name="Multi",
        portal_url="https://apcregistration.com",
        login_url="https://apcregistration.com/admin/login",
        lgas=["KANKIA", "DAURA"],
    )
    db.create_job(ExtractionJob(job_id="JOB-M", config=cfg, status=JobStatus.COMPLETED))
    db.upsert_members_batch(
        "JOB-M",
        [
            MemberRecord(member_id="APC-K1", full_name="SANI BELLO", phone="08031110001", lga="KANKIA", ward="GACHI"),
            MemberRecord(member_id="APC-D1", full_name="FATIMA UMAR", phone="08032220002", lga="DAURA", ward="SARKIN YARA"),
        ],
    )

    f1 = tmp_path / "KANKIA.xlsx"
    wb1 = openpyxl.Workbook()
    ws1 = wb1.active
    ws1.append(["NAME", "LGA", "WARD", "PHONE NUMBER"])
    ws1.append(["SANI BELLO", "KANKIA", "GACHI", "08031110001"])
    wb1.save(str(f1))

    f2 = tmp_path / "DAURA.xlsx"
    wb2 = openpyxl.Workbook()
    ws2 = wb2.active
    ws2.append(["NAME", "LGA", "WARD", "PHONE NUMBER"])
    ws2.append(["FATIMA UMAR", "DAURA", "SARKIN YARA", "08032220002"])
    ws2.append(["NO MATCH PERSON", "DAURA", "SARKIN YARA", "08090000000"])
    wb2.save(str(f2))

    matcher = MemberMatcher(db)
    rep = matcher.match_multiple_files([f1, f2])
    assert rep.total_uploaded == 3
    assert len(rep.matched) == 2
    assert len(rep.unmatched) == 1
    assert len(rep.file_summary) == 2
    assert rep.source_headers[0] == "Source File"

    out_path = tmp_path / "multi_report.xlsx"
    matcher.export_match_report_excel(rep, out_path)
    assert out_path.exists()

    entry_id = db.record_match_history(
        source_files=["KANKIA.xlsx", "DAURA.xlsx"],
        scope_lga=rep.scope_lga,
        total_uploaded=rep.total_uploaded,
        matched_count=len(rep.matched),
        possible_count=len(rep.possible),
        unmatched_count=len(rep.unmatched),
        report_path=str(out_path),
    )
    hist = db.list_match_history()
    assert len(hist) == 1
    assert hist[0]["id"] == entry_id
    assert hist[0]["file_count"] == 2
    assert hist[0]["matched_count"] == 2

    db.delete_match_history(entry_id)
    assert db.list_match_history() == []


def test_lga_formatter_two_sheets_and_max_14_per_pu(tmp_path: Path) -> None:
    from app.matching.lga_formatter import (
        FORMATTED_HEADERS,
        discover_matched_lga_files,
        export_formatted_lga_workbook,
    )

    src_dir = tmp_path / "DATA MATCHING"
    src_dir.mkdir()
    matched_xlsx = src_dir / "BATAGARAWA_APC_Matched_Report.xlsx"

    wb = openpyxl.Workbook()
    ws_m = wb.active
    ws_m.title = "Matched Members"
    headers = [
        "S/N", "NAME", "LGA", "WARD", "PU", "PHONE NUMBER", "ACCOUNT NUMBER", "BANK NAME",
        "APC Member ID", "APC Gender", "APC Date of Birth", "APC Email", "APC INEC ID", "APC Polling Unit",
    ]
    ws_m.append(headers)
    # 12 confirmed in PU 001 + 2 confirmed in PU 002
    for i in range(1, 13):
        ws_m.append([
            i, f"CONFIRMED {i}", "BATAGARAWA", "AJIWA", "001", f"0803000{i:04d}", f"300000{i:04d}", "FIRST BANK",
            f"APC-{i:04d}", "Male", "1990-01-01", f"user{i}@example.com" if i == 1 else "", f"INEC-{i}", "PU ONE",
        ])
    for i in range(13, 15):
        ws_m.append([
            i, f"CONFIRMED {i}", "BATAGARAWA", "AJIWA", "002", f"0803000{i:04d}", f"300000{i:04d}", "OPAY",
            f"APC-{i:04d}", "Female", "1992-02-02", "", f"INEC-{i}", "PU TWO",
        ])

    ws_p = wb.create_sheet(title="Possible Matches (Review)")
    ws_p.append(headers)
    # 5 possible in PU 001 -> total in PU 001 = 17, so Max 14 Per PU must keep 12 confirmed + 2 possible = 14
    for i in range(15, 20):
        ws_p.append([
            i, f"POSSIBLE {i}", "BATAGARAWA", "AJIWA", "001", f"0804000{i:04d}", f"400000{i:04d}", "UBA",
            f"APC-{i:04d}", "Male", "1995-05-05", "", f"INEC-{i}", "PU ONE",
        ])
    wb.save(str(matched_xlsx))

    discovered = discover_matched_lga_files([src_dir])
    assert "BATAGARAWA" in discovered

    out_xlsx = tmp_path / "BATAGARAWA_Formatted.xlsx"
    res = export_formatted_lga_workbook("BATAGARAWA", discovered["BATAGARAWA"], out_xlsx, max_per_pu=14)
    assert res["complete_count"] == 19
    assert res["capped_count"] == 16  # 14 from PU 001 + 2 from PU 002
    assert res["emails_count"] == 1

    wb_out = openpyxl.load_workbook(out_xlsx)
    assert wb_out.sheetnames == ["Complete Matches", "Max 14 Per PU"]
    s1 = wb_out["Complete Matches"]
    s2 = wb_out["Max 14 Per PU"]
    assert [s1.cell(1, c).value for c in range(1, 15)] == FORMATTED_HEADERS
    assert [s2.cell(1, c).value for c in range(1, 15)] == FORMATTED_HEADERS
    assert s1.max_row == 20  # header + 19 rows
    assert s2.max_row == 17  # header + 16 rows
    assert s1.cell(2, 14).value == "user1@example.com"
