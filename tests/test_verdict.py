"""Unit tests for runtime profile flags and Verdict aggregation (TASK-003)."""

from __future__ import annotations

from datetime import date, datetime
from enum import Enum
from pathlib import Path
from typing import Any, List, Optional

import pytest
from pydantic import ValidationError

from engine import (
    BLOCKING_FLAGS,
    CheckResult,
    CheckSource,
    CheckStatus,
    Domain,
    Flag,
    Profile,
    ReviewSpec,
    RuleSpec,
    RuleStrength,
    RuntimeSpecContext,
    SourceFileSpec,
    SourceSpec,
    VerdictStatus,
    add_calendar_months,
    aggregate_verdict,
    build_error_verdict,
    build_no_profile_verdict,
    build_not_applicable_verdict,
    collect_profile_flags,
)

SHA_A = "a" * 64
SHA_B = "b" * 64
SHA_C = "0123456789abcdef" * 4
SHA_PROFILE = "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"


def _make_profile(
    *,
    reviewed_on: str = "2026-01-31",
    valid_months: int = 6,
    source_url: Optional[str] = None,
    source_files: Optional[List[SourceFileSpec]] = None,
    profile_id: str = "xr.es.tvc_hd",
) -> Profile:
    return Profile(
        profile_id=profile_id,
        domain=Domain.VIDEO,
        version="1.0.0",
        description="Test profile for verdict aggregation.",
        source=SourceSpec(url=source_url, files=source_files or []),
        review=ReviewSpec(
            reviewed_by="qa-team",
            reviewed_on=reviewed_on,
            valid_months=valid_months,
        ),
        rules={"video.codec": RuleSpec(equals="h264")},
    )


def _make_check(
    rule_id: str,
    status: CheckStatus,
    strength: RuleStrength = RuleStrength.REQUIRED,
) -> CheckResult:
    return CheckResult(
        rule_id=rule_id,
        status=status,
        strength=strength,
        source=CheckSource.SPEC,
        measured="h264",
        required="h264",
        message="Check evaluated.",
    )


class TestBlockingFlagsConstant:
    def test_blocking_flags_exact_membership(self) -> None:
        assert isinstance(BLOCKING_FLAGS, frozenset)
        assert BLOCKING_FLAGS == frozenset(
            {
                Flag.PROFILE_STALE,
                Flag.PROFILE_EXPIRED,
                Flag.PROFILE_CONFLICT,
                Flag.ORDER_DIMENSIONS_UNPARSEABLE,
            }
        )
        assert Flag.SPEC_HASH_UNVERIFIED not in BLOCKING_FLAGS


class TestAddCalendarMonths:
    @pytest.mark.parametrize(
        ("start_date", "months", "expected"),
        [
            (date(2026, 1, 31), 1, date(2026, 2, 28)),
            (date(2024, 1, 31), 1, date(2024, 2, 29)),
            (date(2024, 2, 29), 12, date(2025, 2, 28)),
            (date(2024, 2, 29), 48, date(2028, 2, 29)),
            (date(2025, 11, 15), 3, date(2026, 2, 15)),
            (date(2025, 12, 31), 4, date(2026, 4, 30)),
            (date(2026, 3, 31), 1, date(2026, 4, 30)),
            (date(2026, 1, 1), 24, date(2028, 1, 1)),
        ],
    )
    def test_calendar_month_addition_and_clamping(
        self, start_date: date, months: int, expected: date
    ) -> None:
        assert add_calendar_months(start_date, months) == expected

    @pytest.mark.parametrize("invalid_months", [0, -1, -12])
    def test_rejects_non_positive_months(self, invalid_months: int) -> None:
        with pytest.raises(ValueError):
            add_calendar_months(date(2026, 1, 15), invalid_months)

    @pytest.mark.parametrize("invalid_months", [True, False, 1.5, "6", None])
    def test_rejects_non_strict_int_months(self, invalid_months: Any) -> None:
        with pytest.raises(TypeError):
            add_calendar_months(date(2026, 1, 15), invalid_months)

    @pytest.mark.parametrize(
        "invalid_start",
        [
            datetime(2026, 1, 31, 0, 0, 0),
            datetime(2026, 1, 31, 12, 30, 0),
            "2026-01-31",
            None,
            20260131,
        ],
    )
    def test_rejects_datetime_and_invalid_start_types(self, invalid_start: Any) -> None:
        with pytest.raises(TypeError):
            add_calendar_months(invalid_start, 1)

    def test_rejects_calendar_year_overflow(self) -> None:
        with pytest.raises(ValueError):
            add_calendar_months(date(9999, 12, 15), 1)


class TestCollectProfileFlags:
    def test_profile_expired_boundary_conditions(self) -> None:
        profile = _make_profile(reviewed_on="2026-01-31", valid_months=1)
        # Clamped expiry is 2026-02-28: before and on expiry day are valid.
        assert collect_profile_flags(profile, date(2026, 2, 27)) == []
        assert collect_profile_flags(profile, date(2026, 2, 28)) == []
        # Day after expiry triggers PROFILE_EXPIRED.
        assert collect_profile_flags(profile, date(2026, 3, 1)) == [Flag.PROFILE_EXPIRED]

    def test_rejects_datetime_or_invalid_inputs(self) -> None:
        profile = _make_profile()
        with pytest.raises(TypeError):
            collect_profile_flags(profile, datetime(2026, 2, 1, 10, 0))  # type: ignore[arg-type]
        with pytest.raises(TypeError):
            collect_profile_flags("not-a-profile", date(2026, 2, 1))  # type: ignore[arg-type]
        with pytest.raises(TypeError):
            collect_profile_flags(profile, date(2026, 2, 1), "bad-ctx")  # type: ignore[arg-type]

    @pytest.mark.parametrize("empty_url", [None, "", "   "])
    def test_local_profile_without_source_emits_no_unverified_flag(
        self, empty_url: Optional[str]
    ) -> None:
        profile = _make_profile(source_url=empty_url, source_files=[])
        assert collect_profile_flags(profile, date(2026, 3, 1)) == []
        assert (
            collect_profile_flags(
                profile,
                date(2026, 3, 1),
                RuntimeSpecContext(observed_url=None, observed_file_hashes={}),
            )
            == []
        )
        assert (
            collect_profile_flags(
                profile,
                date(2026, 3, 1),
                RuntimeSpecContext(observed_url="", observed_file_hashes={}),
            )
            == []
        )

    @pytest.mark.parametrize("empty_source_url", [None, "", "   "])
    def test_non_empty_observed_url_against_empty_source_url_emits_profile_stale(
        self, empty_source_url: Optional[str]
    ) -> None:
        profile = _make_profile(source_url=empty_source_url, source_files=[])
        ctx = RuntimeSpecContext(observed_url="https://publisher.example/new-spec")
        assert collect_profile_flags(profile, date(2026, 3, 1), ctx) == [
            Flag.PROFILE_STALE
        ]

    def test_source_url_verification_and_mismatch(self) -> None:
        profile = _make_profile(source_url="https://publisher.example/spec-v1")

        # Missing context or missing observed_url -> SPEC_HASH_UNVERIFIED
        assert collect_profile_flags(profile, date(2026, 3, 1), None) == [
            Flag.SPEC_HASH_UNVERIFIED
        ]
        assert collect_profile_flags(
            profile, date(2026, 3, 1), RuntimeSpecContext()
        ) == [Flag.SPEC_HASH_UNVERIFIED]
        assert collect_profile_flags(
            profile, date(2026, 3, 1), RuntimeSpecContext(observed_url="")
        ) == [Flag.SPEC_HASH_UNVERIFIED]

        # Exact match -> no flags
        assert (
            collect_profile_flags(
                profile,
                date(2026, 3, 1),
                RuntimeSpecContext(observed_url="https://publisher.example/spec-v1"),
            )
            == []
        )

        # Different observed_url -> PROFILE_STALE
        assert collect_profile_flags(
            profile,
            date(2026, 3, 1),
            RuntimeSpecContext(observed_url="https://publisher.example/spec-v2"),
        ) == [Flag.PROFILE_STALE]

    def test_source_files_verification_stale_and_case_insensitive_sha256(self) -> None:
        profile = _make_profile(
            source_url=None,
            source_files=[
                SourceFileSpec(name="spec_a.pdf", sha256=SHA_C),
                SourceFileSpec(name="spec_b.pdf", sha256=SHA_B),
            ],
        )

        # Missing runtime context -> SPEC_HASH_UNVERIFIED
        assert collect_profile_flags(profile, date(2026, 3, 1), None) == [
            Flag.SPEC_HASH_UNVERIFIED
        ]
        # Empty observed_file_hashes -> SPEC_HASH_UNVERIFIED
        assert collect_profile_flags(
            profile, date(2026, 3, 1), RuntimeSpecContext()
        ) == [Flag.SPEC_HASH_UNVERIFIED]

        # Partial file verification without mismatch -> SPEC_HASH_UNVERIFIED
        partial_ctx = RuntimeSpecContext(observed_file_hashes={"spec_a.pdf": SHA_C})
        assert collect_profile_flags(profile, date(2026, 3, 1), partial_ctx) == [
            Flag.SPEC_HASH_UNVERIFIED
        ]

        # Full match with uppercase SHA-256 -> no flags
        upper_ctx = RuntimeSpecContext(
            observed_file_hashes={
                "spec_a.pdf": SHA_C.upper(),
                "spec_b.pdf": SHA_B.upper(),
            }
        )
        assert collect_profile_flags(profile, date(2026, 3, 1), upper_ctx) == []

        # Full match even if model_construct bypassed RuntimeSpecContext validator
        raw_upper_ctx = RuntimeSpecContext.model_construct(
            observed_url=None,
            observed_file_hashes={
                "spec_a.pdf": SHA_C.upper(),
                "spec_b.pdf": SHA_B.upper(),
            },
        )
        assert collect_profile_flags(profile, date(2026, 3, 1), raw_upper_ctx) == []

        # Wrong SHA-256 digest -> PROFILE_STALE
        wrong_hash_ctx = RuntimeSpecContext(
            observed_file_hashes={
                "spec_a.pdf": SHA_A,
                "spec_b.pdf": SHA_B,
            }
        )
        assert collect_profile_flags(profile, date(2026, 3, 1), wrong_hash_ctx) == [
            Flag.PROFILE_STALE
        ]

        # Malformed non-hex digest -> PROFILE_STALE
        malformed_hash_ctx = RuntimeSpecContext(
            observed_file_hashes={
                "spec_a.pdf": "not-a-valid-sha256",
                "spec_b.pdf": SHA_B,
            }
        )
        assert collect_profile_flags(profile, date(2026, 3, 1), malformed_hash_ctx) == [
            Flag.PROFILE_STALE
        ]

        # Unknown file in observed_file_hashes -> PROFILE_STALE
        unknown_file_ctx = RuntimeSpecContext(
            observed_file_hashes={"unexpected_spec.pdf": SHA_C}
        )
        assert collect_profile_flags(profile, date(2026, 3, 1), unknown_file_ctx) == [
            Flag.PROFILE_STALE
        ]

    def test_combined_flags_are_deduplicated_and_sorted(self) -> None:
        profile = _make_profile(
            reviewed_on="2025-01-01",
            valid_months=3,
            source_url="https://publisher.example/v1",
            source_files=[SourceFileSpec(name="spec.pdf", sha256=SHA_A)],
        )
        # Expired + URL stale + file hash unverified -> sorted lexicographically
        ctx = RuntimeSpecContext(
            observed_url="https://publisher.example/v2",
            observed_file_hashes={},
        )
        flags = collect_profile_flags(profile, date(2026, 1, 1), ctx)
        assert flags == [
            Flag.PROFILE_EXPIRED,
            Flag.PROFILE_STALE,
            Flag.SPEC_HASH_UNVERIFIED,
        ]


class TestAggregateVerdict:
    def test_base_check_status_hierarchy_and_neutral_statuses(self) -> None:
        # Empty checks -> PASS
        empty_v = aggregate_verdict(
            [], [], profile_id="xr.es.tvc_hd", profile_sha256=SHA_PROFILE
        )
        assert empty_v.verdict == VerdictStatus.PASS

        # Only INFO and NOT_SPECIFIED -> PASS
        neutral_v = aggregate_verdict(
            [
                _make_check("b.info", CheckStatus.INFO, RuleStrength.INFO),
                _make_check("a.order", CheckStatus.NOT_SPECIFIED),
            ],
            [],
            profile_id="xr.es.tvc_hd",
            profile_sha256=SHA_PROFILE,
        )
        assert neutral_v.verdict == VerdictStatus.PASS
        assert [c.rule_id for c in neutral_v.checks] == ["a.order", "b.info"]

        # PASS + INFO + NOT_SPECIFIED -> PASS
        pass_v = aggregate_verdict(
            [
                _make_check("c.pass", CheckStatus.PASS),
                _make_check("b.info", CheckStatus.INFO, RuleStrength.INFO),
                _make_check("a.order", CheckStatus.NOT_SPECIFIED),
            ],
            [],
            profile_id="xr.es.tvc_hd",
            profile_sha256=SHA_PROFILE,
        )
        assert pass_v.verdict == VerdictStatus.PASS

        # REVIEW overrides PASS/INFO/NOT_SPECIFIED
        review_v = aggregate_verdict(
            [
                _make_check("a.pass", CheckStatus.PASS),
                _make_check("b.review", CheckStatus.REVIEW, RuleStrength.REVIEW),
                _make_check("c.info", CheckStatus.INFO, RuleStrength.INFO),
            ],
            [],
            profile_id="xr.es.tvc_hd",
            profile_sha256=SHA_PROFILE,
        )
        assert review_v.verdict == VerdictStatus.REVIEW

        # FAIL overrides REVIEW/PASS/INFO/NOT_SPECIFIED
        fail_v = aggregate_verdict(
            [
                _make_check("a.pass", CheckStatus.PASS),
                _make_check("b.review", CheckStatus.REVIEW),
                _make_check("c.fail", CheckStatus.FAIL),
                _make_check("d.info", CheckStatus.INFO, RuleStrength.INFO),
            ],
            [],
            profile_id="xr.es.tvc_hd",
            profile_sha256=SHA_PROFILE,
        )
        assert fail_v.verdict == VerdictStatus.FAIL

    @pytest.mark.parametrize(
        "blocking_flag",
        [
            Flag.PROFILE_STALE,
            Flag.PROFILE_EXPIRED,
            Flag.PROFILE_CONFLICT,
            Flag.ORDER_DIMENSIONS_UNPARSEABLE,
        ],
    )
    def test_each_blocking_flag_elevates_pass_to_review_without_downgrading_fail(
        self, blocking_flag: Flag
    ) -> None:
        elevated = aggregate_verdict(
            [_make_check("video.codec", CheckStatus.PASS)],
            [blocking_flag],
            profile_id="xr.es.tvc_hd",
            profile_sha256=SHA_PROFILE,
        )
        assert elevated.verdict == VerdictStatus.REVIEW
        assert elevated.flags == [blocking_flag]

        still_review = aggregate_verdict(
            [_make_check("video.codec", CheckStatus.REVIEW)],
            [blocking_flag],
            profile_id="xr.es.tvc_hd",
            profile_sha256=SHA_PROFILE,
        )
        assert still_review.verdict == VerdictStatus.REVIEW

        still_fail = aggregate_verdict(
            [_make_check("video.codec", CheckStatus.FAIL)],
            [blocking_flag],
            profile_id="xr.es.tvc_hd",
            profile_sha256=SHA_PROFILE,
        )
        assert still_fail.verdict == VerdictStatus.FAIL
        assert still_fail.flags == [blocking_flag]

    def test_spec_hash_unverified_never_elevates_pass_to_review(self) -> None:
        verdict = aggregate_verdict(
            [_make_check("video.codec", CheckStatus.PASS)],
            [Flag.SPEC_HASH_UNVERIFIED],
            profile_id="xr.es.tvc_hd",
            profile_sha256=SHA_PROFILE,
        )
        assert verdict.verdict == VerdictStatus.PASS
        assert verdict.flags == [Flag.SPEC_HASH_UNVERIFIED]

    def test_deterministic_sorting_and_flag_deduplication(self) -> None:
        verdict = aggregate_verdict(
            [
                _make_check("z.rule", CheckStatus.PASS),
                _make_check("a.rule", CheckStatus.PASS),
                _make_check("m.rule", CheckStatus.PASS),
            ],
            [
                Flag.SPEC_HASH_UNVERIFIED,
                Flag.PROFILE_CONFLICT,
                Flag.SPEC_HASH_UNVERIFIED,
                Flag.ORDER_DIMENSIONS_UNPARSEABLE,
            ],
            profile_id="xr.es.tvc_hd",
            profile_sha256=SHA_PROFILE.upper(),
        )
        assert verdict.verdict == VerdictStatus.REVIEW
        assert [c.rule_id for c in verdict.checks] == ["a.rule", "m.rule", "z.rule"]
        assert verdict.flags == [
            Flag.ORDER_DIMENSIONS_UNPARSEABLE,
            Flag.PROFILE_CONFLICT,
            Flag.SPEC_HASH_UNVERIFIED,
        ]
        assert verdict.profile_sha256 == SHA_PROFILE


class _DummyStrEnum(str, Enum):
    SAMPLE = "custom.enum.id"


class TestEdgeStateVerdictFactories:
    @pytest.mark.parametrize(
        "unsafe_or_invalid_id",
        [
            None,
            "",
            "   ",
            "\t\n\r",
            "/secret/path/profile.yaml",
            "C:\\secret\\p.yaml",
            "../profiles/hidden.yaml",
            "nested\\profile.yml",
            "null\x00byte",
            Path("/Users/alice/secret/profile.yaml"),
            12345,
            _DummyStrEnum.SAMPLE,
        ],
    )
    def test_build_no_profile_and_error_verdicts_redact_unsafe_or_invalid_profile_id(
        self, unsafe_or_invalid_id: Any
    ) -> None:
        no_prof = build_no_profile_verdict(
            profile_id=unsafe_or_invalid_id,
            flags=[Flag.SPEC_HASH_UNVERIFIED, Flag.SPEC_HASH_UNVERIFIED],
        )
        assert no_prof.verdict == VerdictStatus.NO_PROFILE
        assert no_prof.profile_id is None
        assert no_prof.profile_sha256 is None
        assert no_prof.checks == []
        assert no_prof.flags == [Flag.SPEC_HASH_UNVERIFIED]
        serialized_no_prof = no_prof.model_dump_json()
        assert "secret" not in serialized_no_prof
        assert "alice" not in serialized_no_prof

        err_v = build_error_verdict(
            profile_id=unsafe_or_invalid_id,
            profile_sha256=SHA_PROFILE,
            flags=[Flag.PROFILE_EXPIRED],
        )
        assert err_v.verdict == VerdictStatus.ERROR
        assert err_v.profile_id is None
        assert err_v.profile_sha256 == SHA_PROFILE
        assert err_v.checks == []
        assert err_v.flags == [Flag.PROFILE_EXPIRED]
        serialized_err = err_v.model_dump_json()
        assert "secret" not in serialized_err
        assert "alice" not in serialized_err

    def test_build_no_profile_and_error_verdicts_preserve_safe_profile_id(self) -> None:
        no_prof = build_no_profile_verdict(profile_id="unknown.publisher.profile")
        assert no_prof.verdict == VerdictStatus.NO_PROFILE
        assert no_prof.profile_id == "unknown.publisher.profile"
        assert no_prof.profile_sha256 is None

        err_v = build_error_verdict(
            profile_id="xr.es.tvc_hd",
            profile_sha256=SHA_PROFILE,
        )
        assert err_v.verdict == VerdictStatus.ERROR
        assert err_v.profile_id == "xr.es.tvc_hd"
        assert err_v.profile_sha256 == SHA_PROFILE

    def test_build_not_applicable_verdict(self) -> None:
        verdict = build_not_applicable_verdict(
            profile_id="xr.es.tvc_hd",
            profile_sha256=SHA_PROFILE,
            flags=[Flag.SPEC_HASH_UNVERIFIED, Flag.PROFILE_EXPIRED],
        )
        assert verdict.verdict == VerdictStatus.NOT_APPLICABLE
        assert verdict.profile_id == "xr.es.tvc_hd"
        assert verdict.profile_sha256 == SHA_PROFILE
        assert verdict.checks == []
        assert verdict.flags == [Flag.PROFILE_EXPIRED, Flag.SPEC_HASH_UNVERIFIED]

        with pytest.raises(ValidationError):
            build_not_applicable_verdict(
                profile_id="/secret/path.yaml",
                profile_sha256=SHA_PROFILE,
            )
