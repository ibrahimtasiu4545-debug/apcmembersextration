"""OpenPyXL Excel workbook generator for APC Membership Extraction reports.

Generates a single consolidated workbook with Summary, LGA & Ward Summary,
and one dedicated worksheet per Ward containing members sorted by Polling Unit.
"""

from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path
from typing import Callable, Optional

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from app.config.constants import EXCEL_MAX_ROWS_PER_SHEET, FIELD_LABELS
from app.models.job import DuplicateRecord, ExtractionJob, LgaReconciliation
from app.models.member import MemberRecord, utc_now_iso
from app.storage.json_store import get_job_lga_prefix


def _sanitize_sheet_title(raw_title: str, used_titles: set[str]) -> str:
    """Create a valid, unique Excel sheet title <= 31 chars."""
    cleaned = re.sub(r"[\[\]\:\*\?/\\]+", "-", raw_title).strip() or "Ward"
    candidate = cleaned[:31]
    idx = 2
    while candidate.lower() in {t.lower() for t in used_titles}:
        suffix = f"_{idx}"
        candidate = f"{cleaned[: 31 - len(suffix)]}{suffix}"
        idx += 1
    used_titles.add(candidate)
    return candidate


class ExcelReporter:
    """Generates a single formatted Excel workbook with separate worksheets per Ward."""

    HEADER_FILL = PatternFill(start_color="0B5D3B", end_color="0B5D3B", fill_type="solid")
    SUBHEADER_FILL = PatternFill(start_color="E8F3EE", end_color="E8F3EE", fill_type="solid")
    HEADER_FONT = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    TITLE_FONT = Font(name="Calibri", size=14, bold=True, color="0B5D3B")
    BODY_FONT = Font(name="Calibri", size=10, color="1F2937")
    THIN_BORDER = Border(
        left=Side(style="thin", color="D1D5DB"),
        right=Side(style="thin", color="D1D5DB"),
        top=Side(style="thin", color="D1D5DB"),
        bottom=Side(style="thin", color="D1D5DB"),
    )

    def generate(
        self,
        job: ExtractionJob,
        members: list[MemberRecord],
        excel_dir: Path,
        filename: Optional[str] = None,
        on_progress: Optional[Callable[[int, str], None]] = None,
        reconciliations: Optional[dict[str, LgaReconciliation]] = None,
        duplicate_records: Optional[list[DuplicateRecord]] = None,
        dup_counts_by_lga_ward: Optional[dict[tuple[str, str], int]] = None,
    ) -> list[Path]:
        """Generate single Excel workbook with Ward-level worksheets, duplicates, and site parity."""
        if on_progress:
            on_progress(0, "Preparing Excel workbook...")
        excel_dir.mkdir(parents=True, exist_ok=True)
        selected_fields = list(job.config.selected_fields)
        for req in ("member_id", "lga", "ward", "polling_unit"):
            if req not in selected_fields:
                selected_fields.append(req)

        # Deduplicate and sort by LGA -> Ward -> Polling Unit -> Member ID
        unique_map: dict[str, MemberRecord] = {}
        in_list_dups: list[MemberRecord] = []
        for m in members:
            if m.member_id in unique_map:
                in_list_dups.append(m)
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

        # Merge any in-list duplicates into duplicate_records & per-ward counts
        effective_dup_records = list(duplicate_records or [])
        effective_dup_counts: dict[tuple[str, str], int] = dict(dup_counts_by_lga_ward or {})
        for d in in_list_dups:
            k = ((d.lga or "").strip().upper(), (d.ward or "").strip().upper())
            effective_dup_counts[k] = effective_dup_counts.get(k, 0) + 1
            effective_dup_records.append(
                DuplicateRecord(
                    job_id=job.job_id,
                    member_id=d.member_id,
                    lga=d.lga,
                    ward=d.ward,
                )
            )

        wb = openpyxl.Workbook()
        default_ws = wb.active
        used_titles: set[str] = {"Summary", "LGA & Ward Summary"}

        # 1. Summary Worksheet (including Duplicates & Site Parity)
        self._build_summary_sheet(
            wb,
            job,
            unique_members,
            reconciliations=reconciliations or {},
            duplicate_records=effective_dup_records,
            dup_counts_by_lga_ward=effective_dup_counts,
            in_list_dup_count=len(in_list_dups),
        )

        # 2. LGA & Ward Summary Worksheet (with Site Total, Duplicates, Missing & Parity)
        self._build_lga_ward_summary_sheet(
            wb,
            unique_members,
            reconciliations=reconciliations or {},
            dup_counts_by_lga_ward=effective_dup_counts,
        )

        # 3. Separate worksheet per Ward (with Polling Unit column included)
        headers = [FIELD_LABELS.get(f, f.replace("_", " ").title()) for f in selected_fields]
        headers.extend(["Extracted At", "Photo File"])

        if not unique_members:
            ws_name = _sanitize_sheet_title("No Members", used_titles)
            self._create_members_sheet(wb, ws_name, headers, selected_fields, [])
            if on_progress:
                on_progress(90, "No member rows to write")
        else:
            by_ward: dict[tuple[str, str], list[MemberRecord]] = defaultdict(list)
            for m in unique_members:
                by_ward[(m.lga or "Unspecified", m.ward or "Unspecified")].append(m)

            multiple_lgas = len({lga for lga, _ in by_ward.keys()}) > 1
            ward_items = sorted(by_ward.items())
            total_wards = len(ward_items)
            for w_idx, ((lga_name, ward_name), ward_members) in enumerate(ward_items, start=1):
                base_title = f"{lga_name[:12]}-{ward_name}" if multiple_lgas else ward_name
                total = len(ward_members)
                chunk_idx = 0
                for start in range(0, total, EXCEL_MAX_ROWS_PER_SHEET):
                    chunk_idx += 1
                    raw_name = base_title if chunk_idx == 1 else f"{base_title}_{chunk_idx}"
                    sheet_name = _sanitize_sheet_title(raw_name, used_titles)
                    chunk = ward_members[start : start + EXCEL_MAX_ROWS_PER_SHEET]
                    self._create_members_sheet(wb, sheet_name, headers, selected_fields, chunk)
                if on_progress:
                    pct = 10 + int((w_idx / max(1, total_wards)) * 80)
                    on_progress(pct, f"Writing Excel sheet {w_idx}/{total_wards}: {ward_name}...")

        wb.remove(default_ws)
        if not filename:
            lga_prefix = get_job_lga_prefix(job, unique_members)
            filename = f"{lga_prefix}_APC_Membership_Report.xlsx"
        output_path = excel_dir / filename
        if on_progress:
            on_progress(95, f"Saving {filename}...")
        wb.save(str(output_path))
        if on_progress:
            on_progress(100, "Excel workbook complete")
        return [output_path]

    def _build_summary_sheet(
        self,
        wb: openpyxl.Workbook,
        job: ExtractionJob,
        unique_members: list[MemberRecord],
        reconciliations: Optional[dict[str, LgaReconciliation]] = None,
        duplicate_records: Optional[list[DuplicateRecord]] = None,
        dup_counts_by_lga_ward: Optional[dict[tuple[str, str], int]] = None,
        in_list_dup_count: int = 0,
    ) -> None:
        ws = wb.create_sheet(title="Summary")
        ws.views.sheetView[0].showGridLines = True

        ws["A1"] = "APC Membership Data Extraction Report — Summary"
        ws["A1"].font = self.TITLE_FONT
        ws.merge_cells("A1:E1")

        scope_lgas = (
            job.config.lgas[0]
            if len(job.config.lgas) == 1
            else (
                f"{len(job.config.lgas)} Selected LGAs"
                if job.config.lgas
                else "All Authorized Katsina LGAs (34)"
            )
        )

        # Compute site total across LGAs present in this report
        rec_map = reconciliations or {}
        report_lgas = sorted({(m.lga or "").strip().upper() for m in unique_members if m.lga})
        known_site_totals = [
            rec_map[lk].site_total
            for lk in report_lgas
            if lk in rec_map and rec_map[lk].site_total is not None
        ]
        total_site_count: Optional[int] = (
            sum(known_site_totals) if known_site_totals and len(known_site_totals) == len(report_lgas) else None
        )
        total_dups = max(
            job.duplicates_detected,
            in_list_dup_count,
            sum((dup_counts_by_lga_ward or {}).values()),
        )
        missing_str: object = (
            max(0, total_site_count - len(unique_members))
            if total_site_count is not None
            else "Not Verified"
        )
        if total_site_count is not None:
            parity_status = (
                "EXACT MATCH"
                if len(unique_members) >= total_site_count and job.failed_records_count == 0
                else ("HAS ERRORS" if job.failed_records_count > 0 else "MISSING RECORDS")
            )
        else:
            parity_status = "Not Verified Against Site"

        rows = [
            ("Job ID", job.job_id),
            ("Job Name", job.config.job_name),
            ("Extraction Date", job.started_at or job.created_at),
            ("Report Generated At", utc_now_iso()),
            ("Target Portal", job.config.portal_url),
            ("State", job.config.state),
            ("Geographical Scope", scope_lgas),
            ("Organization", "LGA → Ward → Polling Unit (Separate Sheet per Ward)"),
            ("Total Records Processed", job.records_discovered),
            ("Unique Records Saved", len(unique_members)),
            ("Duplicates Detected", total_dups),
            ("Failed Records", job.failed_records_count),
            ("Site Total (Portal)", total_site_count if total_site_count is not None else "Not Verified"),
            ("Missing / Variance (Site - Saved)", missing_str),
            ("Site Parity Status", parity_status),
            ("Pages Completed", job.pages_completed),
            ("Completion Status", job.status.value),
        ]

        for idx, (label, val) in enumerate(rows, start=3):
            c1 = ws.cell(row=idx, column=1, value=label)
            c2 = ws.cell(row=idx, column=2, value=val)
            c1.font = Font(name="Calibri", size=10, bold=True, color="111827")
            c1.fill = self.SUBHEADER_FILL
            c1.border = self.THIN_BORDER
            c2.font = self.BODY_FONT
            c2.border = self.THIN_BORDER
            c2.alignment = Alignment(horizontal="left")

        # Duplicates Breakdown Section on Summary Page (whenever duplicates were found)
        dup_list = duplicate_records or []
        dup_by_lw = {k: v for k, v in (dup_counts_by_lga_ward or {}).items() if v > 0}
        if total_dups > 0 or dup_list or dup_by_lw:
            next_row = len(rows) + 5
            hdr_cell = ws.cell(
                row=next_row,
                column=1,
                value=f"Duplicates Found Summary ({total_dups:,} total duplicate occurrence(s))",
            )
            hdr_cell.font = self.TITLE_FONT
            ws.merge_cells(start_row=next_row, start_column=1, end_row=next_row, end_column=5)

            if dup_list:
                tbl_row = next_row + 1
                for c_idx, h_txt in enumerate(
                    ["Member ID", "LGA", "Ward", "Page", "Occurrences"], start=1
                ):
                    hc = ws.cell(row=tbl_row, column=c_idx, value=h_txt)
                    hc.font = self.HEADER_FONT
                    hc.fill = self.HEADER_FILL
                    hc.border = self.THIN_BORDER
                for d_idx, dup in enumerate(dup_list[:500], start=tbl_row + 1):
                    vals = [
                        dup.member_id,
                        dup.lga or "—",
                        dup.ward or "—",
                        dup.page_number or "—",
                        dup.occurrence_count,
                    ]
                    for c_idx, v in enumerate(vals, start=1):
                        dc = ws.cell(row=d_idx, column=c_idx, value=v)
                        dc.font = self.BODY_FONT
                        dc.border = self.THIN_BORDER
            elif dup_by_lw:
                tbl_row = next_row + 1
                for c_idx, h_txt in enumerate(["LGA", "Ward", "Duplicates Found"], start=1):
                    hc = ws.cell(row=tbl_row, column=c_idx, value=h_txt)
                    hc.font = self.HEADER_FONT
                    hc.fill = self.HEADER_FILL
                    hc.border = self.THIN_BORDER
                for d_idx, ((lga_k, ward_k), cnt) in enumerate(sorted(dup_by_lw.items()), start=tbl_row + 1):
                    for c_idx, v in enumerate([lga_k or "—", ward_k or "—", cnt], start=1):
                        dc = ws.cell(row=d_idx, column=c_idx, value=v)
                        dc.font = self.BODY_FONT
                        dc.border = self.THIN_BORDER

        ws.column_dimensions["A"].width = 32
        ws.column_dimensions["B"].width = 42
        ws.column_dimensions["C"].width = 24
        ws.column_dimensions["D"].width = 14
        ws.column_dimensions["E"].width = 16

    def _build_lga_ward_summary_sheet(
        self,
        wb: openpyxl.Workbook,
        unique_members: list[MemberRecord],
        reconciliations: Optional[dict[str, LgaReconciliation]] = None,
        dup_counts_by_lga_ward: Optional[dict[tuple[str, str], int]] = None,
    ) -> None:
        ws = wb.create_sheet(title="LGA & Ward Summary")
        ws.freeze_panes = "A2"

        headers = [
            "LGA",
            "Ward",
            "Polling Units",
            "Site Total",
            "Extracted",
            "Duplicates Found",
            "Missing / Variance",
            "Match Status",
        ]
        for col_idx, h in enumerate(headers, start=1):
            cell = ws.cell(row=1, column=col_idx, value=h)
            cell.font = self.HEADER_FONT
            cell.fill = self.HEADER_FILL
            cell.alignment = Alignment(horizontal="left", vertical="center")

        grouped: dict[tuple[str, str], list[MemberRecord]] = defaultdict(list)
        for m in unique_members:
            grouped[(m.lga or "Unspecified", m.ward or "Unspecified")].append(m)

        rec_map = reconciliations or {}
        dup_map = dup_counts_by_lga_ward or {}

        for row_idx, ((lga, ward), recs) in enumerate(sorted(grouped.items()), start=2):
            pu_count = len({m.polling_unit for m in recs if m.polling_unit})
            lk = lga.strip().upper()
            wk = ward.strip().upper()
            rec = rec_map.get(lk)
            site_ward_total: Optional[int] = None
            if rec and rec.ward_totals:
                for w_name, w_tot in rec.ward_totals.items():
                    if w_name.strip().upper() == wk:
                        site_ward_total = int(w_tot)
                        break

            dup_cnt = dup_map.get((lk, wk), 0)
            extracted_cnt = len(recs)
            if site_ward_total is not None:
                missing_val: object = max(0, site_ward_total - extracted_cnt)
                match_status = "EXACT MATCH" if extracted_cnt >= site_ward_total else "MISSING RECORDS"
            else:
                missing_val = "—"
                match_status = "Not Verified"

            ws.cell(row=row_idx, column=1, value=lga).font = self.BODY_FONT
            ws.cell(row=row_idx, column=2, value=ward).font = self.BODY_FONT
            c3 = ws.cell(row=row_idx, column=3, value=pu_count)
            c3.font = self.BODY_FONT
            c3.number_format = "#,##0"
            c4 = ws.cell(row=row_idx, column=4, value=site_ward_total if site_ward_total is not None else "—")
            c4.font = self.BODY_FONT
            if site_ward_total is not None:
                c4.number_format = "#,##0"
            c5 = ws.cell(row=row_idx, column=5, value=extracted_cnt)
            c5.font = self.BODY_FONT
            c5.number_format = "#,##0"
            c6 = ws.cell(row=row_idx, column=6, value=dup_cnt)
            c6.font = self.BODY_FONT
            c6.number_format = "#,##0"
            c7 = ws.cell(row=row_idx, column=7, value=missing_val)
            c7.font = self.BODY_FONT
            if isinstance(missing_val, int):
                c7.number_format = "#,##0"
            ws.cell(row=row_idx, column=8, value=match_status).font = self.BODY_FONT

        ws.auto_filter.ref = f"A1:H{max(1, len(grouped) + 1)}"
        ws.column_dimensions["A"].width = 22
        ws.column_dimensions["B"].width = 26
        ws.column_dimensions["C"].width = 15
        ws.column_dimensions["D"].width = 14
        ws.column_dimensions["E"].width = 14
        ws.column_dimensions["F"].width = 18
        ws.column_dimensions["G"].width = 18
        ws.column_dimensions["H"].width = 18

    def _create_members_sheet(
        self,
        wb: openpyxl.Workbook,
        sheet_name: str,
        headers: list[str],
        selected_fields: list[str],
        members: list[MemberRecord],
    ) -> None:
        ws = wb.create_sheet(title=sheet_name)
        ws.freeze_panes = "A2"

        for col_idx, h in enumerate(headers, start=1):
            cell = ws.cell(row=1, column=col_idx, value=h)
            cell.font = self.HEADER_FONT
            cell.fill = self.HEADER_FILL
            cell.alignment = Alignment(horizontal="left", vertical="center")
            cell.border = self.THIN_BORDER
        ws.row_dimensions[1].height = 24

        max_lengths = [len(h) for h in headers]

        for row_idx, member in enumerate(members, start=2):
            row_values = [getattr(member, f, None) for f in selected_fields]
            row_values.extend([member.extracted_at, member.photo_filename or ""])

            for col_idx, val in enumerate(row_values, start=1):
                cell = ws.cell(row=row_idx, column=col_idx, value=val)
                cell.font = self.BODY_FONT
                cell.border = self.THIN_BORDER
                if val is not None:
                    max_lengths[col_idx - 1] = max(max_lengths[col_idx - 1], min(len(str(val)), 45))

        for col_idx, length in enumerate(max_lengths, start=1):
            col_letter = get_column_letter(col_idx)
            ws.column_dimensions[col_letter].width = max(14, min(length + 4, 48))

        last_col = get_column_letter(len(headers))
        last_row = max(1, len(members) + 1)
        ws.auto_filter.ref = f"A1:{last_col}{last_row}"
