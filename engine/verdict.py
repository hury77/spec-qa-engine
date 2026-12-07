"""Deterministic runtime flag calculation and Verdict aggregation for spec-qa-engine."""

from __future__ import annotations

import calendar
from datetime import date, datetime
from typing import Dict, FrozenSet, List, Optional, Sequence

from engine.schema import (
    CheckResult,
    CheckStatus,
    Flag,
    Profile,
    RuntimeSpecContext,
    Verdict,
    VerdictStatus,
    _HEX_SHA256_RE,
)

BLOCKING_FLAGS: FrozenSet[Flag] = frozenset(
    {
        Flag.PROFILE_STALE,
        Flag.PROFILE_EXPIRED,
        Flag.PROFILE_CONFLICT,
        Flag.ORDER_DIMENSIONS_UNPARSEABLE,
    }
)


def _require_strict_date(value: object, param_name: str) -> date:
    """Validate that value is a strict datetime.date instance and not datetime."""
    if isinstance(value, datetime) or not isinstance(value, date):
        raise TypeError(f"{param_name} must be a datetime.date instance (not datetime).")
    return value


def _sanitize_profile_id(profile_id: Optional[str]) -> Optional[str]:
    """Redact empty, whitespace-only, path-containing, or schema-invalid profile_id to None."""
    if type(profile_id) is not str:
        return None
    if not profile_id.strip():
        return None
    if "/" in profile_id or "\\" in profile_id or "\x00" in profile_id:
        return None
    try:
        return Verdict._check_profile_id(profile_id)
    except (TypeError, ValueError):
        return None


def _normalize_optional_url(url: Optional[str]) -> Optional[str]:
    """Normalize None, empty, or whitespace-only URL strings consistently to None."""
    if url is None or not url.strip():
        return None
    return url


def add_calendar_months(start: date, months: int) -> date:
    """Add a positive number of calendar months to a date, clamping month-end days."""
    _require_strict_date(start, "start")
    if isinstance(months, bool) or not isinstance(months, int):
        raise TypeError("months must be a strict integer.")
    if months <= 0:
        raise ValueError("months must be greater than 0.")

    total_month_index = (start.month - 1) + months
    year_offset, month_zero_based = divmod(total_month_index, 12)
    target_year = start.year + year_offset
    target_month = month_zero_based + 1

    if target_year < date.min.year or target_year > date.max.year:
        raise ValueError("Resulting date is outside supported calendar range.")

    _, max_day = calendar.monthrange(target_year, target_month)
    target_day = min(start.day, max_day)
    return date(target_year, target_month, target_day)


def collect_profile_flags(
    profile: Profile,
    evaluation_date: date,
    runtime_spec_context: Optional[RuntimeSpecContext] = None,
) -> List[Flag]:
    """Deterministically compute profile-level expiration and specification provenance flags."""
    if not isinstance(profile, Profile):
        raise TypeError("profile must be an instance of Profile.")
    _require_strict_date(evaluation_date, "evaluation_date")
    if runtime_spec_context is not None and not isinstance(
        runtime_spec_context, RuntimeSpecContext
    ):
        raise TypeError("runtime_spec_context must be an instance of RuntimeSpecContext or None.")

    collected: List[Flag] = []

    expiry_date = add_calendar_months(
        profile.review.reviewed_on,
        profile.review.valid_months,
    )
    if expiry_date < evaluation_date:
        collected.append(Flag.PROFILE_EXPIRED)

    expected_url = _normalize_optional_url(profile.source.url)
    expected_files: Dict[str, str] = {}
    duplicate_conflicting_source_file = False
    for file_spec in profile.source.files:
        lowered_digest = file_spec.sha256.lower()
        if (
            file_spec.name in expected_files
            and expected_files[file_spec.name] != lowered_digest
        ):
            duplicate_conflicting_source_file = True
        expected_files[file_spec.name] = lowered_digest

    has_defined_source = (expected_url is not None) or (len(expected_files) > 0)

    if runtime_spec_context is None:
        if has_defined_source:
            collected.append(Flag.SPEC_HASH_UNVERIFIED)
    else:
        observed_url = _normalize_optional_url(runtime_spec_context.observed_url)
        if observed_url is not None and observed_url != expected_url:
            collected.append(Flag.PROFILE_STALE)

        file_mismatch = duplicate_conflicting_source_file and bool(
            runtime_spec_context.observed_file_hashes
        )
        for observed_name, observed_digest in runtime_spec_context.observed_file_hashes.items():
            if observed_name not in expected_files:
                file_mismatch = True
                break
            if (
                not isinstance(observed_digest, str)
                or not _HEX_SHA256_RE.fullmatch(observed_digest)
                or observed_digest.lower() != expected_files[observed_name]
            ):
                file_mismatch = True
                break

        if file_mismatch:
            collected.append(Flag.PROFILE_STALE)

        missing_expected_files = duplicate_conflicting_source_file or any(
            expected_name not in runtime_spec_context.observed_file_hashes
            for expected_name in expected_files
        )
        unverified_files = missing_expected_files and not file_mismatch
        unverified_url = (expected_url is not None) and (observed_url is None)

        if unverified_files or unverified_url:
            collected.append(Flag.SPEC_HASH_UNVERIFIED)

    return sorted(set(collected), key=lambda flag: flag.value)


def _ensure_flag_list(flags: Sequence[Flag]) -> List[Flag]:
    if isinstance(flags, (str, bytes)):
        raise TypeError("flags must be a sequence of Flag enum members.")
    result: List[Flag] = []
    for item in flags:
        if not isinstance(item, Flag):
            raise TypeError("All elements of flags must be Flag enum members.")
        result.append(item)
    return sorted(set(result), key=lambda flag: flag.value)


def _ensure_check_list(checks: Sequence[CheckResult]) -> List[CheckResult]:
    if isinstance(checks, (str, bytes)):
        raise TypeError("checks must be a sequence of CheckResult instances.")
    result: List[CheckResult] = []
    for item in checks:
        if not isinstance(item, CheckResult):
            raise TypeError("All elements of checks must be CheckResult instances.")
        result.append(item)
    return sorted(result, key=lambda check: check.rule_id)


def aggregate_verdict(
    checks: Sequence[CheckResult],
    flags: Sequence[Flag],
    *,
    profile_id: Optional[str],
    profile_sha256: Optional[str],
) -> Verdict:
    """Aggregate rule checks and system flags deterministically into a final Verdict."""
    sorted_checks = _ensure_check_list(checks)
    sorted_flags = _ensure_flag_list(flags)

    has_fail = any(check.status == CheckStatus.FAIL for check in sorted_checks)
    has_review = any(check.status == CheckStatus.REVIEW for check in sorted_checks)

    if has_fail:
        base_verdict = VerdictStatus.FAIL
    elif has_review:
        base_verdict = VerdictStatus.REVIEW
    else:
        base_verdict = VerdictStatus.PASS

    has_blocking_flag = any(flag in BLOCKING_FLAGS for flag in sorted_flags)
    if base_verdict == VerdictStatus.PASS and has_blocking_flag:
        final_verdict = VerdictStatus.REVIEW
    else:
        final_verdict = base_verdict

    return Verdict(
        verdict=final_verdict,
        flags=sorted_flags,
        profile_id=profile_id,
        profile_sha256=profile_sha256,
        checks=sorted_checks,
    )


def build_no_profile_verdict(
    profile_id: Optional[str] = None,
    flags: Sequence[Flag] = (),
) -> Verdict:
    """Build a fail-closed NO_PROFILE Verdict with path-safe profile_id redaction."""
    return Verdict(
        verdict=VerdictStatus.NO_PROFILE,
        flags=_ensure_flag_list(flags),
        profile_id=_sanitize_profile_id(profile_id),
        profile_sha256=None,
        checks=[],
    )


def build_not_applicable_verdict(
    profile_id: str,
    profile_sha256: str,
    flags: Sequence[Flag] = (),
) -> Verdict:
    """Build a deterministic NOT_APPLICABLE Verdict when asset and profile domains differ."""
    return Verdict(
        verdict=VerdictStatus.NOT_APPLICABLE,
        flags=_ensure_flag_list(flags),
        profile_id=profile_id,
        profile_sha256=profile_sha256,
        checks=[],
    )


def build_error_verdict(
    profile_id: Optional[str] = None,
    profile_sha256: Optional[str] = None,
    flags: Sequence[Flag] = (),
) -> Verdict:
    """Build a fail-closed ERROR Verdict with path-safe profile_id redaction."""
    return Verdict(
        verdict=VerdictStatus.ERROR,
        flags=_ensure_flag_list(flags),
        profile_id=_sanitize_profile_id(profile_id),
        profile_sha256=profile_sha256,
        checks=[],
    )
