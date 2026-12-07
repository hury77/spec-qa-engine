"""Unit tests for deterministic rule evaluator and variant resolver (TASK-002)."""

from __future__ import annotations

import dataclasses
import socket
from typing import Any, Dict, List, Optional

import pytest

import engine
from engine import (
    CheckResult,
    CheckSource,
    CheckStatus,
    Domain,
    EvaluationResult,
    FactSet,
    Flag,
    OnMissing,
    OrderContext,
    Profile,
    ReviewSpec,
    RuleSpec,
    RuleStrength,
    SourceSpec,
    VariantSpec,
    Verdict,
    VerdictStatus,
    evaluate_profile,
    resolve_rules,
)


def _make_profile(
    rules: Dict[str, RuleSpec],
    variants: Optional[List[VariantSpec]] = None,
    profile_id: str = "test.video.base",
) -> Profile:
    return Profile(
        profile_id=profile_id,
        domain=Domain.VIDEO,
        version="1.0.0",
        description="Test profile for evaluator unit tests.",
        source=SourceSpec(url=None, files=[]),
        review=ReviewSpec(
            reviewed_by="qa-team",
            reviewed_on="2026-11-15",
            valid_months=6,
        ),
        rules=rules,
        variants=variants or [],
    )


def _make_facts(facts: Dict[str, Any]) -> FactSet:
    return FactSet(
        schema_version="1.0",
        domain=Domain.VIDEO,
        file_extension=".mp4",
        file_size_bytes=1024,
        facts=facts,
        raw_probe={},
        extraction_errors=[],
    )


# ---------------------------------------------------------------------------
# Public API & EvaluationResult structure
# ---------------------------------------------------------------------------


def test_public_exports_and_frozen_evaluation_result() -> None:
    assert "EvaluationResult" in engine.__all__
    assert "evaluate_profile" in engine.__all__
    assert "resolve_rules" in engine.__all__

    c_b = CheckResult(
        rule_id="video.width",
        status=CheckStatus.PASS,
        strength=RuleStrength.REQUIRED,
        source=CheckSource.SPEC,
        measured=1920,
        required=1920,
        message="OK",
    )
    c_a = CheckResult(
        rule_id="audio.codec",
        status=CheckStatus.PASS,
        strength=RuleStrength.REQUIRED,
        source=CheckSource.SPEC,
        measured="aac",
        required="aac",
        message="OK",
    )
    res = EvaluationResult(
        checks=[c_b, c_a],
        flags=[
            Flag.PROFILE_CONFLICT,
            Flag.ORDER_DIMENSIONS_UNPARSEABLE,
            Flag.PROFILE_CONFLICT,
        ],
    )
    assert [c.rule_id for c in res.checks] == ["audio.codec", "video.width"]
    assert res.flags == [
        Flag.ORDER_DIMENSIONS_UNPARSEABLE,
        Flag.PROFILE_CONFLICT,
    ]

    with pytest.raises(dataclasses.FrozenInstanceError):
        res.flags = []  # type: ignore[misc]


# ---------------------------------------------------------------------------
# 1. Variants (resolve_rules & evaluate_profile)
# ---------------------------------------------------------------------------


def test_variants_zero_matches_uses_base_rules_copy() -> None:
    profile = _make_profile(
        rules={"video.resolution": RuleSpec(equals="1920x1080")},
        variants=[
            VariantSpec(
                when={"video.aspect_ratio": "9:16"},
                rules={"video.resolution": RuleSpec(equals="1080x1920")},
            )
        ],
    )
    fact_set = _make_facts(
        {"video.aspect_ratio": "16:9", "video.resolution": "1920x1080"}
    )

    resolved, flags = resolve_rules(profile, fact_set)
    assert flags == []
    assert resolved["video.resolution"].equals == "1920x1080"
    assert resolved is not profile.rules

    result = evaluate_profile(profile, fact_set)
    assert result.flags == []
    assert len(result.checks) == 1
    assert result.checks[0].status == CheckStatus.PASS


def test_variants_single_match_replaces_entire_rulespec_without_deep_merge() -> None:
    profile = _make_profile(
        rules={
            "video.fps": RuleSpec(
                target=25,
                tol=0.5,
                tol_frames=2,
                measurement_margin=0.25,
                strength=RuleStrength.REVIEW,
                on_missing=OnMissing.FAIL,
            ),
            "video.codec": RuleSpec(equals="h264"),
        },
        variants=[
            VariantSpec(
                when={"video.aspect_ratio": "9:16"},
                rules={
                    "video.fps": RuleSpec(equals=25),
                    "audio.channels": RuleSpec(equals=2),
                },
            )
        ],
    )
    fact_set = _make_facts(
        {
            "video.aspect_ratio": "9:16",
            "video.fps": 25.4,
            "video.codec": "h264",
            "audio.channels": 2,
        }
    )

    resolved, flags = resolve_rules(profile, fact_set)
    assert flags == []
    overridden = resolved["video.fps"]
    assert overridden.equals == 25
    assert overridden.target is None
    assert overridden.tol is None
    assert overridden.tol_frames is None
    assert overridden.measurement_margin == 0.0
    assert overridden.strength == RuleStrength.REQUIRED
    assert overridden.on_missing == OnMissing.REVIEW
    assert "audio.channels" in resolved
    assert resolved["video.codec"].equals == "h264"

    # Base rule had tol=0.5 and strength=REVIEW, so 25.4 would have passed;
    # wholesale replacement with RuleSpec(equals=25) must produce FAIL.
    result = evaluate_profile(profile, fact_set)
    checks_by_id = {c.rule_id: c for c in result.checks}
    assert checks_by_id["video.fps"].status == CheckStatus.FAIL
    assert checks_by_id["video.fps"].strength == RuleStrength.REQUIRED
    assert checks_by_id["audio.channels"].status == CheckStatus.PASS
    assert checks_by_id["video.codec"].status == CheckStatus.PASS


def test_variants_multiple_matches_emit_profile_conflict_and_do_not_merge() -> None:
    profile = _make_profile(
        rules={"video.bitrate_kbps": RuleSpec(max=10000)},
        variants=[
            VariantSpec(
                when={"video.aspect_ratio": "9:16"},
                rules={"video.bitrate_kbps": RuleSpec(max=5000)},
            ),
            VariantSpec(
                when={"video.duration_s": 15.0},
                rules={"audio.codec": RuleSpec(equals="aac")},
            ),
        ],
    )
    fact_set = _make_facts(
        {
            "video.aspect_ratio": "9:16",
            "video.duration_s": 15,
            "video.bitrate_kbps": 8000,
        }
    )

    resolved, flags = resolve_rules(profile, fact_set)
    assert flags == [Flag.PROFILE_CONFLICT]
    assert set(resolved.keys()) == {"video.bitrate_kbps"}
    assert resolved["video.bitrate_kbps"].max == 10000

    result = evaluate_profile(profile, fact_set)
    assert result.flags == [Flag.PROFILE_CONFLICT]
    assert len(result.checks) == 1
    assert result.checks[0].rule_id == "video.bitrate_kbps"
    assert result.checks[0].status == CheckStatus.PASS


def test_variants_when_order_context_fallback_lists_canonical_and_bool_strictness() -> None:
    profile = _make_profile(
        rules={"video.codec": RuleSpec(equals="h264")},
        variants=[
            VariantSpec(
                when={
                    "video.aspect_ratio": ["9:16", "4:5"],
                    "video.fps": 25,
                    "video.resolution": "1080x1920",
                    "audio.present": True,
                },
                rules={"video.codec": RuleSpec(equals="hevc")},
            )
        ],
    )

    # OrderContext provides aspect_ratio when missing/None in facts; canonical FPS & WxH match;
    # but audio.present=1 (int) must NOT match True (bool).
    facts_int_not_bool = _make_facts(
        {
            "video.aspect_ratio": None,
            "video.fps": "25/1",
            "video.resolution": "1080X1920",
            "audio.present": 1,
            "video.codec": "hevc",
        }
    )
    order = OrderContext(values={"video.aspect_ratio": "4:5"})
    resolved_mismatch, flags_mismatch = resolve_rules(profile, facts_int_not_bool, order)
    assert flags_mismatch == []
    assert resolved_mismatch["video.codec"].equals == "h264"

    # Now with strict bool True -> variant matches.
    facts_bool_match = _make_facts(
        {
            "video.aspect_ratio": None,
            "video.fps": "25/1",
            "video.resolution": " 1080X1920 ",
            "audio.present": True,
            "video.codec": "hevc",
        }
    )
    resolved_match, flags_match = resolve_rules(profile, facts_bool_match, order)
    assert flags_match == []
    assert resolved_match["video.codec"].equals == "hevc"


# ---------------------------------------------------------------------------
# 2. Operators, exact Fraction arithmetic, range rules & fractional FPS strings
# ---------------------------------------------------------------------------


def test_operators_equals_allowed_min_max_exact_thresholds() -> None:
    profile = _make_profile(
        rules={
            "container.ext": RuleSpec(equals=".mp4"),
            "video.codec": RuleSpec(allowed=["h264", "hevc"]),
            "video.bitrate_min": RuleSpec(min=5000),
            "video.bitrate_max": RuleSpec(max=15000),
        }
    )

    passing_facts = _make_facts(
        {
            "container.ext": ".mp4",
            "video.codec": "hevc",
            "video.bitrate_min": 5000,
            "video.bitrate_max": 15000,
        }
    )
    res_pass = evaluate_profile(profile, passing_facts)
    assert all(c.status == CheckStatus.PASS for c in res_pass.checks)

    failing_facts = _make_facts(
        {
            "container.ext": ".mov",
            "video.codec": "vp9",
            "video.bitrate_min": 4999.9999,
            "video.bitrate_max": 15000.0001,
        }
    )
    res_fail = evaluate_profile(profile, failing_facts)
    assert all(c.status == CheckStatus.FAIL for c in res_fail.checks)


@pytest.mark.parametrize(
    ("measured", "margin", "expected_status", "expected_source"),
    [
        (-23.0, 0.0, CheckStatus.PASS, CheckSource.SPEC),
        (-24.0, 0.0, CheckStatus.PASS, CheckSource.SPEC),
        (-22.0, 0.0, CheckStatus.PASS, CheckSource.SPEC),
        (-24.0001, 0.0, CheckStatus.FAIL, CheckSource.SPEC),
        (-21.9999, 0.0, CheckStatus.FAIL, CheckSource.SPEC),
        # With measurement_margin=0.2 on BOTH sides of [min=-24.0, max=-22.0]
        # Note: in IEEE-754 float, -21.8 - (-22.0) == 0.20000000000000284 > 0.2,
        # so exact Fraction arithmetic is essential for -21.8 to land on the boundary!
        (-24.0, 0.2, CheckStatus.PASS, CheckSource.SPEC),
        (-22.0, 0.2, CheckStatus.PASS, CheckSource.SPEC),
        (-24.1, 0.2, CheckStatus.REVIEW, CheckSource.MEASUREMENT_MARGIN),
        (-24.2, 0.2, CheckStatus.REVIEW, CheckSource.MEASUREMENT_MARGIN),
        (-24.2001, 0.2, CheckStatus.FAIL, CheckSource.SPEC),
        (-21.9, 0.2, CheckStatus.REVIEW, CheckSource.MEASUREMENT_MARGIN),
        (-21.8, 0.2, CheckStatus.REVIEW, CheckSource.MEASUREMENT_MARGIN),
        (-21.7999, 0.2, CheckStatus.FAIL, CheckSource.SPEC),
    ],
)
def test_combined_min_max_range_with_bilateral_measurement_margin(
    measured: float,
    margin: float,
    expected_status: CheckStatus,
    expected_source: CheckSource,
) -> None:
    profile = _make_profile(
        rules={
            "audio.loudness.integrated": RuleSpec(
                min=-24.0,
                max=-22.0,
                measurement_margin=margin,
            )
        }
    )
    result = evaluate_profile(
        profile, _make_facts({"audio.loudness.integrated": measured})
    )
    check = result.checks[0]
    assert check.status == expected_status
    assert check.source == expected_source
    assert check.required == {"min": -24.0, "max": -22.0}


def test_fraction_precision_no_binary_float_drift_on_target_tol() -> None:
    # In IEEE-754 float: abs(0.4 - 0.3) == 0.10000000000000003 > 0.1
    profile = _make_profile(rules={"metric.val": RuleSpec(target=0.3, tol=0.1)})

    for passing_val in (0.2, 0.3, 0.4):
        res = evaluate_profile(profile, _make_facts({"metric.val": passing_val}))
        assert res.checks[0].status == CheckStatus.PASS

    for failing_val in (0.1999999, 0.4000001):
        res = evaluate_profile(profile, _make_facts({"metric.val": failing_val}))
        assert res.checks[0].status == CheckStatus.FAIL


def test_tol_frames_exact_25fps_and_ntsc_30000_1001_and_combined_tol() -> None:
    # 25/1 fps -> 1 frame = 0.04s
    profile_25 = _make_profile(
        rules={"video.duration_s": RuleSpec(target=15.0, tol=0.0, tol_frames=1)}
    )
    res_pass_upper = evaluate_profile(
        profile_25,
        _make_facts({"video.fps": "25/1", "video.duration_s": 15.04}),
    )
    assert res_pass_upper.checks[0].status == CheckStatus.PASS

    res_pass_lower = evaluate_profile(
        profile_25,
        _make_facts({"video.fps": "25/1", "video.duration_s": 14.96}),
    )
    assert res_pass_lower.checks[0].status == CheckStatus.PASS

    res_fail = evaluate_profile(
        profile_25,
        _make_facts({"video.fps": "25/1", "video.duration_s": 15.0401}),
    )
    assert res_fail.checks[0].status == CheckStatus.FAIL

    # Combined tol=0.1 + tol_frames=1 at 25fps => total_tol = 0.14s
    profile_combined = _make_profile(
        rules={"video.duration_s": RuleSpec(equals=15.0, tol=0.1, tol_frames=1)}
    )
    assert (
        evaluate_profile(
            profile_combined,
            _make_facts({"video.fps": "25/1", "video.duration_s": 15.14}),
        )
        .checks[0]
        .status
        == CheckStatus.PASS
    )
    assert (
        evaluate_profile(
            profile_combined,
            _make_facts({"video.fps": "25/1", "video.duration_s": 15.1401}),
        )
        .checks[0]
        .status
        == CheckStatus.FAIL
    )

    # NTSC 30000/1001 -> 1 frame = 1001/30000 s = 0.03336666... s
    profile_ntsc = _make_profile(
        rules={"video.duration_s": RuleSpec(target=10.0, tol=0.0, tol_frames=1)}
    )
    assert (
        evaluate_profile(
            profile_ntsc,
            _make_facts({"video.fps": "30000/1001", "video.duration_s": 10.033366}),
        )
        .checks[0]
        .status
        == CheckStatus.PASS
    )
    assert (
        evaluate_profile(
            profile_ntsc,
            _make_facts({"video.fps": "30000/1001", "video.duration_s": 10.033367}),
        )
        .checks[0]
        .status
        == CheckStatus.FAIL
    )


@pytest.mark.parametrize(
    "bad_fps",
    [None, "0/1", "25/0", "-25/1", "25/-1", 0, -25, -29.97, "bad_fps", True],
)
def test_tol_frames_fail_closed_when_fps_missing_or_invalid(bad_fps: Any) -> None:
    # Even when measured == target == 15.0, invalid/missing video.fps must fail-closed!
    facts_dict: Dict[str, Any] = {"video.duration_s": 15.0}
    if bad_fps is not None:
        facts_dict["video.fps"] = bad_fps

    profile_review = _make_profile(
        rules={
            "video.duration_s": RuleSpec(
                target=15.0,
                tol=0.0,
                tol_frames=1,
                on_missing=OnMissing.REVIEW,
            )
        }
    )
    res_rev = evaluate_profile(profile_review, _make_facts(facts_dict))
    assert res_rev.checks[0].status == CheckStatus.REVIEW

    profile_fail = _make_profile(
        rules={
            "video.duration_s": RuleSpec(
                target=15.0,
                tol=0.0,
                tol_frames=1,
                on_missing=OnMissing.FAIL,
            )
        }
    )
    res_fail = evaluate_profile(profile_fail, _make_facts(facts_dict))
    assert res_fail.checks[0].status == CheckStatus.FAIL


def test_fractional_strings_with_min_max_target_allowed_and_equals() -> None:
    profile = _make_profile(
        rules={
            "fps.range": RuleSpec(min=24, max=30),
            "fps.target": RuleSpec(target=29.97, tol=0.01),
            "fps.allowed_num": RuleSpec(allowed=[25, 50]),
            "fps.allowed_frac": RuleSpec(allowed=["24000/1001", "30000/1001"]),
            "fps.equals_int": RuleSpec(equals=25),
        }
    )

    facts = _make_facts(
        {
            "fps.range": "30000/1001",
            "fps.target": "30000/1001",
            "fps.allowed_num": "25/1",
            "fps.allowed_frac": "30000/1001",
            "fps.equals_int": "50/2",
        }
    )
    res = evaluate_profile(profile, facts)
    assert all(c.status == CheckStatus.PASS for c in res.checks)

    # Verify "30000/1001" != "30/1" and != 29.97 in exact equality / allowed
    strict_ntsc_profile = _make_profile(
        rules={
            "fps.eq_30": RuleSpec(equals="30/1"),
            "fps.allowed_approx": RuleSpec(allowed=[25, 29.97, 30]),
            "fps.min_margin": RuleSpec(min=29.98, max=30.0, measurement_margin=0.02),
        }
    )
    res_ntsc = evaluate_profile(
        strict_ntsc_profile,
        _make_facts(
            {
                "fps.eq_30": "30000/1001",
                "fps.allowed_approx": "30000/1001",
                "fps.min_margin": "30000/1001",
            }
        ),
    )
    by_id = {c.rule_id: c for c in res_ntsc.checks}
    assert by_id["fps.eq_30"].status == CheckStatus.FAIL
    assert by_id["fps.allowed_approx"].status == CheckStatus.FAIL
    assert by_id["fps.min_margin"].status == CheckStatus.REVIEW
    assert by_id["fps.min_margin"].source == CheckSource.MEASUREMENT_MARGIN


@pytest.mark.parametrize(
    "invalid_fps_str",
    [
        "25/0",
        "0/0",
        "0/1",
        "-25/1",
        "25/-1",
        "-25/-1",
        "-10",
        "0",
        "0.0",
        "nan",
        "inf",
        "-inf",
        "NaN",
        "Infinity",
        "bad_fps",
        "25.5/1",
        "25/1/1",
        "",
        "   ",
    ],
)
def test_invalid_fractional_negative_nonfinite_and_garbage_strings_rejected(
    invalid_fps_str: str,
) -> None:
    # Using max=60 specifically verifies that "0/1" or "-25/1" is rejected
    # rather than parsed as <= 60 and mistakenly passing!
    profile = _make_profile(
        rules={
            "fps.max": RuleSpec(max=60),
            "fps.min": RuleSpec(min=24),
            "fps.target": RuleSpec(target=25, tol=5),
            "fps.allowed": RuleSpec(allowed=[25, "30000/1001", 60]),
        }
    )
    facts = _make_facts(
        {
            "fps.max": invalid_fps_str,
            "fps.min": invalid_fps_str,
            "fps.target": invalid_fps_str,
            "fps.allowed": invalid_fps_str,
        }
    )
    result = evaluate_profile(profile, facts)
    assert all(c.status == CheckStatus.FAIL for c in result.checks)


@pytest.mark.parametrize("non_finite_float", [float("nan"), float("inf"), float("-inf")])
def test_non_finite_floats_injected_via_model_construct_fail_closed_without_crash(
    non_finite_float: float,
) -> None:
    profile = _make_profile(
        rules={
            "video.fps": RuleSpec(min=24, max=60),
            "video.duration_s": RuleSpec(target=15.0, tol=1.0),
        }
    )
    bypassed_fact_set = FactSet.model_construct(
        schema_version="1.0",
        domain=Domain.VIDEO,
        file_extension=".mp4",
        file_size_bytes=100,
        facts={"video.fps": non_finite_float, "video.duration_s": non_finite_float},
        raw_probe={},
        extraction_errors=[],
    )
    result = evaluate_profile(profile, bypassed_fact_set)
    assert all(c.status == CheckStatus.FAIL for c in result.checks)
    assert all(c.measured is None for c in result.checks)


# ---------------------------------------------------------------------------
# 3. Measurement margin
# ---------------------------------------------------------------------------


def test_measurement_margin_boundaries_and_zero_disabled() -> None:
    profile = _make_profile(
        rules={
            "audio.true_peak_db": RuleSpec(max=-1.0, measurement_margin=0.2),
            "audio.true_peak_strict": RuleSpec(max=-1.0, measurement_margin=0.0),
            "video.duration_s": RuleSpec(target=15.0, tol=0.5, measurement_margin=0.1),
        }
    )

    # Exact margin boundary (-0.8 for max=-1.0 + 0.2; 15.6 for 15.0 + 0.5 + 0.1)
    res_boundary = evaluate_profile(
        profile,
        _make_facts(
            {
                "audio.true_peak_db": -0.8,
                "audio.true_peak_strict": -0.999999,
                "video.duration_s": 15.6,
            }
        ),
    )
    by_id = {c.rule_id: c for c in res_boundary.checks}
    assert by_id["audio.true_peak_db"].status == CheckStatus.REVIEW
    assert by_id["audio.true_peak_db"].source == CheckSource.MEASUREMENT_MARGIN
    assert by_id["audio.true_peak_strict"].status == CheckStatus.FAIL
    assert by_id["audio.true_peak_strict"].source == CheckSource.SPEC
    assert by_id["video.duration_s"].status == CheckStatus.REVIEW
    assert by_id["video.duration_s"].source == CheckSource.MEASUREMENT_MARGIN

    # Beyond margin -> FAIL with source=SPEC
    res_beyond = evaluate_profile(
        profile,
        _make_facts(
            {
                "audio.true_peak_db": -0.7999,
                "audio.true_peak_strict": -1.0,
                "video.duration_s": 15.6001,
            }
        ),
    )
    by_id_beyond = {c.rule_id: c for c in res_beyond.checks}
    assert by_id_beyond["audio.true_peak_db"].status == CheckStatus.FAIL
    assert by_id_beyond["audio.true_peak_db"].source == CheckSource.SPEC
    assert by_id_beyond["audio.true_peak_strict"].status == CheckStatus.PASS
    assert by_id_beyond["video.duration_s"].status == CheckStatus.FAIL
    assert by_id_beyond["video.duration_s"].source == CheckSource.SPEC


# ---------------------------------------------------------------------------
# 4. OrderContext & from_order
# ---------------------------------------------------------------------------


def test_from_order_present_with_tolerances_and_margin() -> None:
    profile = _make_profile(
        rules={
            "video.resolution": RuleSpec(from_order=True),
            "video.duration_s": RuleSpec(
                from_order=True,
                tol=0.0,
                tol_frames=1,
                measurement_margin=0.05,
            ),
        }
    )
    order = OrderContext(
        values={"video.resolution": "1080x1920", "video.duration_s": 15.0}
    )

    # Exact pass within 1 frame (0.04s at 25fps)
    res_pass = evaluate_profile(
        profile,
        _make_facts(
            {
                "video.fps": "25/1",
                "video.resolution": "1080X1920",
                "video.duration_s": 15.04,
            }
        ),
        order_context=order,
    )
    by_id = {c.rule_id: c for c in res_pass.checks}
    assert by_id["video.resolution"].status == CheckStatus.PASS
    assert by_id["video.resolution"].source == CheckSource.ORDER
    assert by_id["video.duration_s"].status == CheckStatus.PASS
    assert by_id["video.duration_s"].source == CheckSource.ORDER

    # Within measurement_margin (0.04 + 0.05 = 0.09s -> 15.09)
    res_margin = evaluate_profile(
        profile,
        _make_facts(
            {
                "video.fps": "25/1",
                "video.resolution": "1080x1920",
                "video.duration_s": 15.09,
            }
        ),
        order_context=order,
    )
    dur_margin = {c.rule_id: c for c in res_margin.checks}["video.duration_s"]
    assert dur_margin.status == CheckStatus.REVIEW
    assert dur_margin.source == CheckSource.MEASUREMENT_MARGIN

    # Outside measurement_margin -> FAIL with source=ORDER
    res_fail = evaluate_profile(
        profile,
        _make_facts(
            {
                "video.fps": "25/1",
                "video.resolution": "1080x1920",
                "video.duration_s": 15.0901,
            }
        ),
        order_context=order,
    )
    dur_fail = {c.rule_id: c for c in res_fail.checks}["video.duration_s"]
    assert dur_fail.status == CheckStatus.FAIL
    assert dur_fail.source == CheckSource.ORDER


def test_from_order_missing_value_emits_not_specified() -> None:
    profile = _make_profile(
        rules={
            "video.duration_s": RuleSpec(
                from_order=True,
                on_missing=OnMissing.FAIL,
                strength=RuleStrength.REQUIRED,
            ),
            "video.aspect_ratio": RuleSpec(
                from_order=True,
                strength=RuleStrength.INFO,
            ),
        }
    )
    facts = _make_facts({"video.duration_s": 15.0})

    for ctx in (None, OrderContext(values={}, dimensions_unparseable=False)):
        res = evaluate_profile(profile, facts, order_context=ctx)
        assert res.flags == []
        for check in res.checks:
            assert check.status == CheckStatus.NOT_SPECIFIED
            assert check.source == CheckSource.ORDER
            assert check.required is None


def test_from_order_dimensions_unparseable_emits_flag_and_review_or_info() -> None:
    profile = _make_profile(
        rules={
            "video.resolution": RuleSpec(
                from_order=True, strength=RuleStrength.REQUIRED
            ),
            "video.aspect_ratio": RuleSpec(
                from_order=True, strength=RuleStrength.INFO
            ),
            "video.codec": RuleSpec(equals="h264"),
        }
    )
    facts = _make_facts({"video.resolution": "1080x1920", "video.codec": "h264"})
    order = OrderContext(
        values={"video.resolution": "1080x1920"},
        dimensions_unparseable=True,
    )

    result = evaluate_profile(profile, facts, order_context=order)
    assert result.flags == [Flag.ORDER_DIMENSIONS_UNPARSEABLE]
    by_id = {c.rule_id: c for c in result.checks}

    assert by_id["video.resolution"].status == CheckStatus.REVIEW
    assert by_id["video.resolution"].source == CheckSource.ORDER
    assert by_id["video.resolution"].required is None

    assert by_id["video.aspect_ratio"].status == CheckStatus.INFO
    assert by_id["video.aspect_ratio"].source == CheckSource.ORDER
    assert by_id["video.aspect_ratio"].required is None

    assert by_id["video.codec"].status == CheckStatus.PASS
    assert by_id["video.codec"].source == CheckSource.SPEC


# ---------------------------------------------------------------------------
# 5. Strength, on_missing, bool vs int, canonical FPS/resolution & type mismatch
# ---------------------------------------------------------------------------


def test_strength_info_and_review_and_on_missing_semantics() -> None:
    profile = _make_profile(
        rules={
            "info.pass": RuleSpec(equals="aac", strength=RuleStrength.INFO),
            "info.violate": RuleSpec(max=10, strength=RuleStrength.INFO),
            "info.margin": RuleSpec(
                max=10, measurement_margin=2.0, strength=RuleStrength.INFO
            ),
            "info.missing": RuleSpec(
                equals="aac",
                strength=RuleStrength.INFO,
                on_missing=OnMissing.FAIL,
            ),
            "review.pass": RuleSpec(equals="h264", strength=RuleStrength.REVIEW),
            "review.violate": RuleSpec(max=10, strength=RuleStrength.REVIEW),
            "review.missing": RuleSpec(
                equals="h264",
                strength=RuleStrength.REVIEW,
                on_missing=OnMissing.FAIL,
            ),
            "req.missing_review": RuleSpec(
                equals="h264",
                strength=RuleStrength.REQUIRED,
                on_missing=OnMissing.REVIEW,
            ),
            "req.missing_fail": RuleSpec(
                equals="h264",
                strength=RuleStrength.REQUIRED,
                on_missing=OnMissing.FAIL,
            ),
            "req.null_fail": RuleSpec(
                equals="h264",
                strength=RuleStrength.REQUIRED,
                on_missing=OnMissing.FAIL,
            ),
        }
    )
    facts = _make_facts(
        {
            "info.pass": "aac",
            "info.violate": 999,
            "info.margin": 11,
            "review.pass": "h264",
            "review.violate": 999,
            "req.null_fail": None,
        }
    )

    result = evaluate_profile(profile, facts)
    by_id = {c.rule_id: c for c in result.checks}

    assert by_id["info.pass"].status == CheckStatus.INFO
    assert by_id["info.violate"].status == CheckStatus.INFO
    assert by_id["info.margin"].status == CheckStatus.INFO
    assert by_id["info.margin"].source == CheckSource.SPEC
    assert by_id["info.missing"].status == CheckStatus.INFO

    assert by_id["review.pass"].status == CheckStatus.PASS
    assert by_id["review.violate"].status == CheckStatus.REVIEW
    assert by_id["review.missing"].status == CheckStatus.REVIEW

    assert by_id["req.missing_review"].status == CheckStatus.REVIEW
    assert by_id["req.missing_fail"].status == CheckStatus.FAIL
    assert by_id["req.null_fail"].status == CheckStatus.FAIL


def test_bool_vs_int_and_float_strict_inequality() -> None:
    profile = _make_profile(
        rules={
            "eq.one": RuleSpec(equals=1),
            "eq.true": RuleSpec(equals=True),
            "eq.zero": RuleSpec(equals=0),
            "eq.false": RuleSpec(equals=False),
            "allowed.ints": RuleSpec(allowed=[0, 1]),
            "range.num": RuleSpec(min=0, max=2),
        }
    )
    facts = _make_facts(
        {
            "eq.one": True,
            "eq.true": 1,
            "eq.zero": False,
            "eq.false": 0.0,
            "allowed.ints": True,
            "range.num": True,
        }
    )
    result = evaluate_profile(profile, facts)
    assert all(c.status == CheckStatus.FAIL for c in result.checks)


def test_canonical_fps_and_resolution_comparisons() -> None:
    fps_profile = _make_profile(rules={"video.fps": RuleSpec(equals="25/1")})
    for equivalent_fps in ("25/1", "25", 25, 25.0, "50/2"):
        res = evaluate_profile(fps_profile, _make_facts({"video.fps": equivalent_fps}))
        assert res.checks[0].status == CheckStatus.PASS

    for distinct_fps in ("30000/1001", "30/1", 24, "24000/1001"):
        res = evaluate_profile(fps_profile, _make_facts({"video.fps": distinct_fps}))
        assert res.checks[0].status == CheckStatus.FAIL

    res_profile = _make_profile(
        rules={"video.resolution": RuleSpec(equals="1080x1920")}
    )
    for equivalent_res in ("1080x1920", "1080X1920", "  1080X1920  "):
        res = evaluate_profile(
            res_profile, _make_facts({"video.resolution": equivalent_res})
        )
        assert res.checks[0].status == CheckStatus.PASS

    for non_matching_res in (
        "1920x1080",
        "0x1920",
        "1080x0",
        "-1080x1920",
        "1080x",
        "x1920",
        "01080x1920",
    ):
        res = evaluate_profile(
            res_profile, _make_facts({"video.resolution": non_matching_res})
        )
        assert res.checks[0].status == CheckStatus.FAIL


def test_type_mismatch_on_numeric_operators_returns_clean_failure_without_exception() -> None:
    profile = _make_profile(
        rules={
            "req.min": RuleSpec(min=10, strength=RuleStrength.REQUIRED),
            "rev.max": RuleSpec(max=100, strength=RuleStrength.REVIEW),
            "info.target": RuleSpec(target=50, tol=5, strength=RuleStrength.INFO),
            "req.res_on_range": RuleSpec(min=100, max=2000),
        }
    )
    facts = _make_facts(
        {
            "req.min": "abc",
            "rev.max": "abc",
            "info.target": "abc",
            "req.res_on_range": "1920x1080",
        }
    )
    result = evaluate_profile(profile, facts)
    by_id = {c.rule_id: c for c in result.checks}
    assert by_id["req.min"].status == CheckStatus.FAIL
    assert by_id["rev.max"].status == CheckStatus.REVIEW
    assert by_id["info.target"].status == CheckStatus.INFO
    assert by_id["req.res_on_range"].status == CheckStatus.FAIL


# ---------------------------------------------------------------------------
# 6. Determinism, offline isolation, Verdict compatibility & zero path leakage
# ---------------------------------------------------------------------------


def test_deterministic_ordering_independent_of_input_dict_order() -> None:
    rules_order_a = {
        "z.rule": RuleSpec(equals=1),
        "a.rule": RuleSpec(min=10, max=20),
        "m.rule": RuleSpec(allowed=["x", "y"]),
    }
    rules_order_b = {
        "a.rule": RuleSpec(min=10, max=20),
        "m.rule": RuleSpec(allowed=["x", "y"]),
        "z.rule": RuleSpec(equals=1),
    }
    facts_a = _make_facts({"z.rule": 1, "m.rule": "x", "a.rule": 15})
    facts_b = _make_facts({"a.rule": 15, "z.rule": 1, "m.rule": "x"})

    res_a = evaluate_profile(_make_profile(rules_order_a), facts_a)
    res_b = evaluate_profile(_make_profile(rules_order_b), facts_b)

    assert [c.rule_id for c in res_a.checks] == ["a.rule", "m.rule", "z.rule"]
    assert res_a == res_b


def test_offline_isolation_and_zero_path_leakage_in_messages_and_verdict_json(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _forbid_network(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("Network access is strictly forbidden!")

    monkeypatch.setattr(socket, "socket", _forbid_network)
    monkeypatch.setattr(socket, "create_connection", _forbid_network)

    sensitive_value = "/Users/secret_client/campaigns/spot_final_v3.mp4"
    profile = _make_profile(
        rules={
            "container.format": RuleSpec(equals="mp4"),
            "video.bitrate": RuleSpec(min=1000, max=5000),
            "video.fps": RuleSpec(target=25, tol=0.0, tol_frames=1),
            "audio.codec": RuleSpec(equals="aac", on_missing=OnMissing.FAIL),
            "order.res": RuleSpec(from_order=True),
        }
    )
    facts = _make_facts(
        {
            "container.format": sensitive_value,
            "video.bitrate": sensitive_value,
            "video.fps": sensitive_value,
        }
    )
    result = evaluate_profile(
        profile,
        facts,
        order_context=OrderContext(values={}, dimensions_unparseable=False),
    )

    for check in result.checks:
        assert "secret_client" not in check.message
        assert "spot_final_v3" not in check.message
        assert ".mp4" not in check.message
        assert "/" not in check.message
        assert "\\" not in check.message

    # Ensure CheckResults and Flags serialize cleanly inside Verdict contract
    verdict = Verdict(
        verdict=VerdictStatus.FAIL,
        flags=result.flags,
        profile_id=profile.profile_id,
        profile_sha256="a" * 64,
        checks=result.checks,
    )
    assert verdict.model_dump_json()
