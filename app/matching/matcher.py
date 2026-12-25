"""Normalized multi-signal member matching engine and Excel report generator.

Cross-matches uploaded Excel/CSV member lists against the extracted APC SQLite database
using Account Number, Phone Number, Exact Name (with LGA/Ward disambiguation), and
optional high-similarity Fuzzy Name matching (separated for human review).
"""

from __future__ import annotations

import csv
import difflib
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from app.models.member import utc_now_iso
from app.storage.database import DatabaseManager


# ---- Normalization Helpers ----

_NON_DIGIT_RE = re.compile(r"\D+")
_NON_ALNUM_SPACE_RE = re.compile(r"[^A-Z0-9\s]+")
_MULTI_SPACE_RE = re.compile(r"\s+")


def normalize_phone(raw: Any) -> str:
    """Normalize Nigerian phone numbers to 11-digit 0XXXXXXXXXX format (or empty if invalid)."""
    if raw is None:
        return ""
    text = str(raw).strip()
    if text.endswith(".0") and text[:-2].isdigit():
        text = text[:-2]
    digits = _NON_DIGIT_RE.sub("", text)
    if not digits:
        return ""
    if len(digits) == 13 and digits.startswith("234"):
        digits = "0" + digits[3:]
    elif len(digits) == 12 and digits.startswith("2340"):
        digits = digits[3:]
    elif len(digits) == 10 and digits[0] in ("7", "8", "9"):
        digits = "0" + digits
    elif len(digits) > 11 and digits.startswith("00234"):
        digits = "0" + digits[5:]
    return digits if len(digits) >= 10 else ""


def normalize_account(raw: Any) -> str:
    """Normalize bank account number to digits only (minimum 9 digits to avoid noise)."""
    if raw is None:
        return ""
    text = str(raw).strip()
    if text.endswith(".0") and text[:-2].isdigit():
        text = text[:-2]
    digits = _NON_DIGIT_RE.sub("", text)
    return digits if len(digits) >= 9 else ""


def normalize_name(raw: Any) -> str:
    """Uppercase, strip punctuation, and collapse whitespace."""
    if raw is None:
        return ""
    s = str(raw).strip().upper()
    s = _NON_ALNUM_SPACE_RE.sub(" ", s)
    s = _MULTI_SPACE_RE.sub(" ", s).strip()
    return s


def name_token_key(norm_name: str) -> str:
    """Order-independent sorted token key so 'MUSA IBRAHIM' matches 'IBRAHIM MUSA'."""
    if not norm_name:
        return ""
    tokens = sorted(t for t in norm_name.split(" ") if t)
    return " ".join(tokens)


def normalize_geo(raw: Any) -> str:
    if raw is None:
        return ""
    return _MULTI_SPACE_RE.sub(" ", str(raw).strip().upper().replace("-", " "))


# ---- Data Structures ----

@dataclass
class ApcMemberLite:
    member_id: str
    full_name: str
    norm_name: str
    token_key: str
    gender: str
    date_of_birth: str
    phone: str
    norm_phone: str
    alt_phone: str
    norm_alt_phone: str
    email: str
    occupation: str
    inec_id: str
    account_number: str
    norm_account: str
    bank: str
    lga: str
    norm_lga: str
    ward: str
    norm_ward: str
    polling_unit: str


@dataclass
class ColumnMapping:
    name_col: Optional[str] = None
    phone_col: Optional[str] = None
    account_col: Optional[str] = None
    lga_col: Optional[str] = None
    ward_col: Optional[str] = None
    member_id_col: Optional[str] = None


@dataclass
class MatchRowResult:
    row_index: int
    source_data: dict[str, Any]
    category: str  # "MATCHED" | "POSSIBLE" | "UNMATCHED"
    match_type: str  # e.g. "Account + Phone + Name", "Phone + Name", "Exact Name (Same Ward)", "Fuzzy Name"
    confidence: str  # "HIGH" | "MEDIUM" | "REVIEW" | "NONE"
    similarity: float = 0.0
    candidate_count: int = 0
    matched_member: Optional[ApcMemberLite] = None


@dataclass
class MatchReport:
    source_path: str
    sheet_name: str
    source_headers: list[str]
    scope_lga: str
    generated_at: str
    total_uploaded: int
    source_files: list[str] = field(default_factory=list)
    matched: list[MatchRowResult] = field(default_factory=list)
    possible: list[MatchRowResult] = field(default_factory=list)
    unmatched: list[MatchRowResult] = field(default_factory=list)
    match_type_counts: dict[str, int] = field(default_factory=dict)
    ward_summary: list[dict[str, Any]] = field(default_factory=list)
    file_summary: list[dict[str, Any]] = field(default_factory=list)


# ---- File Inspection & Column Auto-Detection ----

def inspect_spreadsheet(file_path: Path) -> tuple[list[str], dict[str, list[str]]]:
    """Return (sheet_names, {sheet_name: headers}) for an Excel or CSV file."""
    suffix = file_path.suffix.lower()
    if suffix == ".csv":
        with file_path.open("r", encoding="utf-8-sig", newline="") as fh:
            reader = csv.reader(fh)
            headers = [str(h or "").strip() for h in next(reader, [])]
        return ["CSV"], {"CSV": headers}

    wb = openpyxl.load_workbook(str(file_path), read_only=True, data_only=True)
    try:
        sheet_names = list(wb.sheetnames)
        headers_by_sheet: dict[str, list[str]] = {}
        for sname in sheet_names:
            ws = wb[sname]
            first_row = next(ws.iter_rows(min_row=1, max_row=1, values_only=True), ())
            headers_by_sheet[sname] = [
                str(v).strip() if v is not None else "" for v in first_row
            ]
        return sheet_names, headers_by_sheet
    finally:
        wb.close()


def auto_detect_columns(headers: list[str]) -> ColumnMapping:
    """Heuristically map common column header names to matching fields."""
    mapping = ColumnMapping()
    clean = [(h, h.strip().lower()) for h in headers if h and h.strip()]

    def _find(*patterns: str, exclude: tuple[str, ...] = ()) -> Optional[str]:
        for orig, low in clean:
            if any(ex in low for ex in exclude):
                continue
            if any(p in low for p in patterns):
                return orig
        return None

    mapping.name_col = _find("full name", "fullname", "member name", "name", exclude=("bank", "account", "ward", "lga"))
    mapping.phone_col = _find("phone", "mobile", "gsm", "tel")
    mapping.account_col = _find("account number", "account no", "acct no", "acct", "account", exclude=("name",))
    mapping.lga_col = _find("lga", "local gov")
    mapping.ward_col = _find("ward")
    mapping.member_id_col = _find("member id", "membership id", "apc id")
    return mapping


def load_source_rows(file_path: Path, sheet_name: Optional[str] = None) -> tuple[list[str], list[dict[str, Any]]]:
    """Load all non-empty data rows from Excel (.xlsx) or CSV."""
    suffix = file_path.suffix.lower()
    if suffix == ".csv":
        with file_path.open("r", encoding="utf-8-sig", newline="") as fh:
            reader = csv.DictReader(fh)
            headers = list(reader.fieldnames or [])
            rows = [dict(r) for r in reader if any(str(v or "").strip() for v in r.values())]
        return headers, rows

    wb = openpyxl.load_workbook(str(file_path), read_only=True, data_only=True)
    try:
        target_sheet = sheet_name if (sheet_name and sheet_name in wb.sheetnames) else wb.sheetnames[0]
        ws = wb[target_sheet]
        row_iter = ws.iter_rows(values_only=True)
        raw_headers = next(row_iter, ())
        headers: list[str] = []
        used_h: set[str] = set()
        for idx, h in enumerate(raw_headers):
            base = str(h).strip() if h is not None and str(h).strip() else f"Column_{idx + 1}"
            name = base
            c = 2
            while name in used_h:
                name = f"{base}_{c}"
                c += 1
            used_h.add(name)
            headers.append(name)

        rows: list[dict[str, Any]] = []
        for raw_row in row_iter:
            if not any(v is not None and str(v).strip() != "" for v in raw_row):
                continue
            row_dict = {
                headers[i]: (raw_row[i] if i < len(raw_row) else None)
                for i in range(len(headers))
            }
            rows.append(row_dict)
        return headers, rows
    finally:
        wb.close()


# ---- Matching Engine ----

class MemberMatcher:
    """Matches uploaded Excel/CSV records against extracted APC members in SQLite."""

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db

    def _load_apc_index(
        self,
        scope_lga: Optional[str] = None,
        on_progress: Optional[Callable[[int, str], None]] = None,
    ) -> dict[str, Any]:
        """Load deduplicated APC members from SQLite and build fast lookup indexes."""
        if on_progress:
            on_progress(5, "Loading APC membership database into lookup index...")

        clauses = []
        params: list[Any] = []
        if scope_lga and scope_lga.strip().upper() not in ("", "ALL", "ALL LGAS"):
            clauses.append("UPPER(TRIM(lga)) = UPPER(TRIM(?))")
            params.append(scope_lga.strip())
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""

        with self.db._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT member_id, full_name, first_name, middle_name, last_name,
                       gender, date_of_birth, phone, alternate_phone, email,
                       occupation, inec_id, account_number, bank,
                       lga, ward, polling_unit
                FROM members
                {where_sql}
                ORDER BY detail_extracted DESC, extracted_at DESC
                """,
                params,
            ).fetchall()

        by_id: dict[str, ApcMemberLite] = {}
        for r in rows:
            mid = str(r["member_id"] or "").strip()
            if not mid or mid in by_id:
                continue
            full = (r["full_name"] or "").strip()
            if not full:
                full = " ".join(
                    p.strip()
                    for p in (r["first_name"], r["middle_name"], r["last_name"])
                    if p and str(p).strip()
                )
            norm_n = normalize_name(full)
            phone = (r["phone"] or "").strip()
            alt_phone = (r["alternate_phone"] or "").strip()
            acct = (r["account_number"] or "").strip()
            lga_s = (r["lga"] or "").strip()
            ward_s = (r["ward"] or "").strip()
            by_id[mid] = ApcMemberLite(
                member_id=mid,
                full_name=full,
                norm_name=norm_n,
                token_key=name_token_key(norm_n),
                gender=(r["gender"] or "").strip(),
                date_of_birth=(r["date_of_birth"] or "").strip(),
                phone=phone,
                norm_phone=normalize_phone(phone),
                alt_phone=alt_phone,
                norm_alt_phone=normalize_phone(alt_phone),
                email=(r["email"] or "").strip(),
                occupation=(r["occupation"] or "").strip(),
                inec_id=(r["inec_id"] or "").strip(),
                account_number=acct,
                norm_account=normalize_account(acct),
                bank=(r["bank"] or "").strip(),
                lga=lga_s,
                norm_lga=normalize_geo(lga_s),
                ward=ward_s,
                norm_ward=normalize_geo(ward_s),
                polling_unit=(r["polling_unit"] or "").strip(),
            )

        if on_progress:
            on_progress(20, f"Indexing {len(by_id):,} unique APC members...")

        by_account: dict[str, list[ApcMemberLite]] = defaultdict(list)
        by_phone: dict[str, list[ApcMemberLite]] = defaultdict(list)
        by_token_name: dict[str, list[ApcMemberLite]] = defaultdict(list)
        by_lga_ward_token: dict[tuple[str, str, str], list[ApcMemberLite]] = defaultdict(list)
        by_lga_token: dict[tuple[str, str], list[ApcMemberLite]] = defaultdict(list)

        for m in by_id.values():
            if m.norm_account:
                by_account[m.norm_account].append(m)
            if m.norm_phone:
                by_phone[m.norm_phone].append(m)
            if m.norm_alt_phone and m.norm_alt_phone != m.norm_phone:
                by_phone[m.norm_alt_phone].append(m)
            if m.token_key:
                by_token_name[m.token_key].append(m)
                for tok in m.norm_name.split(" "):
                    if len(tok) >= 3:
                        if m.norm_lga and m.norm_ward:
                            by_lga_ward_token[(m.norm_lga, m.norm_ward, tok)].append(m)
                        if m.norm_lga:
                            by_lga_token[(m.norm_lga, tok)].append(m)

        return {
            "total_apc": len(by_id),
            "by_id": by_id,
            "by_account": by_account,
            "by_phone": by_phone,
            "by_token_name": by_token_name,
            "by_lga_ward_token": by_lga_ward_token,
            "by_lga_token": by_lga_token,
        }

    @staticmethod
    def _pick_best_candidate(
        candidates: list[ApcMemberLite],
        src_norm_name: str,
        src_lga: str,
        src_ward: str,
    ) -> tuple[ApcMemberLite, float]:
        """Rank candidates preferring same-ward, same-LGA, and highest name similarity."""
        best = candidates[0]
        best_score = -1.0
        best_sim = 0.0
        for c in candidates:
            sim = (
                difflib.SequenceMatcher(None, src_norm_name, c.norm_name).ratio()
                if (src_norm_name and c.norm_name)
                else 0.0
            )
            geo_bonus = 0.0
            if src_lga and c.norm_lga == src_lga:
                geo_bonus += 0.35
                if src_ward and c.norm_ward == src_ward:
                    geo_bonus += 0.35
            score = sim + geo_bonus
            if score > best_score:
                best_score = score
                best = c
                best_sim = sim
        return best, best_sim

    def match_file(
        self,
        file_path: Path,
        sheet_name: Optional[str] = None,
        column_mapping: Optional[ColumnMapping] = None,
        scope_lga: Optional[str] = None,
        include_fuzzy_names: bool = True,
        fuzzy_threshold: float = 0.85,
        on_progress: Optional[Callable[[int, str], None]] = None,
    ) -> MatchReport:
        """Run full matching of a single uploaded Excel/CSV file against the APC database."""
        return self.match_multiple_files(
            file_paths=[file_path],
            sheet_name_override=sheet_name,
            column_mapping_override=column_mapping,
            scope_lga=scope_lga,
            include_fuzzy_names=include_fuzzy_names,
            fuzzy_threshold=fuzzy_threshold,
            on_progress=on_progress,
        )

    def match_multiple_files(
        self,
        file_paths: list[Path],
        sheet_name_override: Optional[str] = None,
        column_mapping_override: Optional[ColumnMapping] = None,
        scope_lga: Optional[str] = None,
        include_fuzzy_names: bool = True,
        fuzzy_threshold: float = 0.85,
        on_progress: Optional[Callable[[int, str], None]] = None,
    ) -> MatchReport:
        """Match one or multiple LGA Excel/CSV files against the APC database in a single pass."""
        if not file_paths:
            raise ValueError("At least one Excel or CSV file must be provided.")

        multi_mode = len(file_paths) > 1
        index = self._load_apc_index(scope_lga=scope_lga, on_progress=on_progress)
        by_id: dict[str, ApcMemberLite] = index["by_id"]
        by_account: dict[str, list[ApcMemberLite]] = index["by_account"]
        by_phone: dict[str, list[ApcMemberLite]] = index["by_phone"]
        by_token_name: dict[str, list[ApcMemberLite]] = index["by_token_name"]
        by_lga_ward_token: dict[tuple[str, str, str], list[ApcMemberLite]] = index["by_lga_ward_token"]
        by_lga_token: dict[tuple[str, str], list[ApcMemberLite]] = index["by_lga_token"]

        # Load all files first so we have unified headers & accurate total row count
        loaded_files: list[tuple[Path, str, list[str], ColumnMapping, list[dict[str, Any]]]] = []
        unified_headers: list[str] = ["Source File"] if multi_mode else []
        seen_headers: set[str] = set(unified_headers)
        total_all_rows = 0

        for f_idx, fpath in enumerate(file_paths, start=1):
            if on_progress:
                on_progress(20 + int((f_idx / len(file_paths)) * 10), f"Reading {fpath.name}...")
            use_sheet = sheet_name_override if (not multi_mode and sheet_name_override) else None
            headers, rows = load_source_rows(fpath, sheet_name=use_sheet)
            eff_sheet = use_sheet or (
                "CSV" if fpath.suffix.lower() == ".csv" else inspect_spreadsheet(fpath)[0][0]
            )
            mapping = (
                column_mapping_override
                if (not multi_mode and column_mapping_override is not None)
                else auto_detect_columns(headers)
            )
            for h in headers:
                if h not in seen_headers:
                    seen_headers.add(h)
                    unified_headers.append(h)
            loaded_files.append((fpath, eff_sheet, headers, mapping, rows))
            total_all_rows += len(rows)

        report = MatchReport(
            source_path=str(file_paths[0]) if not multi_mode else f"{len(file_paths)} files",
            sheet_name=loaded_files[0][1] if not multi_mode else "Multiple Sheets",
            source_headers=unified_headers,
            scope_lga=scope_lga or "All Extracted LGAs",
            generated_at=utc_now_iso(),
            total_uploaded=total_all_rows,
            source_files=[p.name for p in file_paths],
        )

        match_type_counter: Counter[str] = Counter()
        ward_stats: dict[str, dict[str, int]] = defaultdict(
            lambda: {"uploaded": 0, "matched": 0, "possible": 0, "unmatched": 0}
        )

        global_row_idx = 0
        denom_rows = max(1, total_all_rows)

        for fpath, _eff_sheet, _headers, mapping, rows in loaded_files:
            f_matched = 0
            f_possible = 0
            f_unmatched = 0

            for row in rows:
                global_row_idx += 1
                if on_progress and (global_row_idx % 200 == 0 or global_row_idx == total_all_rows):
                    pct = 30 + int((global_row_idx / denom_rows) * 65)
                    on_progress(pct, f"Matching {fpath.name}: row {global_row_idx:,} / {total_all_rows:,}...")

                row_out = dict(row)
                if multi_mode:
                    row_out["Source File"] = fpath.name

                src_name_raw = row.get(mapping.name_col) if mapping.name_col else None
                src_phone_raw = row.get(mapping.phone_col) if mapping.phone_col else None
                src_acct_raw = row.get(mapping.account_col) if mapping.account_col else None
                src_lga_raw = row.get(mapping.lga_col) if mapping.lga_col else None
                src_ward_raw = row.get(mapping.ward_col) if mapping.ward_col else None
                src_mid_raw = row.get(mapping.member_id_col) if mapping.member_id_col else None

                src_norm_name = normalize_name(src_name_raw)
                src_token_key = name_token_key(src_norm_name)
                src_phone = normalize_phone(src_phone_raw)
                src_acct = normalize_account(src_acct_raw)
                src_lga = normalize_geo(src_lga_raw)
                src_ward = normalize_geo(src_ward_raw)
                src_mid = str(src_mid_raw or "").strip()

                raw_ward = str(src_ward_raw or "Unspecified").strip() or "Unspecified"
                ward_label = f"{src_lga or fpath.stem} — {raw_ward}" if multi_mode else raw_ward
                ward_stats[ward_label]["uploaded"] += 1

                # Tier 0: Direct Member ID match
                if src_mid and src_mid in by_id:
                    m = by_id[src_mid]
                    res = MatchRowResult(
                        row_index=global_row_idx,
                        source_data=row_out,
                        category="MATCHED",
                        match_type="Member ID",
                        confidence="HIGH",
                        similarity=1.0,
                        candidate_count=1,
                        matched_member=m,
                    )
                    report.matched.append(res)
                    match_type_counter[res.match_type] += 1
                    ward_stats[ward_label]["matched"] += 1
                    f_matched += 1
                    continue

                # Tier 1 & 2: Strong identifier matches (Account Number & Phone Number)
                acct_cands = by_account.get(src_acct, []) if src_acct else []
                phone_cands = by_phone.get(src_phone, []) if src_phone else []

                if acct_cands or phone_cands:
                    combined_map: dict[str, ApcMemberLite] = {}
                    for c in acct_cands:
                        combined_map[c.member_id] = c
                    for c in phone_cands:
                        combined_map[c.member_id] = c
                    combined = list(combined_map.values())
                    best, name_sim = self._pick_best_candidate(combined, src_norm_name, src_lga, src_ward)

                    signals: list[str] = []
                    if src_acct and best.norm_account == src_acct:
                        signals.append("Account")
                    if src_phone and (best.norm_phone == src_phone or best.norm_alt_phone == src_phone):
                        signals.append("Phone")
                    if src_token_key and (best.token_key == src_token_key or name_sim >= 0.85):
                        signals.append("Name")

                    m_type = " + ".join(signals) if signals else "Identifier"
                    conf = "HIGH" if (len(signals) >= 2 or "Account" in signals or "Phone" in signals) else "MEDIUM"
                    res = MatchRowResult(
                        row_index=global_row_idx,
                        source_data=row_out,
                        category="MATCHED",
                        match_type=m_type,
                        confidence=conf,
                        similarity=round(name_sim, 3),
                        candidate_count=len(combined),
                        matched_member=best,
                    )
                    report.matched.append(res)
                    match_type_counter[res.match_type] += 1
                    ward_stats[ward_label]["matched"] += 1
                    f_matched += 1
                    continue

                # Tier 3: Exact Normalized Name Match (order-independent)
                name_cands = by_token_name.get(src_token_key, []) if src_token_key else []
                if name_cands:
                    same_lga = [c for c in name_cands if src_lga and c.norm_lga == src_lga]
                    same_ward = [c for c in same_lga if src_ward and c.norm_ward == src_ward]

                    if same_ward:
                        best = same_ward[0]
                        is_single = len(same_ward) == 1
                        res = MatchRowResult(
                            row_index=global_row_idx,
                            source_data=row_out,
                            category="MATCHED",
                            match_type="Exact Name (Same Ward)" if is_single else "Exact Name (Same Ward, Multiple)",
                            confidence="HIGH" if is_single else "MEDIUM",
                            similarity=1.0,
                            candidate_count=len(same_ward),
                            matched_member=best,
                        )
                        report.matched.append(res)
                        match_type_counter[res.match_type] += 1
                        ward_stats[ward_label]["matched"] += 1
                        f_matched += 1
                        continue

                    if same_lga:
                        best = same_lga[0]
                        res = MatchRowResult(
                            row_index=global_row_idx,
                            source_data=row_out,
                            category="MATCHED",
                            match_type="Exact Name (Same LGA)",
                            confidence="MEDIUM",
                            similarity=1.0,
                            candidate_count=len(same_lga),
                            matched_member=best,
                        )
                        report.matched.append(res)
                        match_type_counter[res.match_type] += 1
                        ward_stats[ward_label]["matched"] += 1
                        f_matched += 1
                        continue

                    if not src_lga and len(name_cands) == 1:
                        res = MatchRowResult(
                            row_index=global_row_idx,
                            source_data=row_out,
                            category="MATCHED",
                            match_type="Exact Name",
                            confidence="MEDIUM",
                            similarity=1.0,
                            candidate_count=1,
                            matched_member=name_cands[0],
                        )
                        report.matched.append(res)
                        match_type_counter[res.match_type] += 1
                        ward_stats[ward_label]["matched"] += 1
                        f_matched += 1
                        continue

                    res = MatchRowResult(
                        row_index=global_row_idx,
                        source_data=row_out,
                        category="POSSIBLE",
                        match_type="Exact Name (Other LGA / Ambiguous)",
                        confidence="REVIEW",
                        similarity=1.0,
                        candidate_count=len(name_cands),
                        matched_member=name_cands[0],
                    )
                    report.possible.append(res)
                    match_type_counter[res.match_type] += 1
                    ward_stats[ward_label]["possible"] += 1
                    f_possible += 1
                    continue

                # Tier 4: Optional High-Similarity Fuzzy Name Match
                if include_fuzzy_names and src_norm_name and src_lga:
                    tokens = [t for t in src_norm_name.split(" ") if len(t) >= 3]
                    pool_map: dict[str, ApcMemberLite] = {}
                    if src_ward:
                        for tok in tokens:
                            for c in by_lga_ward_token.get((src_lga, src_ward, tok), ()):
                                pool_map[c.member_id] = c
                    if not pool_map:
                        for tok in tokens:
                            for c in by_lga_token.get((src_lga, tok), ()):
                                pool_map[c.member_id] = c

                    best_fuzzy: Optional[ApcMemberLite] = None
                    best_ratio = 0.0
                    for cand in pool_map.values():
                        ratio = difflib.SequenceMatcher(None, src_norm_name, cand.norm_name).ratio()
                        if ratio > best_ratio:
                            best_ratio = ratio
                            best_fuzzy = cand
                        t_ratio = difflib.SequenceMatcher(None, src_token_key, cand.token_key).ratio()
                        if t_ratio > best_ratio:
                            best_ratio = t_ratio
                            best_fuzzy = cand

                    if best_fuzzy is not None and best_ratio >= fuzzy_threshold:
                        same_w = src_ward and best_fuzzy.norm_ward == src_ward
                        res = MatchRowResult(
                            row_index=global_row_idx,
                            source_data=row_out,
                            category="POSSIBLE",
                            match_type="Possible Name (Same Ward)" if same_w else "Possible Name (Same LGA)",
                            confidence="REVIEW",
                            similarity=round(best_ratio, 3),
                            candidate_count=1,
                            matched_member=best_fuzzy,
                        )
                        report.possible.append(res)
                        match_type_counter[res.match_type] += 1
                        ward_stats[ward_label]["possible"] += 1
                        f_possible += 1
                        continue

                # Unmatched
                res = MatchRowResult(
                    row_index=global_row_idx,
                    source_data=row_out,
                    category="UNMATCHED",
                    match_type="No Match",
                    confidence="NONE",
                )
                report.unmatched.append(res)
                match_type_counter["Unmatched"] += 1
                ward_stats[ward_label]["unmatched"] += 1
                f_unmatched += 1

            report.file_summary.append(
                {
                    "file": fpath.name,
                    "uploaded": len(rows),
                    "matched": f_matched,
                    "possible": f_possible,
                    "unmatched": f_unmatched,
                    "match_pct": round((f_matched / max(1, len(rows))) * 100.0, 1),
                }
            )

        report.match_type_counts = dict(match_type_counter)
        report.ward_summary = [
            {
                "ward": w,
                "uploaded": s["uploaded"],
                "matched": s["matched"],
                "possible": s["possible"],
                "unmatched": s["unmatched"],
                "match_pct": round((s["matched"] / max(1, s["uploaded"])) * 100.0, 1),
            }
            for w, s in sorted(ward_stats.items())
        ]
        if on_progress:
            on_progress(100, "Matching complete.")
        return report

    def export_match_report_excel(
        self,
        report: MatchReport,
        output_path: Path,
        on_progress: Optional[Callable[[int, str], None]] = None,
    ) -> Path:
        """Export formatted Excel workbook with Summary, Matched, Possible, and Unmatched sheets."""
        if on_progress:
            on_progress(5, "Building matched Excel report...")
        output_path.parent.mkdir(parents=True, exist_ok=True)

        header_fill = PatternFill(start_color="0B5D3B", end_color="0B5D3B", fill_type="solid")
        sub_fill = PatternFill(start_color="E8F3EE", end_color="E8F3EE", fill_type="solid")
        total_fill = PatternFill(start_color="DCFCE7", end_color="DCFCE7", fill_type="solid")
        review_fill = PatternFill(start_color="FEF3C7", end_color="FEF3C7", fill_type="solid")
        unmatched_fill = PatternFill(start_color="FEE2E2", end_color="FEE2E2", fill_type="solid")
        header_font = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
        title_font = Font(name="Calibri", size=14, bold=True, color="0B5D3B")
        section_font = Font(name="Calibri", size=11, bold=True, color="0B5D3B")
        bold_font = Font(name="Calibri", size=10, bold=True, color="111827")
        body_font = Font(name="Calibri", size=10, color="1F2937")
        thin_border = Border(
            left=Side(style="thin", color="D1D5DB"),
            right=Side(style="thin", color="D1D5DB"),
            top=Side(style="thin", color="D1D5DB"),
            bottom=Side(style="thin", color="D1D5DB"),
        )

        wb = openpyxl.Workbook()
        ws_sum = wb.active
        ws_sum.title = "Summary"

        # 1. Summary Sheet
        ws_sum["A1"] = "APC Membership Data Matching Report — Summary"
        ws_sum["A1"].font = title_font
        ws_sum.merge_cells("A1:E1")

        tot = report.total_uploaded
        m_cnt = len(report.matched)
        p_cnt = len(report.possible)
        u_cnt = len(report.unmatched)
        m_pct = f"{(m_cnt / max(1, tot)) * 100.0:.1f}%"
        p_pct = f"{(p_cnt / max(1, tot)) * 100.0:.1f}%"
        u_pct = f"{(u_cnt / max(1, tot)) * 100.0:.1f}%"

        meta_rows = [
            (
                "Source File(s)",
                ", ".join(report.source_files) if report.source_files else Path(report.source_path).name,
                "",
            ),
            ("Source Sheet", report.sheet_name, ""),
            ("APC Database Scope", report.scope_lga, ""),
            ("Generated At", report.generated_at, ""),
            ("Total Uploaded Rows", tot, "100.0%"),
            ("Confirmed Matched (With APC Member ID)", m_cnt, m_pct),
            ("Possible Matches (Needs Review)", p_cnt, p_pct),
            ("Unmatched (Not Found in APC DB)", u_cnt, u_pct),
        ]
        for r_i, (lbl, val, pct) in enumerate(meta_rows, start=3):
            c1 = ws_sum.cell(row=r_i, column=1, value=lbl)
            c2 = ws_sum.cell(row=r_i, column=2, value=val)
            c3 = ws_sum.cell(row=r_i, column=3, value=pct)
            c1.font = bold_font
            c1.fill = sub_fill
            c2.font = body_font
            c3.font = body_font
            for c in (c1, c2, c3):
                c.border = thin_border

        # Match Type Breakdown
        r_cursor = len(meta_rows) + 5
        ws_sum.cell(row=r_cursor, column=1, value="Match Basis Breakdown").font = section_font
        r_cursor += 1
        for ci, h in enumerate(("Match Type", "Count", "Share (%)"), start=1):
            hc = ws_sum.cell(row=r_cursor, column=ci, value=h)
            hc.font = header_font
            hc.fill = header_fill
            hc.border = thin_border
        r_cursor += 1
        for m_type, cnt in sorted(report.match_type_counts.items(), key=lambda kv: -kv[1]):
            vals = [m_type, cnt, f"{(cnt / max(1, tot)) * 100.0:.1f}%"]
            for ci, v in enumerate(vals, start=1):
                cell = ws_sum.cell(row=r_cursor, column=ci, value=v)
                cell.font = body_font
                cell.border = thin_border
            r_cursor += 1

        # Per-File (Multi-LGA) Summary when multiple files were matched
        if len(report.file_summary) > 1:
            r_cursor += 2
            ws_sum.cell(row=r_cursor, column=1, value="File-by-File (Multi-LGA) Matching Summary").font = section_font
            r_cursor += 1
            for ci, h in enumerate(("Source File", "Uploaded", "Matched", "Possible (Review)", "Unmatched", "Match %"), start=1):
                hc = ws_sum.cell(row=r_cursor, column=ci, value=h)
                hc.font = header_font
                hc.fill = header_fill
                hc.border = thin_border
            r_cursor += 1
            for fs in report.file_summary:
                vals = [fs["file"], fs["uploaded"], fs["matched"], fs["possible"], fs["unmatched"], f"{fs['match_pct']:.1f}%"]
                for ci, v in enumerate(vals, start=1):
                    cell = ws_sum.cell(row=r_cursor, column=ci, value=v)
                    cell.font = body_font
                    cell.border = thin_border
                r_cursor += 1

        # Ward Breakdown
        r_cursor += 2
        ws_sum.cell(row=r_cursor, column=1, value="Ward-by-Ward Matching Summary").font = section_font
        r_cursor += 1
        for ci, h in enumerate(("Ward", "Uploaded", "Matched", "Possible (Review)", "Unmatched", "Match %"), start=1):
            hc = ws_sum.cell(row=r_cursor, column=ci, value=h)
            hc.font = header_font
            hc.fill = header_fill
            hc.border = thin_border
        r_cursor += 1
        for w in report.ward_summary:
            vals = [w["ward"], w["uploaded"], w["matched"], w["possible"], w["unmatched"], f"{w['match_pct']:.1f}%"]
            for ci, v in enumerate(vals, start=1):
                cell = ws_sum.cell(row=r_cursor, column=ci, value=v)
                cell.font = body_font
                cell.border = thin_border
            r_cursor += 1
        # Grand Total row
        gt_vals = ["GRAND TOTAL", tot, m_cnt, p_cnt, u_cnt, m_pct]
        for ci, v in enumerate(gt_vals, start=1):
            cell = ws_sum.cell(row=r_cursor, column=ci, value=v)
            cell.font = bold_font
            cell.fill = total_fill
            cell.border = thin_border

        for col_i, width in enumerate((38, 22, 16, 18, 16, 14), start=1):
            ws_sum.column_dimensions[get_column_letter(col_i)].width = width

        # Helper for writing result sheets
        apc_extra_headers = [
            "APC Member ID",
            "APC Full Name",
            "APC Gender",
            "APC Date of Birth",
            "APC Phone",
            "APC Alternate Phone",
            "APC Email",
            "APC Occupation",
            "APC INEC ID",
            "APC Account Number",
            "APC Bank",
            "APC LGA",
            "APC Ward",
            "APC Polling Unit",
            "Match Type",
            "Confidence",
            "Name Similarity",
            "Candidates",
        ]

        def _write_result_sheet(
            title: str,
            items: list[MatchRowResult],
            include_apc_cols: bool,
            accent_fill: Optional[PatternFill] = None,
        ) -> None:
            ws = wb.create_sheet(title=title)
            ws.freeze_panes = "A2"
            all_headers = list(report.source_headers) + (apc_extra_headers if include_apc_cols else ["Match Status"])
            for ci, h in enumerate(all_headers, start=1):
                hc = ws.cell(row=1, column=ci, value=h)
                hc.font = header_font
                hc.fill = header_fill
                hc.alignment = Alignment(horizontal="left", vertical="center")
                hc.border = thin_border
            ws.row_dimensions[1].height = 22

            max_lens = [len(str(h)) for h in all_headers]
            for ri, item in enumerate(items, start=2):
                row_vals = [item.source_data.get(h, "") for h in report.source_headers]
                if include_apc_cols:
                    m = item.matched_member
                    row_vals.extend([
                        m.member_id if m else "",
                        m.full_name if m else "",
                        m.gender if m else "",
                        m.date_of_birth if m else "",
                        m.phone if m else "",
                        m.alt_phone if m else "",
                        m.email if m else "",
                        m.occupation if m else "",
                        m.inec_id if m else "",
                        m.account_number if m else "",
                        m.bank if m else "",
                        m.lga if m else "",
                        m.ward if m else "",
                        m.polling_unit if m else "",
                        item.match_type,
                        item.confidence,
                        f"{item.similarity * 100:.0f}%" if item.similarity else "",
                        item.candidate_count,
                    ])
                else:
                    row_vals.append("Unmatched")

                for ci, v in enumerate(row_vals, start=1):
                    cell = ws.cell(row=ri, column=ci, value=v)
                    cell.font = body_font
                    cell.border = thin_border
                    if accent_fill and ci > len(report.source_headers):
                        cell.fill = accent_fill
                    if v is not None:
                        max_lens[ci - 1] = max(max_lens[ci - 1], min(len(str(v)), 42))

            for ci, length in enumerate(max_lens, start=1):
                ws.column_dimensions[get_column_letter(ci)].width = max(12, min(length + 4, 44))
            last_col = get_column_letter(len(all_headers))
            ws.auto_filter.ref = f"A1:{last_col}{max(1, len(items) + 1)}"

        if on_progress:
            on_progress(35, f"Writing {m_cnt:,} Matched Members...")
        _write_result_sheet("Matched Members", report.matched, include_apc_cols=True, accent_fill=sub_fill)

        if on_progress:
            on_progress(65, f"Writing {p_cnt:,} Possible Matches (Review)...")
        _write_result_sheet("Possible Matches (Review)", report.possible, include_apc_cols=True, accent_fill=review_fill)

        if on_progress:
            on_progress(85, f"Writing {u_cnt:,} Unmatched Members...")
        _write_result_sheet("Unmatched Members", report.unmatched, include_apc_cols=False, accent_fill=unmatched_fill)

        if on_progress:
            on_progress(95, f"Saving {output_path.name}...")
        wb.save(str(output_path))
        if on_progress:
            on_progress(100, "Matched Excel report saved.")
        return output_path
