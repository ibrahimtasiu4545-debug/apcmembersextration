"""Master statewide exporter generating a complete single Excel + Word summary & data bundle.

Consolidates all extracted members across all jobs (deduplicated by Member ID) with:
- Executive Summary & Field Completeness (Account Number, Email, Phone, INEC ID, Photos, DOB, etc.)
- Gender, Age Group, and Payment Status breakdowns
- Per-LGA Summary with Site Parity, Duplicates, Errors, Emails, Account Numbers, Phones, Photos
- Per-LGA & Ward Summary
- Duplicates Audit & Filtered Account/Email Sheet
- Full per-LGA member sheets (using openpyxl write_only mode for 300k+ row scalability)
"""

from __future__ import annotations

import re
import zipfile
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Callable, Optional

import openpyxl
from docx import Document
from docx.enum.section import WD_ORIENT
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor
from openpyxl.cell import WriteOnlyCell
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

from app.config.constants import ALL_SELECTABLE_FIELDS, EXCEL_MAX_ROWS_PER_SHEET, FIELD_LABELS, TARGET_STATE
from app.extraction.quota_filter import compute_age
from app.models.member import MemberRecord, utc_now_iso
from app.storage.database import DatabaseManager


def _age_bucket(age_years: Optional[int]) -> str:
    if age_years is None:
        return "Unspecified"
    if age_years <= 35:
        return "18-35"
    if age_years <= 49:
        return "36-49"
    return "50+"


def _has_val(v: Optional[str]) -> bool:
    if v is None:
        return False
    s = str(v).strip()
    return bool(s) and s.lower() not in ("n/a", "none", "null", "-", "—")


def _safe_sheet_title(raw_title: str, used: set[str]) -> str:
    cleaned = re.sub(r"[\[\]\:\*\?/\\]+", "-", raw_title).strip() or "Sheet"
    cand = cleaned[:31]
    idx = 2
    while cand.lower() in {u.lower() for u in used}:
        suf = f"_{idx}"
        cand = f"{cleaned[: 31 - len(suf)]}{suf}"
        idx += 1
    used.add(cand)
    return cand


def _pct(part: int, total: int) -> str:
    if total <= 0:
        return "0.0%"
    return f"{(part / total) * 100.0:.1f}%"


def _set_docx_cell_shading(cell, hex_color: str) -> None:
    shading = OxmlElement("w:shd")
    shading.set(qn("w:fill"), hex_color)
    cell._tc.get_or_add_tcPr().append(shading)


def _set_docx_table_borders(table, color: str = "CBD5E1", sz: str = "4") -> None:
    tbl_pr = table._tbl.tblPr
    borders = OxmlElement("w:tblBorders")
    for border_name in ("top", "left", "bottom", "right", "insideH", "insideV"):
        el = OxmlElement(f"w:{border_name}")
        el.set(qn("w:val"), "single")
        el.set(qn("w:sz"), sz)
        el.set(qn("w:space"), "0")
        el.set(qn("w:color"), color)
        borders.append(el)
    tbl_pr.append(borders)


class MasterExporter:
    """Builds complete consolidated Excel workbook, Word summary report, and combined ZIP."""

    HEADER_FILL = PatternFill(start_color="0B5D3B", end_color="0B5D3B", fill_type="solid")
    SUBHEADER_FILL = PatternFill(start_color="E8F3EE", end_color="E8F3EE", fill_type="solid")
    TOTAL_FILL = PatternFill(start_color="DCFCE7", end_color="DCFCE7", fill_type="solid")
    HEADER_FONT = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
    TITLE_FONT = Font(name="Calibri", size=14, bold=True, color="0B5D3B")
    SECTION_FONT = Font(name="Calibri", size=11, bold=True, color="0B5D3B")
    BOLD_FONT = Font(name="Calibri", size=10, bold=True, color="111827")
    BODY_FONT = Font(name="Calibri", size=10, color="1F2937")
    THIN_BORDER = Border(
        left=Side(style="thin", color="D1D5DB"),
        right=Side(style="thin", color="D1D5DB"),
        top=Side(style="thin", color="D1D5DB"),
        bottom=Side(style="thin", color="D1D5DB"),
    )

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db

    def compute_analytics(self, members: list[MemberRecord]) -> dict[str, Any]:
        """Compute complete statewide, per-LGA, and per-Ward statistics."""
        reconciliations = self.db.get_all_lga_reconciliations()
        dup_counts_lw = self.db.get_duplicate_counts_by_lga_ward()
        dup_records = self.db.get_duplicate_records(limit=2000)
        coverage_list = self.db.get_lga_coverage_summary()
        coverage_by_lga = {x["lga"].strip().upper(): x for x in coverage_list}

        total_members = len(members)
        gender_counts: Counter[str] = Counter()
        age_counts: Counter[str] = Counter()
        payment_counts: Counter[str] = Counter()

        with_phone = 0
        with_alt_phone = 0
        with_email = 0
        with_account = 0
        with_bank = 0
        with_inec = 0
        with_photo = 0
        with_dob = 0
        with_address = 0
        with_occupation = 0

        by_lga: dict[str, list[MemberRecord]] = defaultdict(list)
        by_lga_ward: dict[tuple[str, str], list[MemberRecord]] = defaultdict(list)

        for m in members:
            lga_label = (m.lga or "Unspecified").strip() or "Unspecified"
            ward_label = (m.ward or "Unspecified").strip() or "Unspecified"
            by_lga[lga_label.upper()].append(m)
            by_lga_ward[(lga_label.upper(), ward_label.upper())].append(m)

            g = (m.gender or "").strip().lower()
            if g.startswith("m"):
                gender_counts["Male"] += 1
            elif g.startswith("f"):
                gender_counts["Female"] += 1
            else:
                gender_counts["Unspecified"] += 1

            age_yrs = compute_age(m.date_of_birth)
            bucket = _age_bucket(age_yrs)
            age_counts[bucket] += 1

            pay = (m.payment_status or "").strip() or "Unspecified"
            payment_counts[pay] += 1

            if _has_val(m.phone):
                with_phone += 1
            if _has_val(m.alternate_phone):
                with_alt_phone += 1
            if _has_val(m.email):
                with_email += 1
            if _has_val(m.account_number):
                with_account += 1
            if _has_val(m.bank):
                with_bank += 1
            if _has_val(m.inec_id):
                with_inec += 1
            if _has_val(m.photo_filename) or _has_val(m.photo_relative_path):
                with_photo += 1
            if _has_val(m.date_of_birth):
                with_dob += 1
            if _has_val(m.address):
                with_address += 1
            if _has_val(m.occupation):
                with_occupation += 1

        def _summarize_group(recs: list[MemberRecord]) -> dict[str, int]:
            males = sum(1 for r in recs if (r.gender or "").strip().lower().startswith("m"))
            females = sum(1 for r in recs if (r.gender or "").strip().lower().startswith("f"))
            return {
                "extracted": len(recs),
                "wards": len({(r.ward or "").strip().upper() for r in recs if _has_val(r.ward)}),
                "polling_units": len(
                    {(r.polling_unit or "").strip().upper() for r in recs if _has_val(r.polling_unit)}
                ),
                "male": males,
                "female": females,
                "with_phone": sum(1 for r in recs if _has_val(r.phone)),
                "with_email": sum(1 for r in recs if _has_val(r.email)),
                "with_account": sum(1 for r in recs if _has_val(r.account_number)),
                "with_bank": sum(1 for r in recs if _has_val(r.bank)),
                "with_inec": sum(1 for r in recs if _has_val(r.inec_id)),
                "with_photo": sum(
                    1 for r in recs if _has_val(r.photo_filename) or _has_val(r.photo_relative_path)
                ),
            }

        lga_rows: list[dict[str, Any]] = []
        for lga_key in sorted(by_lga.keys()):
            recs = by_lga[lga_key]
            g = _summarize_group(recs)
            cov = coverage_by_lga.get(lga_key, {})
            rec_obj = reconciliations.get(lga_key)
            site_total = rec_obj.site_total if rec_obj else cov.get("site_total")
            dups = int(cov.get("duplicates", 0) or 0)
            errs = int(cov.get("unresolved_errors", 0) or 0)
            missing = max(0, site_total - g["extracted"]) if site_total is not None else None
            if site_total is not None and g["extracted"] >= site_total and errs == 0:
                status = "EXACT MATCH"
            elif errs > 0:
                status = "HAS ERRORS"
            elif site_total is not None and g["extracted"] < site_total:
                status = "MISSING RECORDS"
            else:
                status = cov.get("status", "EXTRACTED")
            lga_rows.append(
                {
                    "lga": lga_key,
                    **g,
                    "site_total": site_total,
                    "duplicates": dups,
                    "missing": missing,
                    "errors": errs,
                    "status": status,
                }
            )

        ward_rows: list[dict[str, Any]] = []
        for (lga_key, ward_key) in sorted(by_lga_ward.keys()):
            recs = by_lga_ward[(lga_key, ward_key)]
            g = _summarize_group(recs)
            rec_obj = reconciliations.get(lga_key)
            site_w_tot: Optional[int] = None
            if rec_obj and rec_obj.ward_totals:
                for wn, wt in rec_obj.ward_totals.items():
                    if wn.strip().upper() == ward_key:
                        site_w_tot = int(wt)
                        break
            dups = dup_counts_lw.get((lga_key, ward_key), 0)
            missing = max(0, site_w_tot - g["extracted"]) if site_w_tot is not None else None
            if site_w_tot is not None:
                status = "EXACT MATCH" if g["extracted"] >= site_w_tot else "MISSING RECORDS"
            else:
                status = "Not Verified"
            ward_rows.append(
                {
                    "lga": lga_key,
                    "ward": ward_key,
                    **g,
                    "site_total": site_w_tot,
                    "duplicates": dups,
                    "missing": missing,
                    "status": status,
                }
            )

        total_site_known = [r["site_total"] for r in lga_rows if r["site_total"] is not None]
        total_dups = sum(r["duplicates"] for r in lga_rows)
        total_errors = sum(r["errors"] for r in lga_rows)

        return {
            "generated_at": utc_now_iso(),
            "state": TARGET_STATE,
            "total_members": total_members,
            "total_lgas": len(lga_rows),
            "total_wards": len(ward_rows),
            "total_polling_units": sum(r["polling_units"] for r in lga_rows),
            "total_site_verified_sum": sum(total_site_known) if total_site_known else None,
            "verified_lga_count": len(total_site_known),
            "total_duplicates": total_dups,
            "total_errors": total_errors,
            "with_phone": with_phone,
            "with_alt_phone": with_alt_phone,
            "with_email": with_email,
            "with_account": with_account,
            "with_bank": with_bank,
            "with_inec": with_inec,
            "with_photo": with_photo,
            "with_dob": with_dob,
            "with_address": with_address,
            "with_occupation": with_occupation,
            "gender_counts": dict(gender_counts),
            "age_counts": dict(age_counts),
            "payment_counts": dict(payment_counts),
            "lga_rows": lga_rows,
            "ward_rows": ward_rows,
            "dup_records": dup_records,
            "by_lga": by_lga,
        }

    def _wo_cell(self, ws, value: Any, font=None, fill=None, border=None, align=None):
        c = WriteOnlyCell(ws, value=value)
        if font:
            c.font = font
        if fill:
            c.fill = fill
        if border:
            c.border = border
        if align:
            c.alignment = align
        return c

    def generate_master_excel(
        self,
        output_path: Path,
        members: Optional[list[MemberRecord]] = None,
        analytics: Optional[dict[str, Any]] = None,
        on_progress: Optional[Callable[[int, str], None]] = None,
    ) -> Path:
        """Generate a single consolidated Excel workbook with Executive, LGA, Ward, Account/Email, and per-LGA data sheets."""
        if on_progress:
            on_progress(5, "Loading deduplicated members across all LGAs...")
        if members is None:
            members = self.db.get_all_unique_members()
        if analytics is None:
            analytics = self.compute_analytics(members)

        output_path.parent.mkdir(parents=True, exist_ok=True)
        wb = openpyxl.Workbook(write_only=True)
        used_titles: set[str] = set()

        # 1. Executive Summary Sheet
        if on_progress:
            on_progress(12, "Building Executive Summary sheet...")
        ws_exec = wb.create_sheet(title=_safe_sheet_title("Executive Summary", used_titles))
        ws_exec.column_dimensions["A"].width = 36
        ws_exec.column_dimensions["B"].width = 24
        ws_exec.column_dimensions["C"].width = 16
        ws_exec.column_dimensions["D"].width = 34

        ws_exec.append([self._wo_cell(ws_exec, f"APC {TARGET_STATE.upper()} STATE — COMPLETE MEMBERSHIP EXECUTIVE SUMMARY", self.TITLE_FONT)])
        ws_exec.append([self._wo_cell(ws_exec, f"Generated At: {analytics['generated_at']}", self.BODY_FONT)])
        ws_exec.append([])

        total_m = analytics["total_members"]
        ws_exec.append([
            self._wo_cell(ws_exec, "Metric", self.HEADER_FONT, self.HEADER_FILL),
            self._wo_cell(ws_exec, "Count / Value", self.HEADER_FONT, self.HEADER_FILL),
            self._wo_cell(ws_exec, "Share (%)", self.HEADER_FONT, self.HEADER_FILL),
            self._wo_cell(ws_exec, "Notes", self.HEADER_FONT, self.HEADER_FILL),
        ])
        exec_rows = [
            ("Total Unique Members Extracted", total_m, "100.0%" if total_m else "0.0%", "Deduplicated across all jobs"),
            ("LGAs Covered", f"{analytics['total_lgas']} / 34", _pct(analytics["total_lgas"], 34), "Katsina State LGAs"),
            ("Wards Covered", analytics["total_wards"], "—", "Distinct wards with extracted members"),
            ("Polling Units Covered", analytics["total_polling_units"], "—", "Distinct polling units"),
            (
                "Site Total (Verified LGAs)",
                analytics["total_site_verified_sum"] if analytics["total_site_verified_sum"] is not None else "Not Verified",
                "—",
                f"{analytics['verified_lga_count']} of {analytics['total_lgas']} LGAs verified against site",
            ),
            ("Duplicates Detected", analytics["total_duplicates"], "—", "Duplicate Member IDs encountered"),
            ("Unresolved Errors", analytics["total_errors"], "—", "Pending resolution"),
        ]
        for label, val, pct_s, note in exec_rows:
            ws_exec.append([
                self._wo_cell(ws_exec, label, self.BOLD_FONT, self.SUBHEADER_FILL, self.THIN_BORDER),
                self._wo_cell(ws_exec, val, self.BODY_FONT, None, self.THIN_BORDER),
                self._wo_cell(ws_exec, pct_s, self.BODY_FONT, None, self.THIN_BORDER),
                self._wo_cell(ws_exec, note, self.BODY_FONT, None, self.THIN_BORDER),
            ])

        ws_exec.append([])
        ws_exec.append([self._wo_cell(ws_exec, "DATA COMPLETENESS (CONTACT, FINANCIAL & PROFILE FIELDS)", self.SECTION_FONT)])
        ws_exec.append([
            self._wo_cell(ws_exec, "Field / Attribute", self.HEADER_FONT, self.HEADER_FILL),
            self._wo_cell(ws_exec, "Members With Value", self.HEADER_FONT, self.HEADER_FILL),
            self._wo_cell(ws_exec, "Coverage (%)", self.HEADER_FONT, self.HEADER_FILL),
            self._wo_cell(ws_exec, "Missing Count", self.HEADER_FONT, self.HEADER_FILL),
        ])
        completeness_rows = [
            ("Phone Number", analytics["with_phone"]),
            ("Alternate Phone", analytics["with_alt_phone"]),
            ("Email Address", analytics["with_email"]),
            ("Account Number", analytics["with_account"]),
            ("Bank Name", analytics["with_bank"]),
            ("INEC / Voter ID", analytics["with_inec"]),
            ("Passport Photograph", analytics["with_photo"]),
            ("Date of Birth", analytics["with_dob"]),
            ("Residential Address", analytics["with_address"]),
            ("Occupation", analytics["with_occupation"]),
        ]
        for label, cnt in completeness_rows:
            ws_exec.append([
                self._wo_cell(ws_exec, label, self.BOLD_FONT, self.SUBHEADER_FILL, self.THIN_BORDER),
                self._wo_cell(ws_exec, cnt, self.BODY_FONT, None, self.THIN_BORDER),
                self._wo_cell(ws_exec, _pct(cnt, total_m), self.BODY_FONT, None, self.THIN_BORDER),
                self._wo_cell(ws_exec, max(0, total_m - cnt), self.BODY_FONT, None, self.THIN_BORDER),
            ])

        ws_exec.append([])
        ws_exec.append([self._wo_cell(ws_exec, "DEMOGRAPHICS & PAYMENT STATUS BREAKDOWN", self.SECTION_FONT)])
        ws_exec.append([
            self._wo_cell(ws_exec, "Category", self.HEADER_FONT, self.HEADER_FILL),
            self._wo_cell(ws_exec, "Group", self.HEADER_FONT, self.HEADER_FILL),
            self._wo_cell(ws_exec, "Members", self.HEADER_FONT, self.HEADER_FILL),
            self._wo_cell(ws_exec, "Share (%)", self.HEADER_FONT, self.HEADER_FILL),
        ])
        for g_key in ("Male", "Female", "Unspecified"):
            cnt = analytics["gender_counts"].get(g_key, 0)
            ws_exec.append([
                self._wo_cell(ws_exec, "Gender", self.BOLD_FONT, None, self.THIN_BORDER),
                self._wo_cell(ws_exec, g_key, self.BODY_FONT, None, self.THIN_BORDER),
                self._wo_cell(ws_exec, cnt, self.BODY_FONT, None, self.THIN_BORDER),
                self._wo_cell(ws_exec, _pct(cnt, total_m), self.BODY_FONT, None, self.THIN_BORDER),
            ])
        for a_key in ("18-35", "36-49", "50+", "Unspecified"):
            cnt = analytics["age_counts"].get(a_key, 0)
            ws_exec.append([
                self._wo_cell(ws_exec, "Age Group", self.BOLD_FONT, None, self.THIN_BORDER),
                self._wo_cell(ws_exec, a_key, self.BODY_FONT, None, self.THIN_BORDER),
                self._wo_cell(ws_exec, cnt, self.BODY_FONT, None, self.THIN_BORDER),
                self._wo_cell(ws_exec, _pct(cnt, total_m), self.BODY_FONT, None, self.THIN_BORDER),
            ])
        for p_key, cnt in sorted(analytics["payment_counts"].items(), key=lambda kv: -kv[1]):
            ws_exec.append([
                self._wo_cell(ws_exec, "Payment Status", self.BOLD_FONT, None, self.THIN_BORDER),
                self._wo_cell(ws_exec, p_key, self.BODY_FONT, None, self.THIN_BORDER),
                self._wo_cell(ws_exec, cnt, self.BODY_FONT, None, self.THIN_BORDER),
                self._wo_cell(ws_exec, _pct(cnt, total_m), self.BODY_FONT, None, self.THIN_BORDER),
            ])

        # 2. LGA Summary Sheet
        if on_progress:
            on_progress(18, "Building LGA Summary sheet...")
        ws_lga = wb.create_sheet(title=_safe_sheet_title("LGA Summary", used_titles))
        lga_headers = [
            "LGA",
            "Wards",
            "Polling Units",
            "Site Total",
            "Extracted",
            "Duplicates",
            "Missing",
            "Errors",
            "Match Status",
            "Male",
            "Female",
            "With Phone",
            "With Email",
            "With Account No.",
            "With INEC ID",
            "With Photo",
        ]
        ws_lga.append([self._wo_cell(ws_lga, h, self.HEADER_FONT, self.HEADER_FILL) for h in lga_headers])
        for r in analytics["lga_rows"]:
            ws_lga.append([
                self._wo_cell(ws_lga, r["lga"], self.BOLD_FONT, None, self.THIN_BORDER),
                self._wo_cell(ws_lga, r["wards"], self.BODY_FONT, None, self.THIN_BORDER),
                self._wo_cell(ws_lga, r["polling_units"], self.BODY_FONT, None, self.THIN_BORDER),
                self._wo_cell(ws_lga, r["site_total"] if r["site_total"] is not None else "—", self.BODY_FONT, None, self.THIN_BORDER),
                self._wo_cell(ws_lga, r["extracted"], self.BODY_FONT, None, self.THIN_BORDER),
                self._wo_cell(ws_lga, r["duplicates"], self.BODY_FONT, None, self.THIN_BORDER),
                self._wo_cell(ws_lga, r["missing"] if r["missing"] is not None else "—", self.BODY_FONT, None, self.THIN_BORDER),
                self._wo_cell(ws_lga, r["errors"], self.BODY_FONT, None, self.THIN_BORDER),
                self._wo_cell(ws_lga, r["status"], self.BODY_FONT, None, self.THIN_BORDER),
                self._wo_cell(ws_lga, r["male"], self.BODY_FONT, None, self.THIN_BORDER),
                self._wo_cell(ws_lga, r["female"], self.BODY_FONT, None, self.THIN_BORDER),
                self._wo_cell(ws_lga, r["with_phone"], self.BODY_FONT, None, self.THIN_BORDER),
                self._wo_cell(ws_lga, r["with_email"], self.BODY_FONT, None, self.THIN_BORDER),
                self._wo_cell(ws_lga, r["with_account"], self.BODY_FONT, None, self.THIN_BORDER),
                self._wo_cell(ws_lga, r["with_inec"], self.BODY_FONT, None, self.THIN_BORDER),
                self._wo_cell(ws_lga, r["with_photo"], self.BODY_FONT, None, self.THIN_BORDER),
            ])
        # Grand Total row
        ws_lga.append([
            self._wo_cell(ws_lga, "GRAND TOTAL", self.BOLD_FONT, self.TOTAL_FILL, self.THIN_BORDER),
            self._wo_cell(ws_lga, sum(r["wards"] for r in analytics["lga_rows"]), self.BOLD_FONT, self.TOTAL_FILL, self.THIN_BORDER),
            self._wo_cell(ws_lga, sum(r["polling_units"] for r in analytics["lga_rows"]), self.BOLD_FONT, self.TOTAL_FILL, self.THIN_BORDER),
            self._wo_cell(ws_lga, analytics["total_site_verified_sum"] if analytics["total_site_verified_sum"] is not None else "—", self.BOLD_FONT, self.TOTAL_FILL, self.THIN_BORDER),
            self._wo_cell(ws_lga, total_m, self.BOLD_FONT, self.TOTAL_FILL, self.THIN_BORDER),
            self._wo_cell(ws_lga, analytics["total_duplicates"], self.BOLD_FONT, self.TOTAL_FILL, self.THIN_BORDER),
            self._wo_cell(ws_lga, sum(r["missing"] for r in analytics["lga_rows"] if r["missing"] is not None) if analytics["verified_lga_count"] else "—", self.BOLD_FONT, self.TOTAL_FILL, self.THIN_BORDER),
            self._wo_cell(ws_lga, analytics["total_errors"], self.BOLD_FONT, self.TOTAL_FILL, self.THIN_BORDER),
            self._wo_cell(ws_lga, f"{analytics['total_lgas']} LGAs", self.BOLD_FONT, self.TOTAL_FILL, self.THIN_BORDER),
            self._wo_cell(ws_lga, sum(r["male"] for r in analytics["lga_rows"]), self.BOLD_FONT, self.TOTAL_FILL, self.THIN_BORDER),
            self._wo_cell(ws_lga, sum(r["female"] for r in analytics["lga_rows"]), self.BOLD_FONT, self.TOTAL_FILL, self.THIN_BORDER),
            self._wo_cell(ws_lga, analytics["with_phone"], self.BOLD_FONT, self.TOTAL_FILL, self.THIN_BORDER),
            self._wo_cell(ws_lga, analytics["with_email"], self.BOLD_FONT, self.TOTAL_FILL, self.THIN_BORDER),
            self._wo_cell(ws_lga, analytics["with_account"], self.BOLD_FONT, self.TOTAL_FILL, self.THIN_BORDER),
            self._wo_cell(ws_lga, analytics["with_inec"], self.BOLD_FONT, self.TOTAL_FILL, self.THIN_BORDER),
            self._wo_cell(ws_lga, analytics["with_photo"], self.BOLD_FONT, self.TOTAL_FILL, self.THIN_BORDER),
        ])

        # 3. LGA & Ward Summary Sheet
        if on_progress:
            on_progress(24, "Building LGA & Ward Summary sheet...")
        ws_ward = wb.create_sheet(title=_safe_sheet_title("LGA & Ward Summary", used_titles))
        ward_headers = [
            "LGA",
            "Ward",
            "Polling Units",
            "Site Total",
            "Extracted",
            "Duplicates",
            "Missing",
            "Match Status",
            "Male",
            "Female",
            "With Phone",
            "With Email",
            "With Account No.",
            "With INEC ID",
            "With Photo",
        ]
        ws_ward.append([self._wo_cell(ws_ward, h, self.HEADER_FONT, self.HEADER_FILL) for h in ward_headers])
        for r in analytics["ward_rows"]:
            ws_ward.append([
                r["lga"],
                r["ward"],
                r["polling_units"],
                r["site_total"] if r["site_total"] is not None else "—",
                r["extracted"],
                r["duplicates"],
                r["missing"] if r["missing"] is not None else "—",
                r["status"],
                r["male"],
                r["female"],
                r["with_phone"],
                r["with_email"],
                r["with_account"],
                r["with_inec"],
                r["with_photo"],
            ])

        # 4. Duplicates Summary Sheet (if any duplicates exist)
        if analytics["total_duplicates"] > 0 or analytics["dup_records"]:
            ws_dup = wb.create_sheet(title=_safe_sheet_title("Duplicates Summary", used_titles))
            ws_dup.append([self._wo_cell(ws_dup, f"DUPLICATES SUMMARY ({analytics['total_duplicates']:,} Total Duplicate Occurrences)", self.TITLE_FONT)])
            ws_dup.append([])
            # Section A: Per-LGA & Ward Duplicate Breakdown (from checkpoints + duplicate_records)
            ws_dup.append([
                self._wo_cell(ws_dup, h, self.HEADER_FONT, self.HEADER_FILL)
                for h in ("LGA", "Ward", "Duplicates Detected")
            ])
            dup_lw = self.db.get_duplicate_counts_by_lga_ward()
            for (lga_k, ward_k), d_cnt in sorted(dup_lw.items()):
                if d_cnt > 0:
                    ws_dup.append([lga_k or "—", ward_k or "—", d_cnt])
            # Section B: Individual Duplicate Member IDs (when recorded)
            if analytics["dup_records"]:
                ws_dup.append([])
                ws_dup.append([self._wo_cell(ws_dup, "RECORDED DUPLICATE MEMBER IDs", self.SECTION_FONT)])
                ws_dup.append([
                    self._wo_cell(ws_dup, h, self.HEADER_FONT, self.HEADER_FILL)
                    for h in ("Job ID", "Member ID", "LGA", "Ward", "Page", "Occurrences", "Detected At")
                ])
                for d in analytics["dup_records"]:
                    ws_dup.append([
                        d.job_id,
                        d.member_id,
                        d.lga or "—",
                        d.ward or "—",
                        d.page_number,
                        d.occurrence_count,
                        d.detected_at,
                    ])

        # 5. Members With Account Number or Email Sheet
        if on_progress:
            on_progress(30, "Building Members With Account & Email sheet...")
        ws_acct = wb.create_sheet(title=_safe_sheet_title("With Account & Email", used_titles))
        acct_headers = [
            "Member ID",
            "Full Name",
            "Gender",
            "Phone",
            "Email",
            "Bank",
            "Account Name",
            "Account Number",
            "LGA",
            "Ward",
            "Polling Unit",
            "INEC ID",
        ]
        ws_acct.append([self._wo_cell(ws_acct, h, self.HEADER_FONT, self.HEADER_FILL) for h in acct_headers])
        acct_count = 0
        for m in members:
            if _has_val(m.account_number) or _has_val(m.email):
                acct_count += 1
                ws_acct.append([
                    m.member_id,
                    m.full_name or " ".join(filter(None, [m.first_name, m.middle_name, m.last_name])),
                    m.gender or "",
                    m.phone or "",
                    m.email or "",
                    m.bank or "",
                    m.account_name or "",
                    m.account_number or "",
                    m.lga or "",
                    m.ward or "",
                    m.polling_unit or "",
                    m.inec_id or "",
                ])
        if acct_count == 0:
            ws_acct.append(["No extracted members currently have an Account Number or Email recorded."])

        # 6. Full Member Data Sheets (one sheet per LGA for clean navigation & fast writing)
        all_fields = list(ALL_SELECTABLE_FIELDS)
        data_headers = [FIELD_LABELS.get(f, f.replace("_", " ").title()) for f in all_fields]
        data_headers.extend(["Extracted At", "Photo File"])

        lga_keys = sorted(analytics["by_lga"].keys())
        total_lgas = max(1, len(lga_keys))
        for idx, lga_key in enumerate(lga_keys, start=1):
            lga_members = analytics["by_lga"][lga_key]
            if on_progress:
                pct = 35 + int((idx / total_lgas) * 55)
                on_progress(pct, f"Writing Excel data for {lga_key} ({len(lga_members):,} members)...")
            for chunk_i, start in enumerate(range(0, len(lga_members), EXCEL_MAX_ROWS_PER_SHEET), start=1):
                raw_name = lga_key if chunk_i == 1 else f"{lga_key}_{chunk_i}"
                ws_data = wb.create_sheet(title=_safe_sheet_title(raw_name, used_titles))
                ws_data.append([self._wo_cell(ws_data, h, self.HEADER_FONT, self.HEADER_FILL) for h in data_headers])
                for m in lga_members[start : start + EXCEL_MAX_ROWS_PER_SHEET]:
                    row_vals = [getattr(m, f, "") or "" for f in all_fields]
                    row_vals.extend([m.extracted_at or "", m.photo_filename or ""])
                    ws_data.append(row_vals)

        if on_progress:
            on_progress(94, f"Saving {output_path.name}...")
        wb.save(str(output_path))
        if on_progress:
            on_progress(100, "Master Excel workbook complete.")
        return output_path

    def generate_master_word_summary(
        self,
        output_path: Path,
        members: Optional[list[MemberRecord]] = None,
        analytics: Optional[dict[str, Any]] = None,
        on_progress: Optional[Callable[[int, str], None]] = None,
    ) -> Path:
        """Generate an institutional landscape Word report with Executive, Completeness, LGA, and Ward summaries."""
        if on_progress:
            on_progress(5, "Preparing Master Word Summary Report...")
        if members is None:
            members = self.db.get_all_unique_members()
        if analytics is None:
            analytics = self.compute_analytics(members)

        output_path.parent.mkdir(parents=True, exist_ok=True)
        doc = Document()
        normal = doc.styles["Normal"]
        normal.font.name = "Calibri"
        normal.font.size = Pt(9)
        normal.font.color.rgb = RGBColor(0x11, 0x18, 0x27)

        # Landscape for clean wide LGA tables
        for sec in doc.sections:
            sec.orientation = WD_ORIENT.LANDSCAPE
            sec.page_width, sec.page_height = sec.page_height, sec.page_width
            sec.top_margin = Inches(0.5)
            sec.bottom_margin = Inches(0.5)
            sec.left_margin = Inches(0.5)
            sec.right_margin = Inches(0.5)

        title_p = doc.add_paragraph()
        title_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        r_t = title_p.add_run(f"ALL PROGRESSIVES CONGRESS (APC) — {TARGET_STATE.upper()} STATE")
        r_t.bold = True
        r_t.font.size = Pt(16)
        r_t.font.color.rgb = RGBColor(0x0B, 0x5D, 0x3B)

        sub_p = doc.add_paragraph()
        sub_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        r_s = sub_p.add_run(
            f"Complete Membership Extraction Summary Report (All LGAs, Wards, Accounts, Emails & Site Parity)\n"
            f"Generated: {analytics['generated_at']}"
        )
        r_s.font.size = Pt(10)
        r_s.font.color.rgb = RGBColor(0x47, 0x55, 0x69)

        def _add_section_heading(text: str) -> None:
            p = doc.add_paragraph()
            p.paragraph_format.space_before = Pt(10)
            p.paragraph_format.space_after = Pt(4)
            run = p.add_run(text)
            run.bold = True
            run.font.size = Pt(11.5)
            run.font.color.rgb = RGBColor(0x0B, 0x5D, 0x3B)

        def _add_styled_table(headers: list[str], rows: list[list[Any]], bold_last_row: bool = False) -> None:
            tbl = doc.add_table(rows=1 + len(rows), cols=len(headers))
            tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
            _set_docx_table_borders(tbl)
            for c_idx, h in enumerate(headers):
                cell = tbl.rows[0].cells[c_idx]
                _set_docx_cell_shading(cell, "0B5D3B")
                p = cell.paragraphs[0]
                p.paragraph_format.space_before = Pt(2)
                p.paragraph_format.space_after = Pt(2)
                r = p.add_run(str(h))
                r.bold = True
                r.font.size = Pt(8)
                r.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)
            for r_idx, row_vals in enumerate(rows, start=1):
                is_last = bold_last_row and (r_idx == len(rows))
                bg = "DCFCE7" if is_last else ("F8FAFC" if r_idx % 2 == 0 else None)
                for c_idx, val in enumerate(row_vals):
                    cell = tbl.rows[r_idx].cells[c_idx]
                    if bg:
                        _set_docx_cell_shading(cell, bg)
                    p = cell.paragraphs[0]
                    p.paragraph_format.space_before = Pt(1.5)
                    p.paragraph_format.space_after = Pt(1.5)
                    r = p.add_run(str(val))
                    r.bold = is_last or (c_idx == 0)
                    r.font.size = Pt(8)

        total_m = analytics["total_members"]

        # Section 1: Executive Summary & Field Completeness
        if on_progress:
            on_progress(25, "Writing Executive & Completeness Summary...")
        _add_section_heading("1. Executive Overview & Data Completeness (Accounts, Emails, Phones, INEC IDs & Photos)")
        _add_styled_table(
            ["Metric / Field", "Count / Value", "Coverage / Share", "Remarks"],
            [
                ["Total Unique Members Extracted", f"{total_m:,}", "100.0%" if total_m else "0.0%", "Deduplicated across all jobs"],
                ["LGAs Covered", f"{analytics['total_lgas']} / 34", _pct(analytics["total_lgas"], 34), "Katsina State LGAs"],
                ["Wards / Polling Units Covered", f"{analytics['total_wards']:,} Wards / {analytics['total_polling_units']:,} PUs", "—", "Geographical breakdown"],
                [
                    "Verified Site Total",
                    f"{analytics['total_site_verified_sum']:,}" if analytics["total_site_verified_sum"] is not None else "Not Verified",
                    "—",
                    f"{analytics['verified_lga_count']} LGA(s) verified against live portal",
                ],
                ["Duplicates Detected", f"{analytics['total_duplicates']:,}", "—", "Duplicate Member IDs found"],
                ["Unresolved Errors", f"{analytics['total_errors']:,}", "—", "Pending error resolution"],
                ["Members With Phone Number", f"{analytics['with_phone']:,}", _pct(analytics["with_phone"], total_m), f"{max(0, total_m - analytics['with_phone']):,} without phone"],
                ["Members With Email Address", f"{analytics['with_email']:,}", _pct(analytics["with_email"], total_m), f"{max(0, total_m - analytics['with_email']):,} without email"],
                ["Members With Account Number", f"{analytics['with_account']:,}", _pct(analytics["with_account"], total_m), f"{analytics['with_bank']:,} with bank name"],
                ["Members With INEC / Voter ID", f"{analytics['with_inec']:,}", _pct(analytics["with_inec"], total_m), f"{max(0, total_m - analytics['with_inec']):,} without INEC ID"],
                ["Members With Passport Photo", f"{analytics['with_photo']:,}", _pct(analytics["with_photo"], total_m), f"{max(0, total_m - analytics['with_photo']):,} without photo"],
                ["Members With Date of Birth", f"{analytics['with_dob']:,}", _pct(analytics["with_dob"], total_m), "Used for age group demographics"],
            ],
        )

        # Section 2: Demographics
        if on_progress:
            on_progress(45, "Writing Demographic & Payment Summary...")
        _add_section_heading("2. Gender, Age Group & Payment Status Breakdown")
        demo_rows: list[list[Any]] = []
        for g_key in ("Male", "Female", "Unspecified"):
            c = analytics["gender_counts"].get(g_key, 0)
            demo_rows.append(["Gender", g_key, f"{c:,}", _pct(c, total_m)])
        for a_key in ("18-35", "36-49", "50+", "Unspecified"):
            c = analytics["age_counts"].get(a_key, 0)
            demo_rows.append(["Age Group", a_key, f"{c:,}", _pct(c, total_m)])
        for p_key, c in sorted(analytics["payment_counts"].items(), key=lambda kv: -kv[1]):
            demo_rows.append(["Payment Status", p_key, f"{c:,}", _pct(c, total_m)])
        _add_styled_table(["Category", "Group", "Members", "Share (%)"], demo_rows)

        # Section 3: Complete LGA Summary Table
        if on_progress:
            on_progress(65, "Writing Complete LGA Summary table...")
        doc.add_page_break()
        _add_section_heading("3. Complete LGA Summary (Site Parity, Duplicates, Errors, Accounts, Emails & Demographics)")
        lga_tbl_rows: list[list[Any]] = []
        for r in analytics["lga_rows"]:
            lga_tbl_rows.append([
                r["lga"],
                r["wards"],
                r["polling_units"],
                f"{r['site_total']:,}" if r["site_total"] is not None else "—",
                f"{r['extracted']:,}",
                f"{r['duplicates']:,}",
                f"{r['missing']:,}" if r["missing"] is not None else "—",
                r["errors"],
                f"{r['male']:,}",
                f"{r['female']:,}",
                f"{r['with_phone']:,}",
                f"{r['with_email']:,}",
                f"{r['with_account']:,}",
                f"{r['with_inec']:,}",
                f"{r['with_photo']:,}",
                r["status"],
            ])
        lga_tbl_rows.append([
            "GRAND TOTAL",
            sum(r["wards"] for r in analytics["lga_rows"]),
            sum(r["polling_units"] for r in analytics["lga_rows"]),
            f"{analytics['total_site_verified_sum']:,}" if analytics["total_site_verified_sum"] is not None else "—",
            f"{total_m:,}",
            f"{analytics['total_duplicates']:,}",
            f"{sum(r['missing'] for r in analytics['lga_rows'] if r['missing'] is not None):,}" if analytics["verified_lga_count"] else "—",
            analytics["total_errors"],
            f"{sum(r['male'] for r in analytics['lga_rows']):,}",
            f"{sum(r['female'] for r in analytics['lga_rows']):,}",
            f"{analytics['with_phone']:,}",
            f"{analytics['with_email']:,}",
            f"{analytics['with_account']:,}",
            f"{analytics['with_inec']:,}",
            f"{analytics['with_photo']:,}",
            f"{analytics['total_lgas']} LGAs",
        ])
        _add_styled_table(
            [
                "LGA",
                "Wards",
                "PUs",
                "Site Total",
                "Extracted",
                "Dups",
                "Missing",
                "Errs",
                "Male",
                "Female",
                "Phone",
                "Email",
                "Acct No.",
                "INEC ID",
                "Photo",
                "Status",
            ],
            lga_tbl_rows,
            bold_last_row=True,
        )

        # Section 4: LGA & Ward Breakdown
        if on_progress:
            on_progress(82, "Writing LGA & Ward Detailed Summary table...")
        doc.add_page_break()
        _add_section_heading("4. Detailed LGA & Ward Summary")
        ward_tbl_rows = [
            [
                r["lga"],
                r["ward"],
                r["polling_units"],
                f"{r['site_total']:,}" if r["site_total"] is not None else "—",
                f"{r['extracted']:,}",
                f"{r['duplicates']:,}",
                f"{r['male']:,}",
                f"{r['female']:,}",
                f"{r['with_phone']:,}",
                f"{r['with_email']:,}",
                f"{r['with_account']:,}",
                f"{r['with_photo']:,}",
                r["status"],
            ]
            for r in analytics["ward_rows"]
        ]
        _add_styled_table(
            [
                "LGA",
                "Ward",
                "PUs",
                "Site",
                "Extracted",
                "Dups",
                "Male",
                "Female",
                "Phone",
                "Email",
                "Acct No.",
                "Photo",
                "Status",
            ],
            ward_tbl_rows,
        )

        # Section 5: Duplicates Breakdown (if any duplicates detected)
        dup_lw = {k: v for k, v in self.db.get_duplicate_counts_by_lga_ward().items() if v > 0}
        if dup_lw:
            _add_section_heading(f"5. Duplicates Found Breakdown ({analytics['total_duplicates']:,} Total)")
            _add_styled_table(
                ["LGA", "Ward", "Duplicates Detected"],
                [[lga_k or "—", ward_k or "—", f"{cnt:,}"] for (lga_k, ward_k), cnt in sorted(dup_lw.items())],
            )

        if on_progress:
            on_progress(95, f"Saving {output_path.name}...")
        doc.save(str(output_path))
        if on_progress:
            on_progress(100, "Master Word Summary complete.")
        return output_path

    def export_complete_bundle(
        self,
        dest_zip_path: Path,
        staging_dir: Path,
        on_progress: Optional[Callable[[int, str], None]] = None,
    ) -> dict[str, Any]:
        """Generate Master Excel + Master Word Summary and bundle both into a single downloadable ZIP."""
        if on_progress:
            on_progress(2, "Loading all extracted members across all LGAs...")
        members = self.db.get_all_unique_members()
        analytics = self.compute_analytics(members)

        staging_dir.mkdir(parents=True, exist_ok=True)
        excel_path = staging_dir / f"{TARGET_STATE}_State_Complete_APC_Membership_Report.xlsx"
        word_path = staging_dir / f"{TARGET_STATE}_State_Complete_APC_Summary_Report.docx"

        self.generate_master_excel(
            excel_path,
            members=members,
            analytics=analytics,
            on_progress=lambda p, m: on_progress(5 + int(p * 0.65), m) if on_progress else None,
        )
        self.generate_master_word_summary(
            word_path,
            members=members,
            analytics=analytics,
            on_progress=lambda p, m: on_progress(70 + int(p * 0.22), m) if on_progress else None,
        )

        if on_progress:
            on_progress(94, f"Packaging into {dest_zip_path.name}...")
        dest_zip_path.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(dest_zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            zf.write(excel_path, arcname=excel_path.name)
            zf.write(word_path, arcname=word_path.name)

        if on_progress:
            on_progress(100, "Complete State Bundle ready.")
        return {
            "zip_path": dest_zip_path,
            "excel_path": excel_path,
            "word_path": word_path,
            "total_members": analytics["total_members"],
            "total_lgas": analytics["total_lgas"],
            "with_email": analytics["with_email"],
            "with_account": analytics["with_account"],
        }
