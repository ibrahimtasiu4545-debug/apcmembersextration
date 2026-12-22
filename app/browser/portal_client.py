"""Playwright portal client for APC Membership Administration Portal."""

from __future__ import annotations

import logging
import re
import time
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import urljoin

from playwright.sync_api import Locator, Page, TimeoutError as PlaywrightTimeoutError

from app.browser.playwright_service import PlaywrightService
from app.browser.selectors import PortalSelectors
from app.core.exceptions import (
    AuthenticationError,
    NavigationError,
    PortalConnectionError,
    SessionExpiredError,
    VerificationRequiredError,
)
from app.extraction.concurrency import AdaptiveConcurrencyController
from app.models.member import MemberRecord
from app.models.portal import FilterOptions, PortalStatus
from app.storage.image_manager import ImageManager
from app.storage.photo_pipeline import PhotoPipeline

logger = logging.getLogger("apc_system.portal_client")


class PortalClient:
    """High-level semantic browser automation client for the APC portal."""

    def __init__(
        self,
        browser_service: PlaywrightService,
        selectors: PortalSelectors = PortalSelectors(),
    ) -> None:
        self.browser = browser_service
        self.sel = selectors

    @property
    def page(self) -> Page:
        return self.browser.page

    def _first_visible(self, candidates: tuple[str, ...], timeout_ms: int = 2500) -> Optional[Locator]:
        for css in candidates:
            loc = self.page.locator(css).first
            try:
                if loc.is_visible(timeout=timeout_ms):
                    return loc
            except Exception:
                continue
        return None

    def _has_verification_challenge(self) -> bool:
        for css in self.sel.verification_indicators:
            try:
                if self.page.locator(css).first.is_visible(timeout=500):
                    return True
            except Exception:
                continue
        return False

    def is_authenticated(self) -> bool:
        """Verify authentication by checking actual dashboard/nav elements and URL."""
        current_url = self.page.url.lower()
        if "/login" in current_url:
            # Even if URL has /login, check if dashboard indicators are absent
            for css in self.sel.dashboard_indicators:
                try:
                    if self.page.locator(css).first.is_visible(timeout=800):
                        return True
                except Exception:
                    continue
            return False

        for css in self.sel.dashboard_indicators:
            try:
                if self.page.locator(css).first.is_visible(timeout=1500):
                    return True
            except Exception:
                continue
        return False

    def test_connection(self, login_url: str) -> PortalStatus:
        """Open login_url and verify the portal is reachable and renders a login form."""
        try:
            response = self.page.goto(login_url, wait_until="domcontentloaded", timeout=30_000)
            status_code = response.status if response else 0
            if status_code >= 400:
                return PortalStatus(
                    reachable=False,
                    message=f"Portal returned HTTP {status_code}.",
                    current_url=self.page.url,
                )

            if self._has_verification_challenge():
                return PortalStatus(
                    reachable=True,
                    verification_required=True,
                    message="Portal is reachable, but a verification challenge (CAPTCHA/bot check) is active.",
                    current_url=self.page.url,
                )

            if self.is_authenticated():
                return PortalStatus(
                    reachable=True,
                    authenticated=True,
                    message="Portal is reachable and an active authenticated session was detected.",
                    current_url=self.page.url,
                )

            user_input = self._first_visible(self.sel.username_inputs, timeout_ms=4000)
            pass_input = self._first_visible(self.sel.password_inputs, timeout_ms=2000)
            if user_input and pass_input:
                return PortalStatus(
                    reachable=True,
                    message=f"Portal is reachable (HTTP {status_code}). Login form detected.",
                    current_url=self.page.url,
                )

            return PortalStatus(
                reachable=True,
                message=f"Portal loaded (HTTP {status_code}), but standard login fields were not detected.",
                current_url=self.page.url,
            )
        except PlaywrightTimeoutError as exc:
            raise PortalConnectionError(f"Connection timed out reaching {login_url}") from exc
        except Exception as exc:
            raise PortalConnectionError(f"Unable to reach {login_url}: {exc}") from exc

    def login(
        self,
        login_url: str,
        username: str,
        password: str,
        wait_for_manual_verification: Optional[Callable[[str], bool]] = None,
    ) -> PortalStatus:
        """Perform standard login and verify resulting authenticated dashboard."""
        status = self.test_connection(login_url)
        if not status.reachable:
            raise PortalConnectionError(status.message)

        if status.authenticated:
            self.browser.save_session_state()
            return status

        if status.verification_required:
            if wait_for_manual_verification and wait_for_manual_verification(
                "Verification challenge detected before login. Please complete it in the browser window."
            ):
                if self.is_authenticated():
                    self.browser.save_session_state()
                    return PortalStatus(
                        reachable=True,
                        authenticated=True,
                        message="Authenticated after manual verification.",
                        current_url=self.page.url,
                    )
            raise VerificationRequiredError(
                "Verification challenge requires manual administrator completion."
            )

        user_input = self._first_visible(self.sel.username_inputs, timeout_ms=5000)
        pass_input = self._first_visible(self.sel.password_inputs, timeout_ms=3000)
        submit_btn = self._first_visible(self.sel.login_buttons, timeout_ms=3000)

        if not user_input or not pass_input or not submit_btn:
            raise AuthenticationError(
                "Could not locate username, password, or login submit button on the login page."
            )

        user_input.fill(username)
        pass_input.fill(password)
        submit_btn.click()

        try:
            self.page.wait_for_load_state("networkidle", timeout=15_000)
        except PlaywrightTimeoutError:
            pass

        if self._has_verification_challenge():
            if wait_for_manual_verification and wait_for_manual_verification(
                "CAPTCHA/OTP/2FA detected after login submission. Please complete verification in the browser."
            ):
                if self.is_authenticated():
                    self.browser.save_session_state()
                    return PortalStatus(
                        reachable=True,
                        authenticated=True,
                        message="Authentication succeeded after manual verification.",
                        current_url=self.page.url,
                    )
            raise VerificationRequiredError(
                "Portal requires manual CAPTCHA/OTP/2FA verification."
            )

        if self.is_authenticated():
            self.browser.save_session_state()
            return PortalStatus(
                reachable=True,
                authenticated=True,
                message="Authentication succeeded. Dashboard verified.",
                current_url=self.page.url,
            )

        # Capture any visible error alert text without logging credentials
        error_text = ""
        for err_css in (".alert-danger", ".error", "[role='alert']", ".invalid-feedback"):
            try:
                loc = self.page.locator(err_css).first
                if loc.is_visible(timeout=500):
                    error_text = loc.inner_text().strip()
                    break
            except Exception:
                continue

        raise AuthenticationError(
            error_text or "Authentication failed: dashboard elements were not detected after login."
        )

    def ensure_authenticated(self) -> None:
        if not self.is_authenticated():
            raise SessionExpiredError("Portal session is no longer authenticated.")

    def navigate_to_all_members(self) -> None:
        """Navigate via Members -> All Members on the portal."""
        self.ensure_authenticated()

        # Check if already on All Members
        if "members" in self.page.url.lower() and self._first_visible(self.sel.lga_select, timeout_ms=1000):
            return

        members_loc = self._first_visible(self.sel.members_menu, timeout_ms=5000)
        if not members_loc:
            raise NavigationError("Could not find 'Members' navigation menu.")
        members_loc.click()

        all_members_loc = self._first_visible(self.sel.all_members_link, timeout_ms=4000)
        if all_members_loc:
            all_members_loc.click()
            try:
                self.page.wait_for_load_state("networkidle", timeout=15_000)
            except PlaywrightTimeoutError:
                pass

        # Verify table or filter presence
        if not self.page.locator("table").first.is_visible(timeout=8000):
            raise NavigationError("All Members listing table did not load after navigation.")

    def _read_select_options(self, select_loc: Locator) -> list[str]:
        options = select_loc.locator("option").all()
        values: list[str] = []
        for opt in options:
            text = (opt.inner_text() or "").strip()
            val = (opt.get_attribute("value") or "").strip()
            low = text.lower()
            if not text or val == "" or low in ("select", "all", "-- select --", "choose"):
                continue
            if low.startswith("select ") or low.startswith("all "):
                continue
            values.append(text)
        return values

    def inspect_filter_options(self) -> FilterOptions:
        """Inspect actual State, LGA, Ward, and Page Size options from the live page."""
        self.ensure_authenticated()
        opts = FilterOptions()

        state_sel = self._first_visible(self.sel.state_select, timeout_ms=2000)
        if state_sel:
            opts.states = self._read_select_options(state_sel)

        lga_sel = self._first_visible(self.sel.lga_select, timeout_ms=2000)
        if lga_sel:
            opts.lgas = self._read_select_options(lga_sel)

        ward_sel = self._first_visible(self.sel.ward_select, timeout_ms=2000)
        if ward_sel:
            opts.wards = self._read_select_options(ward_sel)

        size_sel = self._first_visible(self.sel.page_size_select, timeout_ms=2000)
        if size_sel:
            sizes: list[int] = []
            for raw in self._read_select_options(size_sel):
                if raw.isdigit():
                    sizes.append(int(raw))
            if sizes:
                opts.page_sizes = sizes

        return opts

    def _table_snapshot(self) -> tuple[str, str]:
        info_txt = ""
        row0_txt = ""
        try:
            info = self.page.locator("#members-table_info").first
            if info.count() > 0:
                info_txt = (info.inner_text() or "").strip()
        except Exception:
            pass
        try:
            row0 = self.page.locator("table tbody tr").first
            if row0.count() > 0:
                row0_txt = (row0.inner_text() or "").strip()
        except Exception:
            pass
        return info_txt, row0_txt

    def _wait_for_table_ready(
        self,
        prev_snapshot: Optional[tuple[str, str]] = None,
        timeout_sec: float = 12.0,
    ) -> None:
        """Wait for DataTables AJAX reload and DOM update to complete."""
        deadline = time.monotonic() + timeout_sec
        saw_processing = False
        while time.monotonic() < deadline:
            try:
                proc = self.page.locator("#members-table_processing").first
                if proc.count() > 0 and proc.is_visible():
                    saw_processing = True
                    time.sleep(0.2)
                    continue
                elif saw_processing:
                    break
            except Exception:
                pass

            if prev_snapshot is not None:
                curr = self._table_snapshot()
                if curr != prev_snapshot and curr[1] != "":
                    break
            time.sleep(0.15)
        time.sleep(0.15)

    def _is_option_selected(self, select_loc: Locator, target: str) -> bool:
        try:
            current_val = select_loc.input_value()
            if not current_val:
                return False
            selected_opt = select_loc.locator(f"option[value='{current_val}']").first
            if selected_opt.count() > 0:
                text_norm = (selected_opt.inner_text() or "").strip().lower().replace("-", " ")
                target_norm = target.strip().lower().replace("-", " ")
                return text_norm == target_norm
        except Exception:
            pass
        return False

    def _select_option_by_label_ci(self, select_loc: Locator, target: str) -> bool:
        options = select_loc.locator("option").all()
        target_norm = target.strip().lower().replace("-", " ")
        # Pass 1: exact normalized match
        for opt in options:
            text = (opt.inner_text() or "").strip()
            text_norm = text.lower().replace("-", " ")
            if text_norm == target_norm:
                val = opt.get_attribute("value")
                if val is not None:
                    select_loc.select_option(value=val)
                    return True
                select_loc.select_option(label=text)
                return True
        # Pass 2: substring fallback
        for opt in options:
            text = (opt.inner_text() or "").strip()
            text_norm = text.lower().replace("-", " ")
            if target_norm in text_norm:
                val = opt.get_attribute("value")
                if val is not None:
                    select_loc.select_option(value=val)
                    return True
                select_loc.select_option(label=text)
                return True
        return False

    def get_lga_site_total(self, state: str, lga: str) -> Optional[int]:
        """Select State & LGA (with Ward reset to All) and read the portal's exact total record count."""
        self.ensure_authenticated()
        # Reset ward/gender/age filters to All if present so we get the true LGA total
        for sel_candidates in (self.sel.ward_select, self.sel.gender_select, self.sel.age_group_select):
            loc = self._first_visible(sel_candidates, timeout_ms=800)
            if loc:
                try:
                    if loc.input_value():
                        loc.select_option(value="")
                except Exception:
                    pass
        self.apply_filters(state=state, lga=lga, ward=None, gender="", age_group="")
        _, _, total_records = self.get_pagination_info()
        return total_records

    def get_wards_for_lga(self, state: str, lga: str) -> list[str]:
        """Select State & LGA on the portal and read dynamically loaded Wards."""
        self.ensure_authenticated()
        state_sel = self._first_visible(self.sel.state_select, timeout_ms=2000)
        if state_sel and state:
            self._select_option_by_label_ci(state_sel, state)
            time.sleep(0.8)

        lga_sel = self._first_visible(self.sel.lga_select, timeout_ms=3000)
        if not lga_sel:
            raise NavigationError("LGA filter dropdown not found.")
        if not self._select_option_by_label_ci(lga_sel, lga):
            raise NavigationError(f"LGA '{lga}' is not available in the portal filter for this account.")

        # Wait up to 6s for dependent Ward dropdown to populate
        ward_sel = self._first_visible(self.sel.ward_select, timeout_ms=3000)
        if not ward_sel:
            return []
        deadline = time.monotonic() + 6.0
        while time.monotonic() < deadline:
            opts = self._read_select_options(ward_sel)
            if opts:
                return opts
            time.sleep(0.3)
        return self._read_select_options(ward_sel)

    def get_polling_units_for_ward(self, state: str, lga: str, ward: str) -> list[str]:
        """Select State, LGA & Ward on the portal and read dynamically loaded Polling Units."""
        self.apply_filters(state=state, lga=lga, ward=ward)
        time.sleep(0.8)
        pu_sel = self._first_visible(self.sel.polling_unit_select, timeout_ms=2500)
        if not pu_sel:
            return []
        return self._read_select_options(pu_sel)

    def apply_filters(
        self,
        state: str,
        lga: Optional[str] = None,
        ward: Optional[str] = None,
        polling_unit: Optional[str] = None,
        gender: Optional[str] = None,
        age_group: Optional[str] = None,
        page_size: Optional[int] = None,
    ) -> None:
        """Apply State, LGA, Ward, and page size filters and verify table updates."""
        self.ensure_authenticated()

        if page_size:
            size_sel = self._first_visible(self.sel.page_size_select, timeout_ms=1500)
            if size_sel and size_sel.input_value() != str(page_size):
                available = self._read_select_options(size_sel)
                if str(page_size) in available:
                    snap = self._table_snapshot()
                    size_sel.select_option(str(page_size))
                    self._wait_for_table_ready(prev_snapshot=snap)

        state_sel = self._first_visible(self.sel.state_select, timeout_ms=2000)
        if state_sel and state and not self._is_option_selected(state_sel, state):
            snap = self._table_snapshot()
            self._select_option_by_label_ci(state_sel, state)
            self._wait_for_table_ready(prev_snapshot=snap)
            time.sleep(0.35)

        if lga:
            lga_sel = self._first_visible(self.sel.lga_select, timeout_ms=2500)
            if not lga_sel:
                raise NavigationError("LGA filter dropdown not found.")
            if not self._is_option_selected(lga_sel, lga):
                snap = self._table_snapshot()
                if not self._select_option_by_label_ci(lga_sel, lga):
                    raise NavigationError(f"Could not select LGA '{lga}' — check account permissions.")
                self._wait_for_table_ready(prev_snapshot=snap)
                time.sleep(0.35)

        if ward:
            ward_sel = self._first_visible(self.sel.ward_select, timeout_ms=2500)
            if not ward_sel:
                raise NavigationError("Ward filter dropdown not found.")
            if not self._is_option_selected(ward_sel, ward):
                snap = self._table_snapshot()
                if not self._select_option_by_label_ci(ward_sel, ward):
                    raise NavigationError(f"Could not select Ward '{ward}' under LGA '{lga}'.")
                self._wait_for_table_ready(prev_snapshot=snap)
                time.sleep(0.35)

        if gender is not None:
            g_sel = self._first_visible(self.sel.gender_select, timeout_ms=1500)
            if g_sel:
                target_g = gender if gender else "All"
                if not self._is_option_selected(g_sel, target_g):
                    snap = self._table_snapshot()
                    if gender:
                        self._select_option_by_label_ci(g_sel, gender)
                    else:
                        g_sel.select_option(value="")
                    self._wait_for_table_ready(prev_snapshot=snap)

        if age_group is not None:
            a_sel = self._first_visible(self.sel.age_group_select, timeout_ms=1500)
            if a_sel:
                target_a = age_group if age_group else "All"
                if not self._is_option_selected(a_sel, target_a):
                    snap = self._table_snapshot()
                    if age_group:
                        self._select_option_by_label_ci(a_sel, age_group)
                    else:
                        a_sel.select_option(value="")
                    self._wait_for_table_ready(prev_snapshot=snap)

        if polling_unit:
            pu_sel = self._first_visible(self.sel.polling_unit_select, timeout_ms=2500)
            if not pu_sel:
                raise NavigationError("Polling Unit filter dropdown not found.")
            if not self._is_option_selected(pu_sel, polling_unit):
                snap = self._table_snapshot()
                try:
                    with self.page.expect_response(
                        lambda r: "members" in r.url and r.status == 200,
                        timeout=12_000,
                    ):
                        if not self._select_option_by_label_ci(pu_sel, polling_unit):
                            raise NavigationError(
                                f"Could not select Polling Unit '{polling_unit}' under Ward '{ward}'."
                            )
                except PlaywrightTimeoutError:
                    pass
                self._wait_for_table_ready(prev_snapshot=snap)

        # Verify table rows actually reflect the applied LGA/Ward filter
        if lga or ward:
            self._wait_until_rows_match_filter(lga=lga, ward=ward, timeout_sec=10.0)

    def _wait_until_rows_match_filter(
        self,
        lga: Optional[str],
        ward: Optional[str],
        timeout_sec: float = 10.0,
    ) -> None:
        deadline = time.monotonic() + timeout_sec
        target_lga = lga.strip().lower().replace("-", " ") if lga else None
        target_ward = ward.strip().lower().replace("-", " ") if ward else None

        while time.monotonic() < deadline:
            try:
                row0 = self.page.locator("table tbody tr").first
                if row0.count() == 0:
                    return
                txt = (row0.inner_text() or "").strip().lower().replace("-", " ")
                if "no data" in txt or "no matching records" in txt:
                    return
                lga_ok = (target_lga is None) or (target_lga in txt)
                ward_ok = (target_ward is None) or (target_ward in txt)
                if lga_ok and ward_ok:
                    return
            except Exception:
                pass
            time.sleep(0.3)

    def get_pagination_info(self) -> tuple[int, int, Optional[int]]:
        """Return (current_page, total_pages, total_records_if_known)."""
        current_page = 1
        total_pages = 1
        total_records: Optional[int] = None

        # Active page indicator
        for active_css in (".pagination .active", "li.page-item.active", "[aria-current='page']"):
            try:
                loc = self.page.locator(active_css).first
                if loc.is_visible(timeout=500):
                    txt = loc.inner_text().strip()
                    if txt.isdigit():
                        current_page = int(txt)
                        break
            except Exception:
                continue

        # Max numbered page link in pagination
        try:
            page_links = self.page.locator(".pagination a, .pagination button, .pagination span").all()
            nums: list[int] = []
            for el in page_links:
                t = (el.inner_text() or "").strip().replace(",", "")
                if t.isdigit():
                    nums.append(int(t))
            if nums:
                total_pages = max(nums)
        except Exception:
            pass

        # Showing X to Y of Z entries
        try:
            info_text = self.page.locator("text=/Showing\\s+[\\d,]+\\s+to\\s+[\\d,]+\\s+of\\s+[\\d,]+/i").first
            if info_text.is_visible(timeout=500):
                m = re.search(r"of\s+([\d,]+)", info_text.inner_text(), re.IGNORECASE)
                if m:
                    total_records = int(m.group(1).replace(",", ""))
        except Exception:
            pass

        return current_page, max(total_pages, current_page), total_records

    def extract_current_page_rows(self, source_portal: str) -> list[tuple[MemberRecord, Optional[str]]]:
        """Extract visible listing rows from the All Members table.

        Returns list of (MemberRecord, detail_href_or_None).
        """
        self.ensure_authenticated()
        table = self.page.locator("table").first
        if not table.is_visible(timeout=5000):
            raise NavigationError("Membership table is not visible.")

        headers = [
            (th.inner_text() or "").strip().lower()
            for th in table.locator("thead th").all()
        ]
        rows = table.locator("tbody tr").all()
        results: list[tuple[MemberRecord, Optional[str]]] = []

        for row in rows:
            cells = row.locator("td").all()
            if not cells:
                continue
            row_text = (row.inner_text() or "").strip().lower()
            if "no data" in row_text or "no matching records" in row_text:
                continue

            values = [(c.inner_text() or "").strip() for c in cells]
            record = self._map_row_to_member(headers, values, source_portal)
            if not record.member_id:
                continue

            detail_href: Optional[str] = None
            detail_link = row.locator("a:has-text('View Details'), a:has-text('View'), a[href*='member']").first
            try:
                if detail_link.count() > 0:
                    href = detail_link.get_attribute("href")
                    if href:
                        detail_href = urljoin(self.page.url, href)
            except Exception:
                pass

            results.append((record, detail_href))

        return results

    @staticmethod
    def _map_row_to_member(
        headers: list[str],
        values: list[str],
        source_portal: str,
    ) -> MemberRecord:
        def find_col(*keywords: str) -> Optional[str]:
            for idx, h in enumerate(headers):
                if idx < len(values) and any(k in h for k in keywords):
                    return values[idx]
            return None

        if headers:
            member_id = find_col("member id", "membership id", "id") or ""
            first_name = find_col("first name", "firstname")
            middle_name = find_col("middle name", "middlename")
            last_name = find_col("last name", "lastname", "surname")
            phone = find_col("phone", "mobile")
            state = find_col("state")
            lga = find_col("lga", "local gov")
            ward = find_col("ward")
        else:
            # Fallback positional mapping matching observed columns:
            # S/N, Member ID, First Name, Middle Name, Last Name, Phone, State, LGA, Ward
            member_id = values[1] if len(values) > 1 else ""
            first_name = values[2] if len(values) > 2 else None
            middle_name = values[3] if len(values) > 3 else None
            last_name = values[4] if len(values) > 4 else None
            phone = values[5] if len(values) > 5 else None
            state = values[6] if len(values) > 6 else None
            lga = values[7] if len(values) > 7 else None
            ward = values[8] if len(values) > 8 else None

        return MemberRecord(
            member_id=member_id,
            first_name=first_name,
            middle_name=middle_name,
            last_name=last_name,
            phone=phone,
            state=state,
            lga=lga,
            ward=ward,
            source_portal=source_portal,
        )

    def go_next_page(self) -> bool:
        """Click Next in pagination if enabled; return False if on last page."""
        self.ensure_authenticated()
        next_loc = self.page.locator(
            ".pagination a:has-text('Next'), .pagination button:has-text('Next'), a[rel='next']"
        ).first
        try:
            if not next_loc.is_visible(timeout=1500):
                return False
            parent_cls = (next_loc.locator("..").get_attribute("class") or "").lower()
            own_cls = (next_loc.get_attribute("class") or "").lower()
            if "disabled" in parent_cls or "disabled" in own_cls:
                return False
            if next_loc.get_attribute("aria-disabled") == "true":
                return False
            snap = self._table_snapshot()
            next_loc.click()
            self._wait_for_table_ready(prev_snapshot=snap)
            return True
        except Exception:
            return False

    def extract_member_detail(
        self,
        detail_url: str,
        base_record: MemberRecord,
        selected_fields: list[str],
        capture_photo: bool,
        image_manager: Optional[ImageManager],
        job_root_dir: Optional[Path],
    ) -> MemberRecord:
        """Fetch detail page via fast authenticated session request (with browser fallback)."""
        self.ensure_authenticated()

        field_aliases: dict[str, tuple[str, ...]] = {
            "member_id": ("member id", "membership id"),
            "full_name": ("full name", "name"),
            "title": ("title",),
            "gender": ("gender", "sex"),
            "date_of_birth": ("date of birth", "dob", "birth"),
            "marital_status": ("marital status",),
            "phone": ("phone", "phone number"),
            "alternate_phone": ("alternate phone", "alt phone"),
            "email": ("email", "e-mail"),
            "address": ("address", "residential address"),
            "occupation": ("occupation",),
            "religion": ("religion",),
            "tribe": ("tribe",),
            "state": ("state",),
            "lga": ("lga", "local government"),
            "ward": ("ward",),
            "polling_unit": ("polling unit",),
            "inec_id": ("inec id", "vin", "voter"),
            "registration_date": ("registration date", "date registered"),
            "payment_status": ("payment status",),
            "bank": ("bank", "bank name"),
            "account_name": ("account name",),
            "account_number": ("account number",),
        }

        # Fast path: authenticated HTTP GET using Playwright's shared cookie jar + lxml
        try:
            resp = self.browser.context.request.get(detail_url, timeout=15_000)
            if resp.status == 200 and "/login" not in resp.url.lower():
                html_text = resp.text()
                kv_map, img_src = self._parse_detail_html_fast(html_text)
                if kv_map:
                    page_member_id = self._lookup_kv(kv_map, field_aliases["member_id"])
                    if page_member_id and page_member_id.strip() != base_record.member_id.strip():
                        logger.warning(
                            "Member ID mismatch: expected %s, got %s",
                            base_record.member_id,
                            page_member_id,
                        )
                    for field_name in selected_fields:
                        if field_name in field_aliases:
                            val = self._lookup_kv(kv_map, field_aliases[field_name])
                            if val:
                                setattr(base_record, field_name, val)

                    if capture_photo and image_manager and job_root_dir and img_src:
                        self._save_photo_from_src(
                            img_src, base_record, image_manager, job_root_dir
                        )
                    base_record.detail_extracted = True
                    return base_record
        except Exception as exc:
            logger.debug("Fast detail fetch fallback to browser tab for %s: %s", base_record.member_id, exc)

        # Fallback: open in secondary browser tab
        detail_page = self.browser.context.new_page()
        try:
            detail_page.goto(detail_url, wait_until="domcontentloaded", timeout=25_000)
            detail_page.locator("table").first.wait_for(state="visible", timeout=5000)
            kv_map = self._scrape_detail_kv_map(detail_page)

            page_member_id = self._lookup_kv(kv_map, field_aliases["member_id"])
            if page_member_id and page_member_id.strip() != base_record.member_id.strip():
                logger.warning(
                    "Member ID mismatch on detail page: expected %s, got %s",
                    base_record.member_id,
                    page_member_id,
                )

            for field_name in selected_fields:
                if field_name in field_aliases:
                    val = self._lookup_kv(kv_map, field_aliases[field_name])
                    if val:
                        setattr(base_record, field_name, val)

            if capture_photo and image_manager and job_root_dir:
                self._capture_member_photo(detail_page, base_record, image_manager, job_root_dir)

            base_record.detail_extracted = True
            return base_record
        finally:
            detail_page.close()

    def extract_member_details_batch(
        self,
        items: list[tuple[MemberRecord, str]],
        selected_fields: list[str],
        capture_photo: bool,
        image_manager: Optional[ImageManager],
        job_root_dir: Optional[Path],
        batch_size: int = 5,
        photo_pipeline: Optional[PhotoPipeline] = None,
        concurrency_controller: Optional[AdaptiveConcurrencyController] = None,
    ) -> list[tuple[MemberRecord, Optional[str]]]:
        """Fetch and parse multiple member detail pages concurrently using in-browser fetch().

        Returns list of (record, error_message_or_None).
        """
        self.ensure_authenticated()
        field_aliases: dict[str, tuple[str, ...]] = {
            "member_id": ("member id", "membership id"),
            "full_name": ("full name", "name"),
            "title": ("title",),
            "gender": ("gender", "sex"),
            "date_of_birth": ("date of birth", "dob", "birth"),
            "marital_status": ("marital status",),
            "phone": ("phone", "phone number"),
            "alternate_phone": ("alternate phone", "alt phone"),
            "email": ("email", "e-mail"),
            "address": ("address", "residential address"),
            "occupation": ("occupation",),
            "religion": ("religion",),
            "tribe": ("tribe",),
            "state": ("state",),
            "lga": ("lga", "local government"),
            "ward": ("ward",),
            "polling_unit": ("polling unit",),
            "inec_id": ("inec id", "vin", "voter"),
            "registration_date": ("registration date", "date registered"),
            "payment_status": ("payment status",),
            "bank": ("bank", "bank name"),
            "account_name": ("account name",),
            "account_number": ("account number",),
        }

        results: list[tuple[MemberRecord, Optional[str]]] = []
        idx = 0
        while idx < len(items):
            cur_batch_size = (
                concurrency_controller.current if concurrency_controller else batch_size
            )
            chunk = items[idx : idx + cur_batch_size]
            idx += len(chunk)
            urls = [url for _, url in chunk]
            t_start = time.perf_counter()
            batch_success = 0
            batch_fail = 0
            batch_timeout = 0
            batch_retries = 0
            try:
                fetched: list[dict] = self.page.evaluate(
                    """async (urls) => {
                        return await Promise.all(urls.map(async (u) => {
                            try {
                                const r = await fetch(u, { credentials: 'same-origin' });
                                const text = await r.text();
                                return { ok: r.ok, url: r.url, status: r.status, text };
                            } catch (e) {
                                return { ok: false, url: u, status: 0, text: String(e) };
                            }
                        }));
                    }""",
                    urls,
                )
            except Exception:
                for rec, url in chunk:
                    try:
                        self.extract_member_detail(
                            url, rec, selected_fields, capture_photo, image_manager, job_root_dir
                        )
                        results.append((rec, None))
                        batch_success += 1
                    except Exception as exc:
                        results.append((rec, str(exc)))
                        batch_fail += 1
                if concurrency_controller:
                    concurrency_controller.record_batch(
                        len(chunk), (time.perf_counter() - t_start) * 1000, batch_success, batch_fail
                    )
                continue

            for (rec, url), resp in zip(chunk, fetched):
                if not resp.get("ok") or "/login" in (resp.get("url") or "").lower():
                    batch_retries += 1
                    if resp.get("status") == 0:
                        batch_timeout += 1
                    try:
                        time.sleep(0.3)
                        self.extract_member_detail(
                            url, rec, selected_fields, capture_photo, image_manager, job_root_dir
                        )
                        results.append((rec, None))
                        batch_success += 1
                    except Exception as exc:
                        results.append((rec, str(exc)))
                        batch_fail += 1
                    continue

                try:
                    kv_map, img_src = self._parse_detail_html_fast(resp["text"])
                    if not kv_map:
                        batch_retries += 1
                        self.extract_member_detail(
                            url, rec, selected_fields, capture_photo, image_manager, job_root_dir
                        )
                    else:
                        for field_name in selected_fields:
                            if field_name in field_aliases:
                                val = self._lookup_kv(kv_map, field_aliases[field_name])
                                if val:
                                    setattr(rec, field_name, val)
                        if capture_photo and image_manager and job_root_dir and img_src:
                            self._save_photo_from_src(
                                img_src,
                                rec,
                                image_manager,
                                job_root_dir,
                                photo_pipeline=photo_pipeline,
                            )
                        rec.detail_extracted = True
                    results.append((rec, None))
                    batch_success += 1
                except Exception as exc:
                    results.append((rec, str(exc)))
                    batch_fail += 1

            if concurrency_controller:
                concurrency_controller.record_batch(
                    batch_size=len(chunk),
                    elapsed_ms=(time.perf_counter() - t_start) * 1000,
                    successes=batch_success,
                    failures=batch_fail,
                    timeouts=batch_timeout,
                    retries=batch_retries,
                )

        return results

    @staticmethod
    def _parse_detail_html_fast(html_text: str) -> tuple[dict[str, str], Optional[str]]:
        from lxml import html as lxml_html

        doc = lxml_html.fromstring(html_text)
        kv: dict[str, str] = {}
        for tr in doc.xpath("//tr"):
            cells = tr.xpath("./th|./td")
            if len(cells) >= 2:
                k = " ".join(cells[0].text_content().split()).rstrip(":").lower()
                v = " ".join(cells[1].text_content().split())
                if k:
                    kv[k] = v

        img_src: Optional[str] = None
        for xp in (
            "//img[@alt='User image']/@src",
            "//img[contains(translate(@alt,'MEMBERPHOTO','memberphoto'),'member') or contains(translate(@alt,'MEMBERPHOTO','memberphoto'),'photo')]/@src",
        ):
            found = doc.xpath(xp)
            if found:
                img_src = str(found[0])
                break
        return kv, img_src

    @staticmethod
    def _save_photo_from_src(
        src: str,
        record: MemberRecord,
        image_manager: ImageManager,
        job_root_dir: Path,
        photo_pipeline: Optional[PhotoPipeline] = None,
    ) -> None:
        existing = image_manager.get_existing_photo(record.member_id)
        if existing is not None:
            record.photo_filename = existing.name
            record.photo_relative_path = str(existing.relative_to(job_root_dir)).replace("\\", "/")
            return
        if src and "placeholder" not in src.lower() and "avatar-" not in src.lower():
            if src.startswith("data:image") and ";base64," in src:
                import base64

                b64_data = src.split(";base64,", 1)[1]
                img_bytes = base64.b64decode(b64_data)
                if photo_pipeline is not None:
                    fname, rel = photo_pipeline.enqueue(
                        record.member_id, img_bytes, job_root_dir
                    )
                else:
                    fname, rel = image_manager.save_photo_bytes(
                        record.member_id, img_bytes, job_root_dir
                    )
                if fname:
                    record.photo_filename = fname
                    record.photo_relative_path = rel

    @staticmethod
    def _scrape_detail_kv_map(detail_page: Page) -> dict[str, str]:
        kv: dict[str, str] = {}
        # Table rows (th/td or td/td)
        for tr in detail_page.locator("tr").all():
            cells = tr.locator("th, td").all()
            if len(cells) >= 2:
                k = (cells[0].inner_text() or "").strip().rstrip(":").lower()
                v = (cells[1].inner_text() or "").strip()
                if k:
                    kv[k] = v
        # Definition lists (dt/dd)
        dts = detail_page.locator("dt").all()
        dds = detail_page.locator("dd").all()
        for dt, dd in zip(dts, dds):
            k = (dt.inner_text() or "").strip().rstrip(":").lower()
            v = (dd.inner_text() or "").strip()
            if k:
                kv[k] = v
        return kv

    @staticmethod
    def _lookup_kv(kv: dict[str, str], aliases: tuple[str, ...]) -> Optional[str]:
        for alias in aliases:
            if alias in kv and kv[alias]:
                return kv[alias]
        for alias in aliases:
            for k, v in kv.items():
                if alias in k and v:
                    return v
        return None

    def _capture_member_photo(
        self,
        detail_page: Page,
        record: MemberRecord,
        image_manager: ImageManager,
        job_root_dir: Path,
    ) -> None:
        if image_manager.get_existing_photo(record.member_id) is not None:
            existing = image_manager.get_existing_photo(record.member_id)
            if existing:
                record.photo_filename = existing.name
                record.photo_relative_path = str(existing.relative_to(job_root_dir)).replace("\\", "/")
            return

        img_loc = detail_page.locator(
            "img[alt='User image'], img[alt*='member' i], img[alt*='photo' i], .member-photo img"
        ).first
        try:
            if img_loc.is_visible(timeout=2000):
                src = img_loc.get_attribute("src") or ""
                if src and "placeholder" not in src.lower() and "avatar-" not in src.lower():
                    if src.startswith("data:image") and ";base64," in src:
                        import base64

                        b64_data = src.split(";base64,", 1)[1]
                        img_bytes = base64.b64decode(b64_data)
                    else:
                        img_bytes = img_loc.screenshot(type="jpeg")
                    fname, rel = image_manager.save_photo_bytes(
                        record.member_id, img_bytes, job_root_dir
                    )
                    record.photo_filename = fname
                    record.photo_relative_path = rel
        except Exception as exc:
            logger.debug("Photo unavailable for %s: %s", record.member_id, exc)
