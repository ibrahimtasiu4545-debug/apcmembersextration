"""Formatted 2-sheet LGA matched workbook generator (Complete Matches + Max N per PU).

Scans DATA MATCHING and Data_Matching_Reports folders (including files matched on
other machines and multi-LGA workbooks), combines Matched Members + Possible Matches,
and exports clean 14-column workbooks per LGA with:
  Sheet 1: Complete Matches
  Sheet 2: Max 14 Per PU (configurable cap per Polling Unit)
"""

from __future__ import annotations

import difflib
import re
import zipfile
from collections import defaultdict
from pathlib import Path
from typing import Any, Callable, Optional

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from app.config.constants import KATSINA_LGAS
from app.storage.database import DatabaseManager

FORMATTED_HEADERS: list[str] = [
    "S/N",
    "APC Member ID",
    "NAME",
    "APC Gender",
    "APC Date of Birth",
    "APC INEC ID",
    "LGA",
    "WARD",
    "PU",
    "APC Polling Unit",
    "PHONE NUMBER",
    "ACCOUNT NUMBER",
    "BANK NAME",
    "EMAIL",
]

# Common spelling aliases found in filenames / external spreadsheets
_LGA_ALIASES: dict[str, str] = {
    "DUTSINMA": "DUTSIN-MA",
    "DUTSIN MA": "DUTSIN-MA",
    "FARKARI": "FASKARI",
    "MALUMFASHI": "MALUFASHI",
    "MAIADUA": "MAI'ADUA",
    "MAI ADUA": "MAI'ADUA",
    "DANMUSA": "DAN MUSA",
    "BATAGRAWA": "BATAGARAWA",
}

_CANONICAL_BY_NORM: dict[str, str] = {
    re.sub(r"[^A-Z0-9]+", "", lga.upper()): lga for lga in KATSINA_LGAS
}


def canonicalize_lga_name(raw: str) -> Optional[str]:
    """Normalize any LGA spelling/filename token to its canonical Katsina LGA name."""
    if not raw:
        return None
    cleaned = raw.strip().upper()
    if cleaned in KATSINA_LGAS:
        return cleaned
    if cleaned in _LGA_ALIASES:
        return _LGA_ALIASES[cleaned]
    compact = re.sub(r"[^A-Z0-9]+", "", cleaned)
    if compact in _CANONICAL_BY_NORM:
        return _CANONICAL_BY_NORM[compact]
    if compact in _LGA_ALIASES:
        return _LGA_ALIASES[compact]
    # Fuzzy match only for single-token names close to an LGA (e.g. FARKARI -> FASKARI)
    matches = difflib.get_close_matches(compact, list(_CANONICAL_BY_NORM.keys()), n=1, cutoff=0.84)
    if matches:
        return _CANONICAL_BY_NORM[matches[0]]
    return None


def _is_standard_matched_report(path: Path) -> bool:
    """Return True if path is an APC matched report containing Matched Members sheet."""
    if not path.is_file() or path.suffix.lower() != ".xlsx" or path.name.startswith("~$"):
        return False
    low = path.name.lower()
    if "matched" not in low:
        return False
    # Exclude already-formatted 2-sheet deliverables or manual template copies
    if "30 members" in low or "_formatted_" in low or "_max14" in low:
        return False
    return True


def _detect_lgas_in_workbook(path: Path) -> list[str]:
    """Detect which canonical Katsina LGA(s) are contained in a matched workbook."""
    stem_upper = path.stem.upper()
    # Multi-LGA files: read distinct LGA values from Matched Members sheet
    if stem_upper.startswith("MULTILGA"):
        found: set[str] = set()
        wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
        try:
            for sname in ("Matched Members", "Possible Matches (Review)"):
                if sname not in wb.sheetnames:
                    continue
                ws = wb[sname]
                row_iter = ws.iter_rows(values_only=True)
                headers = [str(v or "").strip().upper() for v in next(row_iter, ())]
                lga_idx = None
                for key in ("LGA", "APC LGA"):
                    if key in headers:
                        lga_idx = headers.index(key)
                        break
                if lga_idx is None:
                    continue
                for r in row_iter:
                    if lga_idx < len(r) and r[lga_idx]:
                        canon = canonicalize_lga_name(str(r[lga_idx]))
                        if canon:
                            found.add(canon)
        finally:
            wb.close()
        if found:
            return sorted(found)

    # Single-LGA filename prefix before "_APC_MATCHED"
    prefix = re.split(r"_APC_MATCHED|\s+COMPLETE", stem_upper, maxsplit=1)[0].strip()
    canon = canonicalize_lga_name(prefix)
    if canon:
        return [canon]

    # Fallback: inspect first 50 rows of Matched Members
    wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
    try:
        if "Matched Members" in wb.sheetnames:
            ws = wb["Matched Members"]
            row_iter = ws.iter_rows(values_only=True)
            headers = [str(v or "").strip().upper() for v in next(row_iter, ())]
            lga_idx = headers.index("LGA") if "LGA" in headers else None
            if lga_idx is not None:
                for i, r in enumerate(row_iter):
                    if i > 50:
                        break
                    if lga_idx < len(r) and r[lga_idx]:
                        canon = canonicalize_lga_name(str(r[lga_idx]))
                        if canon:
                            return [canon]
    finally:
        wb.close()
    return []


def discover_matched_lga_files(search_dirs: list[Path]) -> dict[str, Path]:
    """Scan folders for matched LGA reports and return {CANONICAL_LGA: newest_report_path}."""
    candidates: dict[str, list[Path]] = defaultdict(list)
    seen_files: set[Path] = set()

    for base in search_dirs:
        if not base or not base.is_dir():
            continue
        for p in base.rglob("*.xlsx"):
            rp = p.resolve()
            if rp in seen_files or not _is_standard_matched_report(p):
                continue
            seen_files.add(rp)
            try:
                lgas = _detect_lgas_in_workbook(p)
            except Exception:
                continue
            for lga in lgas:
                candidates[lga].append(p)

    # Pick the most recently modified matched report for each LGA
    resolved: dict[str, Path] = {}
    for lga, paths in sorted(candidates.items()):
        paths_sorted = sorted(paths, key=lambda x: x.stat().st_mtime, reverse=True)
        resolved[lga] = paths_sorted[0]
    return resolved


def _clean_str(val: Any) -> str:
    if val is None:
        return ""
    s = str(val).strip()
    if s.endswith(".0") and s[:-2].isdigit():
        s = s[:-2]
    return s


def _sort_pu_key(val: str) -> tuple[int, str]:
    digits = re.sub(r"\D+", "", val or "")
    return (int(digits), val) if digits else (999999, val or "")


def _load_db_enrichment(db: Optional[DatabaseManager], member_ids: set[str]) -> dict[str, dict[str, str]]:
    """Fetch email/gender/dob/inec_id from SQLite for any member_ids missing them."""
    if not db or not member_ids:
        return {}
    result: dict[str, dict[str, str]] = {}
    ids_list = list(member_ids)
    with db._connect() as conn:
        for start in range(0, len(ids_list), 500):
            chunk = ids_list[start : start + 500]
            ph = ",".join("?" for _ in chunk)
            rows = conn.execute(
                f"""
                SELECT member_id, gender, date_of_birth, inec_id, email, polling_unit
                FROM members
                WHERE member_id IN ({ph})
                """,
                chunk,
            ).fetchall()
            for r in rows:
                mid = str(r["member_id"])
                prev = result.get(mid, {})
                for col in ("gender", "date_of_birth", "inec_id", "email", "polling_unit"):
                    if not prev.get(col) and r[col]:
                        prev[col] = str(r[col]).strip()
                result[mid] = prev
    return result


def load_combined_lga_matches(
    lga_name: str,
    source_path: Path,
    db: Optional[DatabaseManager] = None,
) -> list[dict[str, Any]]:
    """Read Matched Members + Possible Matches (Review) for a single LGA, deduplicated and ordered."""
    target_lga = canonicalize_lga_name(lga_name) or lga_name.strip().upper()
    wb = openpyxl.load_workbook(str(source_path), read_only=True, data_only=True)
    raw_records: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str]] = set()

    try:
        for priority, sheet_name in ((1, "Matched Members"), (2, "Possible Matches (Review)")):
            if sheet_name not in wb.sheetnames:
                continue
            ws = wb[sheet_name]
            row_iter = ws.iter_rows(values_only=True)
            headers = [str(v or "").strip() for v in next(row_iter, ())]
            h_map = {h.upper(): i for i, h in enumerate(headers) if h}

            def _get(row: tuple, *names: str) -> str:
                for n in names:
                    idx = h_map.get(n.upper())
                    if idx is not None and idx < len(row):
                        v = _clean_str(row[idx])
                        if v:
                            return v
                return ""

            for row in row_iter:
                if not any(v is not None and str(v).strip() != "" for v in row):
                    continue
                row_lga_raw = _get(row, "LGA", "APC LGA")
                row_lga = canonicalize_lga_name(row_lga_raw) or row_lga_raw.upper()
                if row_lga and row_lga != target_lga:
                    continue

                apc_id = _get(row, "APC Member ID", "MEMBER ID")
                name = _get(row, "NAME", "FULL NAME", "APC Full Name")
                phone = _get(row, "PHONE NUMBER", "PHONE", "APC Phone")
                if not (apc_id or name or phone):
                    continue

                dedup_key = (apc_id.upper(), phone or name.upper()) if apc_id else (name.upper(), phone)
                if dedup_key in seen_keys:
                    continue
                seen_keys.add(dedup_key)

                raw_records.append(
                    {
                        "_priority": priority,
                        "APC Member ID": apc_id,
                        "NAME": name,
                        "APC Gender": _get(row, "APC Gender", "GENDER"),
                        "APC Date of Birth": _get(row, "APC Date of Birth", "DATE OF BIRTH", "DOB"),
                        "APC INEC ID": _get(row, "APC INEC ID", "INEC ID"),
                        "LGA": target_lga,
                        "WARD": _get(row, "WARD", "APC Ward"),
                        "PU": _get(row, "PU", "POLLING UNIT CODE"),
                        "APC Polling Unit": _get(row, "APC Polling Unit", "POLLING UNIT"),
                        "PHONE NUMBER": phone,
                        "ACCOUNT NUMBER": _get(row, "ACCOUNT NUMBER", "APC Account Number"),
                        "BANK NAME": _get(row, "BANK NAME", "APC Bank"),
                        "EMAIL": _get(row, "APC Email", "EMAIL", "EMAIL ADDRESS"),
                    }
                )
    finally:
        wb.close()

    # Optional enrichment from SQLite DB for missing emails/gender/dob/inec_id
    need_ids = {
        r["APC Member ID"]
        for r in raw_records
        if r["APC Member ID"]
        and (not r["EMAIL"] or not r["APC Gender"] or not r["APC Date of Birth"] or not r["APC INEC ID"])
    }
    if db and need_ids:
        enrich = _load_db_enrichment(db, need_ids)
        for r in raw_records:
            info = enrich.get(r["APC Member ID"])
            if not info:
                continue
            if not r["EMAIL"] and info.get("email"):
                r["EMAIL"] = info["email"]
            if not r["APC Gender"] and info.get("gender"):
                r["APC Gender"] = info["gender"]
            if not r["APC Date of Birth"] and info.get("date_of_birth"):
                r["APC Date of Birth"] = info["date_of_birth"]
            if not r["APC INEC ID"] and info.get("inec_id"):
                r["APC INEC ID"] = info["inec_id"]
            if not r["APC Polling Unit"] and info.get("polling_unit"):
                r["APC Polling Unit"] = info["polling_unit"]

    # Sort cleanly by WARD -> PU -> priority (Confirmed before Possible) -> APC Polling Unit -> NAME
    raw_records.sort(
        key=lambda r: (
            (r["WARD"] or "").upper(),
            _sort_pu_key(r["PU"]),
            r["_priority"],
            (r["APC Polling Unit"] or "").upper(),
            (r["NAME"] or "").upper(),
        )
    )
    return raw_records


def select_max_per_pu(records: list[dict[str, Any]], max_per_pu: int = 14) -> list[dict[str, Any]]:
    """Keep at most max_per_pu members per (WARD, PU), preferring confirmed matches first."""
    if max_per_pu <= 0:
        return list(records)
    counts: dict[tuple[str, str], int] = defaultdict(int)
    selected: list[dict[str, Any]] = []
    for rec in records:
        ward_k = (rec["WARD"] or "").strip().upper()
        pu_k = (rec["PU"] or rec["APC Polling Unit"] or "").strip().upper()
        key = (ward_k, pu_k)
        if counts[key] < max_per_pu:
            counts[key] += 1
            selected.append(rec)
    return selected


def export_formatted_lga_workbook(
    lga_name: str,
    source_path: Path,
    output_path: Path,
    max_per_pu: int = 14,
    db: Optional[DatabaseManager] = None,
) -> dict[str, Any]:
    """Export 2-sheet formatted Excel workbook for one LGA: Complete Matches + Max N Per PU."""
    records = load_combined_lga_matches(lga_name, source_path, db=db)
    capped = select_max_per_pu(records, max_per_pu=max_per_pu)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    wb = openpyxl.Workbook()
    default_ws = wb.active

    header_fill = PatternFill(start_color="0B5D3B", end_color="0B5D3B", fill_type="solid")
    header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    body_font = Font(name="Calibri", size=10, color="111827")
    thin_border = Border(
        left=Side(style="thin", color="D1D5DB"),
        right=Side(style="thin", color="D1D5DB"),
        top=Side(style="thin", color="D1D5DB"),
        bottom=Side(style="thin", color="D1D5DB"),
    )

    def _write_sheet(title: str, rows: list[dict[str, Any]]) -> None:
        ws = wb.create_sheet(title=title[:31])
        ws.freeze_panes = "A2"
        for ci, h in enumerate(FORMATTED_HEADERS, start=1):
            c = ws.cell(row=1, column=ci, value=h)
            c.font = header_font
            c.fill = header_fill
            c.alignment = Alignment(horizontal="left", vertical="center")
            c.border = thin_border
        ws.row_dimensions[1].height = 24

        max_lens = [len(h) for h in FORMATTED_HEADERS]
        for sn, rec in enumerate(rows, start=1):
            row_vals = [sn] + [rec.get(h, "") for h in FORMATTED_HEADERS[1:]]
            for ci, val in enumerate(row_vals, start=1):
                cell = ws.cell(row=sn + 1, column=ci, value=val)
                cell.font = body_font
                cell.border = thin_border
                if val is not None:
                    max_lens[ci - 1] = max(max_lens[ci - 1], min(len(str(val)), 42))

        for ci, length in enumerate(max_lens, start=1):
            ws.column_dimensions[get_column_letter(ci)].width = max(10, min(length + 4, 44))
        last_col = get_column_letter(len(FORMATTED_HEADERS))
        ws.auto_filter.ref = f"A1:{last_col}{max(1, len(rows) + 1)}"

    _write_sheet("Complete Matches", records)
    _write_sheet(f"Max {max_per_pu} Per PU", capped)
    wb.remove(default_ws)
    wb.save(str(output_path))

    emails_count = sum(1 for r in records if r.get("EMAIL"))
    return {
        "lga": lga_name,
        "output_path": output_path,
        "complete_count": len(records),
        "capped_count": len(capped),
        "emails_count": emails_count,
    }


def export_all_lgas_formatted_zip(
    lga_files: dict[str, Path],
    dest_zip: Path,
    staging_dir: Path,
    max_per_pu: int = 14,
    db: Optional[DatabaseManager] = None,
    on_progress: Optional[Callable[[int, str], None]] = None,
) -> dict[str, Any]:
    """Generate formatted 2-sheet workbooks for all discovered LGAs and package into one ZIP."""
    staging_dir.mkdir(parents=True, exist_ok=True)
    dest_zip.parent.mkdir(parents=True, exist_ok=True)

    total = max(1, len(lga_files))
    total_complete = 0
    total_capped = 0
    created_files: list[Path] = []

    for idx, (lga, src_path) in enumerate(sorted(lga_files.items()), start=1):
        if on_progress:
            pct = int(((idx - 1) / total) * 88) + 2
            on_progress(pct, f"Formatting {lga} ({idx}/{total})...")
        safe_lga = re.sub(r"[^A-Z0-9_-]+", "_", lga.upper())
        out_xlsx = staging_dir / f"{safe_lga}_APC_Matched_Complete_and_Max{max_per_pu}.xlsx"
        res = export_formatted_lga_workbook(
            lga_name=lga,
            source_path=src_path,
            output_path=out_xlsx,
            max_per_pu=max_per_pu,
            db=db,
        )
        total_complete += res["complete_count"]
        total_capped += res["capped_count"]
        created_files.append(out_xlsx)

    if on_progress:
        on_progress(92, f"Packaging {len(created_files)} LGA workbooks into {dest_zip.name}...")
    with zipfile.ZipFile(dest_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for p in created_files:
            zf.write(p, arcname=p.name)

    if on_progress:
        on_progress(100, "All LGA formatted workbooks ready.")
    return {
        "zip_path": dest_zip,
        "lga_count": len(created_files),
        "total_complete": total_complete,
        "total_capped": total_capped,
    }
