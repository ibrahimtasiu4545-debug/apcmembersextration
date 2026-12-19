"""Portal selectors and semantic locator candidates.

NOTE: These locators are structured around standard semantic attributes and
visible text labels. Every selector is verified against the live rendered portal
during Test Connection / Test Login / Test Navigation and updated if needed.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class PortalSelectors:
    # Login page
    username_inputs: tuple[str, ...] = (
        "input[type='email']",
        "input[name='email']",
        "input[name='username']",
        "input[id*='email' i]",
        "input[id*='user' i]",
        "input[placeholder*='email' i]",
        "input[placeholder*='username' i]",
    )
    password_inputs: tuple[str, ...] = (
        "input[type='password']",
        "input[name='password']",
    )
    login_buttons: tuple[str, ...] = (
        "button[type='submit']",
        "input[type='submit']",
        "button:has-text('Login')",
        "button:has-text('Sign In')",
        "button:has-text('Log In')",
    )

    # Verification / CAPTCHA / OTP indicators
    verification_indicators: tuple[str, ...] = (
        "iframe[src*='recaptcha' i]",
        "iframe[src*='turnstile' i]",
        "iframe[src*='hcaptcha' i]",
        "input[name*='otp' i]",
        "input[name*='code' i]",
        "text=/verify you are human|two-factor|one-time password|enter otp/i",
    )

    # Authenticated dashboard indicators
    dashboard_indicators: tuple[str, ...] = (
        "a:has-text('Members')",
        "nav >> text=Members",
        "text=Supervisors",
        "text=Agents",
        "a:has-text('Logout')",
        "button:has-text('Logout')",
    )

    # Navigation to Members -> All Members
    members_menu: tuple[str, ...] = (
        "a:has-text('Members')",
        "button:has-text('Members')",
        "li:has-text('Members') > a",
    )
    all_members_link: tuple[str, ...] = (
        "a:has-text('All Members')",
        "a[href*='members' i]",
    )

    # Filters on All Members (verified against live portal)
    state_select: tuple[str, ...] = (
        "#filter_state_id",
        "select[name='filter_state_id']",
        "select[name*='state' i]",
    )
    lga_select: tuple[str, ...] = (
        "#filter_lga_id",
        "select[name='filter_lga_id']",
        "select[name*='lga' i]",
    )
    ward_select: tuple[str, ...] = (
        "#filter_ward_id",
        "select[name='filter_ward_id']",
        "select[name*='ward' i]",
    )
    polling_unit_select: tuple[str, ...] = (
        "#filter_polling_unit_id",
        "select[name='filter_polling_unit_id']",
        "select[name*='polling_unit' i]",
    )
    gender_select: tuple[str, ...] = (
        "#filter_gender",
        "select[name='filter_gender']",
    )
    age_group_select: tuple[str, ...] = (
        "#filter_age_group",
        "select[name='filter_age_group']",
    )
    page_size_select: tuple[str, ...] = (
        "select[name='members-table_length']",
        "select[name*='length' i]",
        "select[name*='entries' i]",
    )
    filter_apply_buttons: tuple[str, ...] = (
        "button:has-text('Filter')",
        "button:has-text('Apply')",
    )
