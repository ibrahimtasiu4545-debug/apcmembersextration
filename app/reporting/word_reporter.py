"""python-docx Word document generator for 10-per-page photo card registers and member profiles."""

from __future__ import annotations

import io
import threading
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable, Optional

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor
from PIL import Image

from app.config.constants import FIELD_LABELS, WordReportMode
from app.models.job import ExtractionJob
from app.models.member import MemberRecord, utc_now_iso
from app.storage.json_store import get_job_lga_prefix, safe_folder_name


def _add_page_number_footer(section) -> None:
    """Add institutional page numbering to the document footer."""
    footer = section.footer
    para = footer.paragraphs[0]
    para.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    run_prefix = para.add_run("APC Membership Data Extraction & Reporting System  |  Page ")
    run_prefix.font.size = Pt(8)
    run_prefix.font.color.rgb = RGBColor(0x6B, 0x72, 0x80)

    fld_char1 = OxmlElement("w:fldChar")
    fld_char1.set(qn("w:fldCharType"), "begin")
    instr_text = OxmlElement("w:instrText")
    instr_text.set(qn("xml:space"), "preserve")
    instr_text.text = "PAGE"
    fld_char2 = OxmlElement("w:fldChar")
    fld_char2.set(qn("w:fldCharType"), "separate")
    fld_char3 = OxmlElement("w:fldChar")
    fld_char3.set(qn("w:fldCharType"), "end")

    run_page = para.add_run()
    run_page.font.size = Pt(8)
    run_page._r.append(fld_char1)
    run_page._r.append(instr_text)
    run_page._r.append(fld_char2)
    run_page._r.append(fld_char3)


def _set_cell_shading(cell, hex_color: str) -> None:
    shading = OxmlElement("w:shd")
    shading.set(qn("w:fill"), hex_color)
    cell._tc.get_or_add_tcPr().append(shading)


def _set_table_borders(table, color: str = "4B5563", sz: str = "6") -> None:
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


def _clear_table_borders(table) -> None:
    tbl_pr = table._tbl.tblPr
    borders = OxmlElement("w:tblBorders")
    for border_name in ("top", "left", "bottom", "right", "insideH", "insideV"):
        el = OxmlElement(f"w:{border_name}")
        el.set(qn("w:val"), "none")
        borders.append(el)
    tbl_pr.append(borders)


def _set_cell_margins(cell, top: int = 60, bottom: int = 60, left: int = 80, right: int = 80) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    tc_mar = OxmlElement("w:tcMar")
    for m_name, val in (("top", top), ("bottom", bottom), ("left", left), ("right", right)):
        node = OxmlElement(f"w:{m_name}")
        node.set(qn("w:w"), str(val))
        node.set(qn("w:type"), "dxa")
        tc_mar.append(node)
    tc_pr.append(tc_mar)


class WordReporter:
    """Generates institutional Word reports (10-card-per-page photo register & individual profiles)."""

    PRIMARY_COLOR = RGBColor(0x0B, 0x5D, 0x3B)
    TEXT_DARK = RGBColor(0x11, 0x18, 0x27)
    TEXT_MUTED = RGBColor(0x6B, 0x72, 0x80)
    AGGREGATE_MAX_MEMBERS_PER_DOC = 2500
    EMBED_PHOTO_MAX_BYTES = 40_000
    EMBED_PHOTO_MAX_DIM = 320
    EMBED_PHOTO_JPEG_QUALITY = 75

    def __init__(self, max_members_per_doc: int = AGGREGATE_MAX_MEMBERS_PER_DOC) -> None:
        self.max_members_per_doc = max(1, max_members_per_doc)
        self._resized_photo_cache: dict[Path, bytes] = {}
        self._photo_cache_lock = threading.Lock()

    def generate(
        self,
        job: ExtractionJob,
        members: list[MemberRecord],
        word_dir: Path,
        job_root_dir: Path,
        on_progress: Optional[Callable[[int, str], None]] = None,
    ) -> list[dict[str, str]]:
        """Generate Word documents according to job.config.word_report_mode."""
        word_dir.mkdir(parents=True, exist_ok=True)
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

        # Compute full Polling Unit totals before any splitting so every part displays the true PU total
        pu_totals: dict[tuple[str, str, str], int] = defaultdict(int)
        for m in unique_members:
            pu_totals[
                (
                    m.lga or "Unspecified LGA",
                    m.ward or "Unspecified Ward",
                    m.polling_unit or "Unspecified Polling Unit",
                )
            ] += 1

        lga_prefix = get_job_lga_prefix(job, unique_members)
        generated: list[dict[str, str]] = []
        mode = job.config.word_report_mode

        if mode in (WordReportMode.AGGREGATE, WordReportMode.BOTH):
            # Remove stale aggregate and split report files before writing fresh ones
            for pattern in ("APC_Membership_Report*.docx", "*_APC_Membership_Report*.docx"):
                for stale_file in word_dir.glob(pattern):
                    if stale_file.is_file():
                        stale_file.unlink()

            if len(unique_members) <= self.max_members_per_doc:
                agg_path = word_dir / f"{lga_prefix}_APC_Membership_Report.docx"
                if on_progress:
                    on_progress(10, "Building Word register...")
                self._build_photo_grid_register(
                    job,
                    unique_members,
                    agg_path,
                    job_root_dir,
                    pu_totals=pu_totals,
                )
                generated.append(
                    {
                        "path": str(agg_path),
                        "coverage": self._scope_label(job),
                        "report_type": "WORD_REGISTER",
                        "count": str(len(unique_members)),
                    }
                )
                if on_progress:
                    on_progress(100, "Word register complete")
            else:
                by_ward: dict[tuple[str, str], list[MemberRecord]] = defaultdict(list)
                for m in unique_members:
                    by_ward[(m.lga or "Unspecified_LGA", m.ward or "Unspecified_Ward")].append(m)

                tasks: list[tuple[list[MemberRecord], Path, str]] = []
                for (lga_name, ward_name), ward_members in sorted(by_ward.items()):
                    chunks = self._split_ward_members_by_pu(ward_members, self.max_members_per_doc)
                    safe_lga = safe_folder_name(lga_name)
                    safe_ward = safe_folder_name(ward_name)
                    base_name = f"{safe_lga}_{safe_ward}_APC_Membership_Report"
                    total_parts = len(chunks)
                    for part_idx, chunk in enumerate(chunks, start=1):
                        suffix = f"_Part_{part_idx}" if total_parts > 1 else ""
                        part_path = word_dir / f"{base_name}{suffix}.docx"
                        cov = (
                            f"{lga_name} / {ward_name} (Part {part_idx}/{total_parts})"
                            if total_parts > 1
                            else f"{lga_name} / {ward_name}"
                        )
                        tasks.append((chunk, part_path, cov))

                total_tasks = len(tasks)
                completed_tasks = 0

                def _build_task(task: tuple[list[MemberRecord], Path, str]) -> dict[str, str]:
                    nonlocal completed_tasks
                    chunk, part_path, cov = task
                    self._build_photo_grid_register(
                        job,
                        chunk,
                        part_path,
                        job_root_dir,
                        pu_totals=pu_totals,
                    )
                    with self._photo_cache_lock:
                        completed_tasks += 1
                        done = completed_tasks
                    if on_progress:
                        pct = int((done / max(1, total_tasks)) * 100)
                        on_progress(pct, f"Building Word registers ({done}/{total_tasks})...")
                    return {
                        "path": str(part_path),
                        "coverage": cov,
                        "report_type": "WORD_REGISTER",
                        "count": str(len(chunk)),
                    }

                if len(tasks) > 1:
                    with ThreadPoolExecutor(max_workers=min(4, len(tasks))) as executor:
                        generated.extend(list(executor.map(_build_task, tasks)))
                elif tasks:
                    generated.append(_build_task(tasks[0]))

        if mode in (WordReportMode.INDIVIDUAL_PROFILES, WordReportMode.BOTH):
            profile_files = self._build_batched_profiles(
                job, unique_members, word_dir, job_root_dir
            )
            generated.extend(profile_files)

            if len(profile_files) > 1:
                index_path = word_dir / f"{lga_prefix}_Profiles_Index.docx"
                self._build_profiles_index(job, profile_files, index_path)
                generated.append(
                    {
                        "path": str(index_path),
                        "coverage": "Index of all generated profile documents",
                        "report_type": "WORD_INDEX",
                        "count": str(len(unique_members)),
                    }
                )

        return generated

    def _scope_label(self, job: ExtractionJob) -> str:
        if len(job.config.lgas) == 1:
            return f"{job.config.state} State — {job.config.lgas[0]} LGA"
        if job.config.lgas:
            return f"{job.config.state} State — {len(job.config.lgas)} Selected LGAs"
        return f"{job.config.state} State — All Authorized LGAs"

    def _init_register_document(self) -> Document:
        doc = Document()
        normal = doc.styles["Normal"]
        normal.font.name = "Calibri"
        normal.font.size = Pt(9)
        normal.font.color.rgb = self.TEXT_DARK

        for section in doc.sections:
            section.top_margin = Inches(0.45)
            section.bottom_margin = Inches(0.45)
            section.left_margin = Inches(0.45)
            section.right_margin = Inches(0.45)
            _add_page_number_footer(section)
        return doc

    def _build_photo_grid_register(
        self,
        job: ExtractionJob,
        members: list[MemberRecord],
        output_path: Path,
        job_root_dir: Path,
        pu_totals: Optional[dict[tuple[str, str, str], int]] = None,
    ) -> None:
        """Build 2-column, 10-member-per-page photo card register grouped by LGA -> Ward -> Polling Unit."""
        doc = self._init_register_document()

        if not members:
            p = doc.add_paragraph("No member records found for this extraction job.")
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            doc.save(str(output_path))
            return

        # Group by (LGA, Ward, Polling Unit)
        grouped: dict[tuple[str, str, str], list[MemberRecord]] = defaultdict(list)
        for m in members:
            grouped[
                (
                    m.lga or "Unspecified LGA",
                    m.ward or "Unspecified Ward",
                    m.polling_unit or "Unspecified Polling Unit",
                )
            ].append(m)

        selected = set(job.config.selected_fields)
        first_page = True

        for (lga_name, ward_name, pu_name), group_members in sorted(grouped.items()):
            pu_total = (
                pu_totals.get((lga_name, ward_name, pu_name), len(group_members))
                if pu_totals
                else len(group_members)
            )
            # 10 members per page (5 rows x 2 columns)
            for start in range(0, len(group_members), 10):
                if not first_page:
                    doc.add_page_break()
                first_page = False

                chunk = group_members[start : start + 10]
                self._add_register_page_header(
                    doc,
                    state=job.config.state.upper(),
                    lga=lga_name,
                    ward=ward_name,
                    polling_unit=pu_name,
                    total_pu_members=pu_total,
                )
                self._add_two_column_cards_table(
                    doc=doc,
                    chunk=chunk,
                    start_sn=start + 1,
                    selected_fields=selected,
                    job_root_dir=job_root_dir,
                )

        doc.save(str(output_path))

    def _add_register_page_header(
        self,
        doc: Document,
        state: str,
        lga: str,
        ward: str,
        polling_unit: str,
        total_pu_members: int,
    ) -> None:
        p1 = doc.add_paragraph()
        p1.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p1.paragraph_format.space_before = Pt(0)
        p1.paragraph_format.space_after = Pt(1)
        r1 = p1.add_run("ALL PROGRESSIVES CONGRESS (APC)")
        r1.bold = True
        r1.font.size = Pt(13)
        r1.font.color.rgb = self.TEXT_DARK

        p2 = doc.add_paragraph()
        p2.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p2.paragraph_format.space_before = Pt(0)
        p2.paragraph_format.space_after = Pt(4)
        r2 = p2.add_run("Membership Register")
        r2.bold = True
        r2.font.size = Pt(10.5)
        r2.font.color.rgb = self.PRIMARY_COLOR

        p_meta = doc.add_paragraph()
        p_meta.paragraph_format.space_before = Pt(0)
        p_meta.paragraph_format.space_after = Pt(4)
        r_meta = p_meta.add_run(
            f"State: {state}   |   LGA: {lga}   |   Ward: {ward}\n"
            f"PU: {polling_unit}   |   Total Members: {total_pu_members:,}"
        )
        r_meta.font.size = Pt(8.5)
        r_meta.bold = True

    def _add_two_column_cards_table(
        self,
        doc: Document,
        chunk: list[MemberRecord],
        start_sn: int,
        selected_fields: set[str],
        job_root_dir: Path,
    ) -> None:
        num_rows = (len(chunk) + 1) // 2
        grid = doc.add_table(rows=num_rows, cols=2)
        grid.alignment = WD_TABLE_ALIGNMENT.CENTER
        _set_table_borders(grid, color="4B5563", sz="6")

        for idx, member in enumerate(chunk):
            r_idx = idx // 2
            c_idx = idx % 2
            cell = grid.rows[r_idx].cells[c_idx]
            cell.width = Inches(3.8)
            _set_cell_margins(cell, top=45, bottom=45, left=60, right=60)
            self._populate_member_card_cell(
                cell=cell,
                sn=start_sn + idx,
                member=member,
                selected_fields=selected_fields,
                job_root_dir=job_root_dir,
            )

        # Leave an unused right-hand cell blank if chunk has an odd number
        if len(chunk) % 2 == 1:
            empty_cell = grid.rows[num_rows - 1].cells[1]
            empty_cell.width = Inches(3.8)
            empty_cell.text = ""

    @staticmethod
    def _split_ward_members_by_pu(
        ward_members: list[MemberRecord],
        max_per_doc: int,
    ) -> list[list[MemberRecord]]:
        """Split a ward's members into chunks of at most max_per_doc, preferring PU boundaries."""
        by_pu: dict[str, list[MemberRecord]] = defaultdict(list)
        for m in ward_members:
            by_pu[m.polling_unit or "Unspecified Polling Unit"].append(m)

        chunks: list[list[MemberRecord]] = []
        current_chunk: list[MemberRecord] = []

        for _pu_name, pu_members in sorted(by_pu.items()):
            if len(pu_members) > max_per_doc:
                if current_chunk:
                    chunks.append(current_chunk)
                    current_chunk = []
                for start in range(0, len(pu_members), max_per_doc):
                    chunks.append(pu_members[start : start + max_per_doc])
            elif current_chunk and len(current_chunk) + len(pu_members) > max_per_doc:
                chunks.append(current_chunk)
                current_chunk = list(pu_members)
            else:
                current_chunk.extend(pu_members)

        if current_chunk:
            chunks.append(current_chunk)
        return chunks

    def _populate_member_card_cell(
        self,
        cell,
        sn: int,
        member: MemberRecord,
        selected_fields: set[str],
        job_root_dir: Path,
    ) -> None:
        # Clear default paragraph text and insert inner 1x2 layout table (Photo | Info)
        cell.text = ""
        sn_p = cell.paragraphs[0]
        sn_p.paragraph_format.space_before = Pt(0)
        sn_p.paragraph_format.space_after = Pt(1)
        r_sn = sn_p.add_run(str(sn))
        r_sn.font.size = Pt(7.5)
        r_sn.font.color.rgb = self.TEXT_MUTED

        inner = cell.add_table(rows=1, cols=2)
        _clear_table_borders(inner)
        photo_cell, info_cell = inner.rows[0].cells
        photo_cell.width = Inches(1.05)
        info_cell.width = Inches(2.55)
        _set_cell_margins(photo_cell, top=10, bottom=10, left=10, right=40)
        _set_cell_margins(info_cell, top=10, bottom=10, left=20, right=10)

        # Photo
        photo_source = self._get_photo_source(member, job_root_dir)
        p_img = photo_cell.paragraphs[0]
        p_img.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p_img.paragraph_format.space_before = Pt(0)
        p_img.paragraph_format.space_after = Pt(0)
        if photo_source is not None:
            p_img.add_run().add_picture(photo_source, width=Inches(0.92))
        else:
            r_ph = p_img.add_run("[No Photo]")
            r_ph.italic = True
            r_ph.font.size = Pt(7.5)
            r_ph.font.color.rgb = self.TEXT_MUTED

        # Member Info
        display_name = (
            member.full_name
            or " ".join(p for p in [member.first_name, member.middle_name, member.last_name] if p)
            or member.member_id
        )

        p_info = info_cell.paragraphs[0]
        p_info.paragraph_format.space_before = Pt(0)
        p_info.paragraph_format.space_after = Pt(0)
        p_info.paragraph_format.line_spacing = 1.08

        r_name = p_info.add_run(f"{display_name}\n")
        r_name.bold = True
        r_name.font.size = Pt(8.5)

        lines: list[str] = [f"ID: {member.member_id}"]
        if "inec_id" in selected_fields and member.inec_id:
            lines.append(f"VIN: {member.inec_id}")

        dob_part = f"DOB: {member.date_of_birth}" if ("date_of_birth" in selected_fields and member.date_of_birth) else ""
        gen_part = f"Gender: {member.gender}" if ("gender" in selected_fields and member.gender) else ""
        if dob_part or gen_part:
            lines.append(" | ".join(p for p in (dob_part, gen_part) if p))

        if "phone" in selected_fields and member.phone:
            lines.append(f"Phone: {member.phone}")

        # Financial fields: always show when explicitly selected/authorized (even if "—")
        if "bank" in selected_fields:
            lines.append(f"Bank: {member.bank or '—'}")
        if "account_number" in selected_fields or "account_name" in selected_fields:
            acct_str = f"Acct: {member.account_number or '—'}"
            if "account_name" in selected_fields and member.account_name:
                acct_str += f" ({member.account_name})"
            lines.append(acct_str)

        r_body = p_info.add_run("\n".join(lines))
        r_body.font.size = Pt(7.5)

    # ---- Individual Member Profiles (1 per page dossier) ----

    def _init_document(self, title: str, subtitle: str, job: ExtractionJob) -> Document:
        doc = Document()
        normal = doc.styles["Normal"]
        normal.font.name = "Calibri"
        normal.font.size = Pt(10.5)
        normal.font.color.rgb = self.TEXT_DARK

        for section in doc.sections:
            section.top_margin = Inches(0.8)
            section.bottom_margin = Inches(0.8)
            section.left_margin = Inches(0.8)
            section.right_margin = Inches(0.8)
            _add_page_number_footer(section)

        p_org = doc.add_paragraph()
        p_org.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p_org.paragraph_format.space_before = Inches(1.2)
        r_org = p_org.add_run("ALL PROGRESSIVES CONGRESS (APC)\nMEMBERSHIP ADMINISTRATION")
        r_org.bold = True
        r_org.font.size = Pt(13)
        r_org.font.color.rgb = self.PRIMARY_COLOR

        p_title = doc.add_paragraph()
        p_title.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p_title.paragraph_format.space_before = Inches(0.4)
        r_title = p_title.add_run(title)
        r_title.bold = True
        r_title.font.size = Pt(22)
        r_title.font.color.rgb = self.TEXT_DARK

        p_sub = doc.add_paragraph()
        p_sub.alignment = WD_ALIGN_PARAGRAPH.CENTER
        r_sub = p_sub.add_run(subtitle)
        r_sub.font.size = Pt(12)
        r_sub.font.color.rgb = self.TEXT_MUTED

        meta_table = doc.add_table(rows=6, cols=2)
        meta_table.alignment = WD_TABLE_ALIGNMENT.CENTER
        meta_rows = [
            ("Job ID", job.job_id),
            ("Job Name", job.config.job_name),
            ("Geographical Scope", self._scope_label(job)),
            ("Generated At", utc_now_iso()),
            ("Job Status", job.status.value),
            ("Authorized By", job.config.initiated_by),
        ]
        for idx, (k, v) in enumerate(meta_rows):
            c0 = meta_table.rows[idx].cells[0]
            c1 = meta_table.rows[idx].cells[1]
            c0.text = k
            c1.text = str(v)
            _set_cell_shading(c0, "E8F3EE")
            c0.paragraphs[0].runs[0].bold = True

        doc.add_page_break()
        return doc

    def _build_batched_profiles(
        self,
        job: ExtractionJob,
        members: list[MemberRecord],
        word_dir: Path,
        job_root_dir: Path,
    ) -> list[dict[str, str]]:
        by_lga: dict[str, list[MemberRecord]] = defaultdict(list)
        for m in members:
            by_lga[m.lga or "Unspecified"].append(m)

        batch_size = max(1, job.config.word_batch_size)
        generated: list[dict[str, str]] = []

        for lga_name in sorted(by_lga.keys()):
            lga_members = by_lga[lga_name]
            safe_lga = "".join(c if c.isalnum() or c in ("_", "-") else "_" for c in lga_name)
            total_batches = (len(lga_members) + batch_size - 1) // batch_size

            for b_idx in range(total_batches):
                chunk = lga_members[b_idx * batch_size : (b_idx + 1) * batch_size]
                suffix = f"_Part_{b_idx + 1}" if total_batches > 1 else ""
                file_path = word_dir / f"Profiles_{safe_lga}{suffix}.docx"
                self._write_profile_document(
                    job=job,
                    members=chunk,
                    lga_label=lga_name,
                    output_path=file_path,
                    job_root_dir=job_root_dir,
                )
                generated.append(
                    {
                        "path": str(file_path),
                        "coverage": f"{lga_name} (Part {b_idx + 1}/{total_batches})",
                        "report_type": "WORD_PROFILES",
                        "count": str(len(chunk)),
                    }
                )
        return generated

    def _write_profile_document(
        self,
        job: ExtractionJob,
        members: list[MemberRecord],
        lga_label: str,
        output_path: Path,
        job_root_dir: Path,
    ) -> None:
        doc = self._init_document(
            title="Authorized Member Profiles",
            subtitle=f"{job.config.state} State — {lga_label} LGA ({len(members)} Profiles)",
            job=job,
        )

        selected_fields = [f for f in job.config.selected_fields if f != "member_id"]

        for idx, m in enumerate(members):
            if idx > 0:
                doc.add_page_break()

            display_name = (
                m.full_name
                or " ".join(p for p in [m.first_name, m.middle_name, m.last_name] if p)
                or m.member_id
            )
            heading = doc.add_heading(f"Member Profile: {display_name}", level=1)
            heading.runs[0].font.color.rgb = self.PRIMARY_COLOR

            top_table = doc.add_table(rows=1, cols=2)
            top_table.alignment = WD_TABLE_ALIGNMENT.CENTER
            photo_cell, id_cell = top_table.rows[0].cells

            photo_source = self._get_photo_source(m, job_root_dir)
            if photo_source is not None:
                p_img = photo_cell.paragraphs[0]
                p_img.alignment = WD_ALIGN_PARAGRAPH.CENTER
                p_img.add_run().add_picture(photo_source, width=Inches(1.35))
            else:
                p_placeholder = photo_cell.paragraphs[0]
                p_placeholder.alignment = WD_ALIGN_PARAGRAPH.CENTER
                run_ph = p_placeholder.add_run("[Photograph Unavailable]")
                run_ph.italic = True
                run_ph.font.size = Pt(9)
                run_ph.font.color.rgb = self.TEXT_MUTED
                _set_cell_shading(photo_cell, "F3F4F6")

            p_id = id_cell.paragraphs[0]
            r_lbl = p_id.add_run("Member ID: ")
            r_lbl.bold = True
            p_id.add_run(f"{m.member_id}\n")
            r_geo = p_id.add_run(
                f"State: {m.state or ''}\nLGA: {m.lga or ''}\nWard: {m.ward or ''}"
            )
            r_geo.font.size = Pt(10)

            doc.add_paragraph()

            detail_table = doc.add_table(rows=0, cols=2)
            detail_table.alignment = WD_TABLE_ALIGNMENT.CENTER
            for field_key in selected_fields:
                if field_key in ("state", "lga", "ward"):
                    continue
                val = getattr(m, field_key, None)
                row = detail_table.add_row().cells
                row[0].text = FIELD_LABELS.get(field_key, field_key.replace("_", " ").title())
                row[1].text = str(val) if val not in (None, "") else "—"
                _set_cell_shading(row[0], "F9FAFB")
                row[0].paragraphs[0].runs[0].bold = True

        doc.save(str(output_path))

    def _get_photo_source(
        self,
        member: MemberRecord,
        job_root_dir: Path,
    ) -> Optional[str | io.BytesIO]:
        """Return a file path or in-memory resized JPEG stream for embedding in Word docs."""
        photo_path = self._resolve_photo_path(member, job_root_dir)
        if photo_path is None:
            return None
        try:
            if photo_path.stat().st_size <= self.EMBED_PHOTO_MAX_BYTES:
                return str(photo_path)
        except OSError:
            return None

        with self._photo_cache_lock:
            cached = self._resized_photo_cache.get(photo_path)
        if cached is not None:
            return io.BytesIO(cached)

        try:
            with Image.open(photo_path) as img:
                img.thumbnail(
                    (self.EMBED_PHOTO_MAX_DIM, self.EMBED_PHOTO_MAX_DIM),
                    Image.Resampling.LANCZOS,
                )
                rgb = img.convert("RGB")
                buf = io.BytesIO()
                rgb.save(
                    buf,
                    format="JPEG",
                    quality=self.EMBED_PHOTO_JPEG_QUALITY,
                    optimize=True,
                )
                data = buf.getvalue()
                with self._photo_cache_lock:
                    self._resized_photo_cache[photo_path] = data
                return io.BytesIO(data)
        except Exception:
            return str(photo_path)

    @staticmethod
    def _resolve_photo_path(member: MemberRecord, job_root_dir: Path) -> Optional[Path]:
        if not member.photo_relative_path:
            return None
        candidate = job_root_dir / member.photo_relative_path
        if candidate.exists() and candidate.is_file() and candidate.stat().st_size > 0:
            return candidate
        return None

    def _build_profiles_index(
        self,
        job: ExtractionJob,
        profile_files: list[dict[str, str]],
        output_path: Path,
    ) -> None:
        doc = self._init_document(
            title="Member Profiles — Document Index",
            subtitle=self._scope_label(job),
            job=job,
        )
        h1 = doc.add_heading("Generated Profile Documents", level=1)
        h1.runs[0].font.color.rgb = self.PRIMARY_COLOR

        tbl = doc.add_table(rows=1, cols=3)
        tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
        for idx, title in enumerate(["Document File", "Geographical Coverage", "Profiles"]):
            cell = tbl.rows[0].cells[idx]
            cell.text = title
            _set_cell_shading(cell, "0B5D3B")
            cell.paragraphs[0].runs[0].bold = True
            cell.paragraphs[0].runs[0].font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)

        for item in profile_files:
            row = tbl.add_row().cells
            row[0].text = Path(item["path"]).name
            row[1].text = item["coverage"]
            row[2].text = item["count"]

        doc.save(str(output_path))
