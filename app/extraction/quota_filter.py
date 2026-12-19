"""Offline demographic and per-polling-unit quota filtering for extracted member datasets."""

from __future__ import annotations

import random
from collections import defaultdict
from datetime import date, datetime
from typing import Optional

from app.models.job import ExtractionConfig
from app.models.member import MemberRecord


def compute_age(dob_str: Optional[str], today: Optional[date] = None) -> Optional[int]:
    """Parse a member's date_of_birth string and return their age in years."""
    if not dob_str:
        return None
    raw = dob_str.strip()
    ref = today or date.today()

    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%Y/%m/%d"):
        try:
            born = datetime.strptime(raw[:10], fmt).date()
            return ref.year - born.year - ((ref.month, ref.day) < (born.month, born.day))
        except ValueError:
            continue

    if len(raw) >= 4 and raw[:4].isdigit():
        return ref.year - int(raw[:4])
    return None


def matches_age_group(dob_str: Optional[str], age_group: Optional[str]) -> bool:
    """Return True if dob_str falls within the portal's age_group bucket."""
    if not age_group or age_group == "ANY":
        return True
    age = compute_age(dob_str)
    if age is None:
        return False
    if age_group == "18-35":
        return 18 <= age <= 35
    if age_group == "36-49":
        return 36 <= age <= 49
    if age_group == "50+":
        return age >= 50
    return True


def matches_gender(member_gender: Optional[str], target_gender: Optional[str]) -> bool:
    if not target_gender:
        return True
    return (member_gender or "").strip().lower() == target_gender.strip().lower()


def apply_offline_quotas(
    members: list[MemberRecord],
    config: ExtractionConfig,
) -> list[MemberRecord]:
    """Apply configured age-group, gender, and per-polling-unit quotas locally."""
    has_matrix = bool(config.demographic_quotas)
    has_simple_gender_quota = config.male_count_per_pu > 0 or config.female_count_per_pu > 0
    has_pu_cap = bool(config.members_per_polling_unit)
    has_simple_filter = bool(config.gender or config.age_group)

    if not (has_matrix or has_simple_gender_quota or has_pu_cap or has_simple_filter):
        return list(members)

    # Group by (LGA, Ward, Polling Unit)
    grouped: dict[tuple[str, str, str], list[MemberRecord]] = defaultdict(list)
    for m in members:
        grouped[
            (
                (m.lga or "").strip(),
                (m.ward or "").strip(),
                (m.polling_unit or "").strip(),
            )
        ].append(m)

    result: list[MemberRecord] = []

    for _key, pu_members in sorted(grouped.items()):
        if has_matrix:
            picked_ids: set[str] = set()
            target_total = sum(
                int(q.get("males", 0) or 0) + int(q.get("females", 0) or 0)
                for q in config.demographic_quotas
            ) or (config.members_per_polling_unit or 0)
            for q in config.demographic_quotas:
                q_age = q.get("age_group")
                q_males = int(q.get("males", 0) or 0)
                q_females = int(q.get("females", 0) or 0)

                pool = list(pu_members)
                if q_age == "ANY":
                    random.shuffle(pool)

                if q_males > 0:
                    cnt = 0
                    for m in pool:
                        if (
                            m.member_id not in picked_ids
                            and matches_gender(m.gender, "Male")
                            and matches_age_group(m.date_of_birth, q_age)
                        ):
                            result.append(m)
                            picked_ids.add(m.member_id)
                            cnt += 1
                            if cnt >= q_males:
                                break

                if q_females > 0:
                    cnt = 0
                    for m in pool:
                        if (
                            m.member_id not in picked_ids
                            and matches_gender(m.gender, "Female")
                            and matches_age_group(m.date_of_birth, q_age)
                        ):
                            result.append(m)
                            picked_ids.add(m.member_id)
                            cnt += 1
                            if cnt >= q_females:
                                break

                if q_males == 0 and q_females == 0:
                    cap = config.members_per_polling_unit
                    cnt = 0
                    for m in pool:
                        if (
                            m.member_id not in picked_ids
                            and matches_gender(m.gender, config.gender)
                            and matches_age_group(m.date_of_birth, q_age)
                        ):
                            result.append(m)
                            picked_ids.add(m.member_id)
                            cnt += 1
                            if cap and cnt >= cap:
                                break

            # Top up remaining slots up to target_total if a gender/age bracket was short
            if target_total > 0 and len(picked_ids) < target_total:
                for m in pu_members:
                    if m.member_id not in picked_ids:
                        result.append(m)
                        picked_ids.add(m.member_id)
                        if len(picked_ids) >= target_total:
                            break

        elif has_simple_gender_quota:
            picked_ids = set()
            target_total = config.male_count_per_pu + config.female_count_per_pu
            if config.male_count_per_pu > 0:
                cnt = 0
                for m in pu_members:
                    if (
                        m.member_id not in picked_ids
                        and matches_gender(m.gender, "Male")
                        and matches_age_group(m.date_of_birth, config.age_group)
                    ):
                        result.append(m)
                        picked_ids.add(m.member_id)
                        cnt += 1
                        if cnt >= config.male_count_per_pu:
                            break
            if config.female_count_per_pu > 0:
                cnt = 0
                for m in pu_members:
                    if (
                        m.member_id not in picked_ids
                        and matches_gender(m.gender, "Female")
                        and matches_age_group(m.date_of_birth, config.age_group)
                    ):
                        result.append(m)
                        picked_ids.add(m.member_id)
                        cnt += 1
                        if cnt >= config.female_count_per_pu:
                            break
            if target_total > 0 and len(picked_ids) < target_total:
                for m in pu_members:
                    if m.member_id not in picked_ids:
                        result.append(m)
                        picked_ids.add(m.member_id)
                        if len(picked_ids) >= target_total:
                            break

        else:
            filtered = [
                m
                for m in pu_members
                if matches_gender(m.gender, config.gender)
                and matches_age_group(m.date_of_birth, config.age_group)
            ]
            if config.members_per_polling_unit:
                filtered = filtered[: config.members_per_polling_unit]
            result.extend(filtered)

    return result
