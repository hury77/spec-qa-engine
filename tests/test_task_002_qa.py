"""Independent adversarial QA tests for TASK-002 (engine/evaluator.py)."""

from __future__ import annotations

import ast
import copy
import itertools
import json
import socket
from pathlib import Path

import pytest

from engine import evaluate_profile, resolve_rules
from engine.schema import (
    CheckSource,
    CheckStatus,
    FactSet,
    Flag,
    OrderContext,
    Profile,
    RuleSpec,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
EVALUATOR_SRC = REPO_ROOT / "engine" / "evaluator.py"
INIT_SRC = REPO_ROOT / "engine" / "__init__.py"


def _profile(rules, variants=None):
    data = {
        "profile_id": "qa.eval",
        "domain": "video",
        "version": "1.0.0",
        "description": "qa",
        "source": {"url": None, "files": []},
        "review": {"reviewed_by": "qa", "reviewed_on": "2026-01-01", "valid_months": 6},
        "rules": rules,
    }
    if variants is not None:
        data["variants"] = variants
    return Profile.model_validate(data)


def _facts(**facts):
    return _facts_dict(facts)


def _facts_dict(facts):
    return FactSet.model_validate(
        {
            "schema_version": "1",
            "domain": "video",
            "file_extension": ".mp4",
            "file_size_bytes": 1,
            "facts": facts,
            "raw_probe": {},
            "extraction_errors": [],
        }
    )


def _raw_facts(facts):
    """FactSet bypassing validation (to inject values the schema would reject)."""
    return FactSet.model_construct(
        schema_version="1",
        domain="video",
        file_extension=".mp4",
        file_size_bytes=1,
        facts=facts,
        raw_probe={},
        extraction_errors=[],
    )


def _one(rules, facts, order=None, rule_id="x"):
    res = evaluate_profile(_profile(rules), _facts_dict(facts), order)
    return [c for c in res.checks if c.rule_id == rule_id][0], res


def _status(rule, measured, order=None, extra_facts=None, rule_id="x"):
    facts = {} if measured is None else {rule_id: measured}
    facts.update(extra_facts or {})
    check, _ = _one({rule_id: rule}, facts, order, rule_id)
    return check


# ---------------------------------------------------------------- resolver


def _variant_profile(variants, base=None):
    return _profile(base or {"x": {"equals": 1, "tol": 0.5, "strength": "review"}}, variants)


def test_two_matching_variants_conflict_no_merge():
    p = _variant_profile(
        [
            {"when": {"k": "a"}, "rules": {"x": {"equals": 2}, "only_a": {"equals": 1}}},
            {"when": {"k": ["a", "b"]}, "rules": {"x": {"equals": 3}, "only_b": {"equals": 1}}},
        ]
    )
    rules, flags = resolve_rules(p, _facts(k="a"))
    assert flags == [Flag.PROFILE_CONFLICT]
    assert set(rules) == {"x"}
    assert rules["x"] == p.rules["x"]


def test_three_matching_variants_conflict_single_flag():
    p = _variant_profile([{"when": {"k": "a"}, "rules": {"x": {"equals": n}}} for n in (2, 3, 4)])
    res = evaluate_profile(p, _facts(k="a", x=1))
    assert res.flags == [Flag.PROFILE_CONFLICT]
    assert res.checks[0].status == CheckStatus.PASS or res.checks[0].status == CheckStatus.REVIEW


def test_single_variant_full_replacement_no_deep_merge():
    p = _variant_profile([{"when": {"k": "a"}, "rules": {"x": {"equals": 25}}, }])
    rules, flags = resolve_rules(p, _facts(k="a"))
    assert flags == []
    assert rules["x"].tol is None
    assert rules["x"].strength.value == "required"
    assert rules["x"].equals == 25
    assert rules["x"].on_missing.value == "review"
    assert rules["x"].measurement_margin == 0.0


def test_single_variant_adds_new_key_and_keeps_others():
    p = _profile(
        {"x": {"equals": 1}, "y": {"equals": 2}},
        [{"when": {"k": "a"}, "rules": {"z": {"equals": 3}}}],
    )
    rules, _ = resolve_rules(p, _facts(k="a"))
    assert set(rules) == {"x", "y", "z"}


def test_zero_variants_matched_returns_base_copy():
    p = _variant_profile([{"when": {"k": "a"}, "rules": {"x": {"equals": 2}}}])
    rules, flags = resolve_rules(p, _facts(k="b"))
    assert flags == []
    assert rules == p.rules
    assert rules is not p.rules


def test_when_is_and_across_keys():
    p = _variant_profile([{"when": {"k": "a", "j": 1}, "rules": {"x": {"equals": 2}}}])
    assert resolve_rules(p, _facts(k="a"))[0]["x"].equals == 1
    assert resolve_rules(p, _facts(k="a", j=2))[0]["x"].equals == 1
    assert resolve_rules(p, _facts(k="a", j=1))[0]["x"].equals == 2


def test_order_context_fallback_when_key_missing():
    p = _variant_profile([{"when": {"k": "a"}, "rules": {"x": {"equals": 2}}}])
    oc = OrderContext(values={"k": "a"})
    assert resolve_rules(p, _facts(), oc)[0]["x"].equals == 2


def test_order_context_fallback_when_fact_is_none():
    p = _variant_profile([{"when": {"k": "a"}, "rules": {"x": {"equals": 2}}}])
    oc = OrderContext(values={"k": "a"})
    assert resolve_rules(p, _facts_dict({"k": None}), oc)[0]["x"].equals == 2


def test_fact_wins_over_order_context_when_present():
    p = _variant_profile([{"when": {"k": "a"}, "rules": {"x": {"equals": 2}}}])
    oc = OrderContext(values={"k": "a"})
    # fact present and non-matching must NOT fall back to order_context
    assert resolve_rules(p, _facts(k="b"), oc)[0]["x"].equals == 1


def test_no_order_context_no_fallback_and_none_never_matches():
    p = _variant_profile([{"when": {"k": "a"}, "rules": {"x": {"equals": 2}}}])
    assert resolve_rules(p, _facts_dict({"k": None}))[0]["x"].equals == 1
    assert resolve_rules(p, _facts())[0]["x"].equals == 1


def test_when_bool_vs_int_never_matches():
    p = _variant_profile([{"when": {"k": 1}, "rules": {"x": {"equals": 2}}}])
    assert resolve_rules(p, _facts(k=True))[0]["x"].equals == 1
    p = _variant_profile([{"when": {"k": True}, "rules": {"x": {"equals": 2}}}])
    assert resolve_rules(p, _facts(k=1))[0]["x"].equals == 1
    assert resolve_rules(p, _facts(k=1.0))[0]["x"].equals == 1
    assert resolve_rules(p, _facts(k=True))[0]["x"].equals == 2
    p = _variant_profile([{"when": {"k": [0, 1]}, "rules": {"x": {"equals": 2}}}])
    assert resolve_rules(p, _facts(k=False))[0]["x"].equals == 1


def test_when_list_with_fps_and_resolution_canonicalisation():
    p = _variant_profile(
        [{"when": {"video.fps": ["30/1", 25], "video.resolution": "1920x1080"},
          "rules": {"x": {"equals": 2}}}]
    )
    f = _facts(**{"video.fps": "25/1", "video.resolution": "1920X1080"})
    assert resolve_rules(p, f)[0]["x"].equals == 2
    f = _facts(**{"video.fps": "30000/1001", "video.resolution": "1920x1080"})
    assert resolve_rules(p, f)[0]["x"].equals == 1


def test_resolver_does_not_mutate_inputs():
    p = _variant_profile(
        [
            {"when": {"k": "a"}, "rules": {"x": {"equals": 2}}},
            {"when": {"k": "a"}, "rules": {"x": {"equals": 3}}},
        ]
    )
    f = _facts(k="a", x=1)
    oc = OrderContext(values={"k": "a"})
    before = (p.model_dump(), f.model_dump(), oc.model_dump())
    resolve_rules(p, f, oc)
    evaluate_profile(p, f, oc)
    assert (p.model_dump(), f.model_dump(), oc.model_dump()) == before


def test_resolver_returned_dict_mutation_does_not_touch_profile():
    p = _variant_profile([{"when": {"k": "a"}, "rules": {"x": {"equals": 2}}}])
    rules, _ = resolve_rules(p, _facts(k="b"))
    rules["intruder"] = rules["x"]
    del rules["x"]
    assert set(p.rules) == {"x"}


# ---------------------------------------------------------------- arithmetic / FPS


def test_float_exactness_target_tol():
    rule = {"target": 0.3, "tol": 0.1}
    assert _status(rule, 0.2).status == CheckStatus.PASS
    assert _status(rule, 0.4).status == CheckStatus.PASS
    assert _status(rule, 0.4000001).status == CheckStatus.FAIL
    assert _status(rule, 0.1999999).status == CheckStatus.FAIL


@pytest.mark.parametrize("measured", ["25/1", "25", 25, 25.0, " 25/1 ", "25.0", "50/2"])
def test_fps_equal_forms_pass(measured):
    assert _status({"equals": "25/1"}, measured).status == CheckStatus.PASS
    assert _status({"equals": 25}, measured).status == CheckStatus.PASS
    assert _status({"equals": 25.0}, measured).status == CheckStatus.PASS
    assert _status({"equals": "25"}, measured).status == CheckStatus.PASS


def test_ntsc_fps_not_equal_to_30():
    assert _status({"equals": "30/1"}, "30000/1001").status == CheckStatus.FAIL
    assert _status({"equals": "30000/1001"}, "30000/1001").status == CheckStatus.PASS
    assert _status({"equals": "30000/1001"}, 29.97).status == CheckStatus.FAIL


@pytest.mark.parametrize("bad", ["25/0", "0/1", "-25/1", "inf", "nan", "", "abc", True, False, "  "])
def test_malicious_fps_tol_frames_fail_closed(bad):
    rule = {"equals": 15.0, "tol_frames": 1}
    rules = {"video.duration_s": rule, "video.fps": {"equals": 25}}
    check, _ = _one(rules, {"video.duration_s": 15.0, "video.fps": bad}, rule_id="video.duration_s")
    assert check.status in (CheckStatus.REVIEW, CheckStatus.FAIL)
    assert check.status != CheckStatus.PASS
    # strength=review never FAIL, strength=info always INFO
    rules["video.duration_s"] = dict(rule, strength="review")
    check, _ = _one(rules, {"video.duration_s": 15.0, "video.fps": bad}, rule_id="video.duration_s")
    assert check.status == CheckStatus.REVIEW
    rules["video.duration_s"] = dict(rule, strength="info")
    check, _ = _one(rules, {"video.duration_s": 15.0, "video.fps": bad}, rule_id="video.duration_s")
    assert check.status == CheckStatus.INFO


def test_tol_frames_missing_fps_fail_closed():
    check, _ = _one({"d": {"equals": 15.0, "tol_frames": 1}}, {"d": 15.0}, rule_id="d")
    assert check.status != CheckStatus.PASS


def test_tol_frames_exact_boundary_25fps():
    rules = {"d": {"equals": 15.0, "tol_frames": 1}}
    f = {"video.fps": "25/1"}
    assert _one(rules, dict(f, d=15.04), rule_id="d")[0].status == CheckStatus.PASS
    assert _one(rules, dict(f, d=14.96), rule_id="d")[0].status == CheckStatus.PASS
    assert _one(rules, dict(f, d=15.0401), rule_id="d")[0].status == CheckStatus.FAIL
    assert _one(rules, dict(f, d=14.9599), rule_id="d")[0].status == CheckStatus.FAIL


def test_tol_frames_ntsc_exact_boundary():
    # 1 frame @ 30000/1001 = 1001/30000 s exactly; use a string measured value to avoid float drift.
    rules = {"d": {"equals": 10, "tol_frames": 1}}
    f = {"video.fps": "30000/1001"}
    assert _one(rules, dict(f, d="10.033366"), rule_id="d")[0].status == CheckStatus.PASS
    assert _one(rules, dict(f, d="10.033367"), rule_id="d")[0].status == CheckStatus.FAIL


def test_tol_plus_tol_frames_are_summed():
    rules = {"d": {"equals": 10, "tol": 0.01, "tol_frames": 1}}
    f = {"video.fps": 25}
    assert _one(rules, dict(f, d=10.05), rule_id="d")[0].status == CheckStatus.PASS
    assert _one(rules, dict(f, d=10.0501), rule_id="d")[0].status == CheckStatus.FAIL


def test_tol_frames_zero_equals_exact():
    rules = {"d": {"equals": 10, "tol_frames": 0}}
    assert _one(rules, {"d": 10, "video.fps": 25}, rule_id="d")[0].status == CheckStatus.PASS
    assert _one(rules, {"d": 10.0001, "video.fps": 25}, rule_id="d")[0].status == CheckStatus.FAIL


def test_min_max_exact_boundaries():
    rule = {"min": -24.0, "max": -22.0}
    assert _status(rule, -24.0).status == CheckStatus.PASS
    assert _status(rule, -22.0).status == CheckStatus.PASS
    assert _status(rule, -24.0000001).status == CheckStatus.FAIL
    assert _status(rule, -21.9999999).status == CheckStatus.FAIL


def test_min_max_with_margin_on_and_beyond_boundaries():
    rule = {"min": -24.0, "max": -22.0, "measurement_margin": 0.5}
    c = _status(rule, -24.5)
    assert (c.status, c.source) == (CheckStatus.REVIEW, CheckSource.MEASUREMENT_MARGIN)
    c = _status(rule, -21.5)
    assert (c.status, c.source) == (CheckStatus.REVIEW, CheckSource.MEASUREMENT_MARGIN)
    c = _status(rule, -24.5000001)
    assert (c.status, c.source) == (CheckStatus.FAIL, CheckSource.SPEC)
    c = _status(rule, -21.4999999)
    assert (c.status, c.source) == (CheckStatus.FAIL, CheckSource.SPEC)
    assert _status(rule, -23.0).status == CheckStatus.PASS


def test_min_max_margin_zero_disabled():
    rule = {"min": 0, "max": 1, "measurement_margin": 0.0}
    assert _status(rule, 1.0000001).status == CheckStatus.FAIL


def test_margin_float_exactness_for_decimal_tenths():
    rule = {"max": 0.3, "measurement_margin": 0.1}
    assert _status(rule, 0.4).status == CheckStatus.REVIEW
    assert _status(rule, 0.4000001).status == CheckStatus.FAIL


def test_target_tol_with_margin_boundaries():
    rule = {"target": 10, "tol": 1, "measurement_margin": 0.5}
    assert _status(rule, 11).status == CheckStatus.PASS
    c = _status(rule, 11.5)
    assert (c.status, c.source) == (CheckStatus.REVIEW, CheckSource.MEASUREMENT_MARGIN)
    c = _status(rule, 11.5001)
    assert (c.status, c.source) == (CheckStatus.FAIL, CheckSource.SPEC)
    c = _status(rule, 8.5)
    assert c.status == CheckStatus.REVIEW
    assert _status(rule, 8.4999).status == CheckStatus.FAIL


def test_margin_strength_review_and_info():
    r = {"max": 1, "measurement_margin": 0.5, "strength": "review"}
    assert _status(r, 1.5).status == CheckStatus.REVIEW
    assert _status(r, 1.6).status == CheckStatus.REVIEW  # review never FAIL
    r["strength"] = "info"
    assert _status(r, 1.5).status == CheckStatus.INFO
    assert _status(r, 99).status == CheckStatus.INFO
    assert _status(r, 0).status == CheckStatus.INFO


def test_min_max_plus_tol_tol_frames_widen_bounds():
    rule = {"min": 10, "max": 20, "tol": 0.5}
    assert _status(rule, 20.5).status == CheckStatus.PASS
    assert _status(rule, 20.5001).status == CheckStatus.FAIL


def test_equals_with_margin_numeric():
    rule = {"equals": 10, "measurement_margin": 0.5}
    assert _status(rule, 10).status == CheckStatus.PASS
    c = _status(rule, 10.5)
    assert (c.status, c.source) == (CheckStatus.REVIEW, CheckSource.MEASUREMENT_MARGIN)
    assert _status(rule, 10.51).status == CheckStatus.FAIL


def test_equals_combined_with_min_max_both_enforced():
    rule = {"equals": 5, "min": 0, "max": 4}
    # equals ok but max violated, or vice versa -> never PASS on both being contradictory
    assert _status(rule, 5).status == CheckStatus.FAIL
    assert _status(rule, 3).status == CheckStatus.FAIL


def test_allowed_semantics_and_types():
    rule = {"allowed": ["h264", 25, True, "25/1"]}
    assert _status(rule, "h264").status == CheckStatus.PASS
    assert _status(rule, "H264").status == CheckStatus.FAIL
    assert _status(rule, 25.0).status == CheckStatus.PASS
    assert _status({"allowed": [1, 2]}, True).status == CheckStatus.FAIL
    assert _status({"allowed": [True]}, 1).status == CheckStatus.FAIL
    assert _status({"allowed": ["x"]}, 1).status == CheckStatus.FAIL


# ---------------------------------------------------------------- resolution


@pytest.mark.parametrize(
    "measured,expected",
    [
        (" 1920x1080 ", CheckStatus.PASS),
        ("1920X1080", CheckStatus.PASS),
        ("1920x1080", CheckStatus.PASS),
        ("0x1080", CheckStatus.FAIL),
        ("-1920x1080", CheckStatus.FAIL),
        ("1920x1080x2", CheckStatus.FAIL),
        ("1920.0x1080", CheckStatus.FAIL),
        ("1080x1920", CheckStatus.FAIL),
    ],
)
def test_resolution_parsing(measured, expected):
    c = _status({"equals": "1920x1080"}, measured)
    assert c.status == expected


def test_resolution_malformed_equals_never_matches_malformed_measured():
    assert _status({"equals": "0x1080"}, "1920x1080").status == CheckStatus.FAIL
    assert _status({"equals": "1920x1080"}, 1920).status == CheckStatus.FAIL
    assert _status({"equals": "1920x1080"}, True).status == CheckStatus.FAIL


def test_resolution_orientation_matters():
    assert _status({"allowed": ["1080x1920"]}, "1920x1080").status == CheckStatus.FAIL
    assert _status({"allowed": ["1080x1920"]}, "1080X1920").status == CheckStatus.PASS


# ---------------------------------------------------------------- order context


@pytest.mark.parametrize(
    "strength,expected",
    [
        ("required", CheckStatus.REVIEW),
        ("review", CheckStatus.REVIEW),
        ("info", CheckStatus.INFO),
    ],
)
def test_dimensions_unparseable_with_strength(strength, expected):
    rules = {"video.resolution": {"from_order": True, "strength": strength, "on_missing": "fail"}}
    oc = OrderContext(values={"video.resolution": "1920x1080"}, dimensions_unparseable=True)
    check, res = _one(rules, {"video.resolution": "1x1"}, oc, "video.resolution")
    assert check.status == expected
    assert check.source == CheckSource.ORDER
    assert check.required is None
    assert Flag.ORDER_DIMENSIONS_UNPARSEABLE in res.flags


def test_dimensions_unparseable_missing_fact_still_review_not_fail():
    rules = {"r": {"from_order": True, "on_missing": "fail"}}
    oc = OrderContext(dimensions_unparseable=True)
    check, res = _one(rules, {}, oc, "r")
    assert check.status == CheckStatus.REVIEW
    assert res.flags == [Flag.ORDER_DIMENSIONS_UNPARSEABLE]


def test_dimensions_unparseable_does_not_touch_non_order_rules():
    rules = {"a": {"equals": 1}, "b": {"from_order": True}}
    oc = OrderContext(dimensions_unparseable=True)
    res = evaluate_profile(_profile(rules), _facts(a=1, b=2), oc)
    by = {c.rule_id: c for c in res.checks}
    assert by["a"].status == CheckStatus.PASS
    assert by["b"].status == CheckStatus.REVIEW


@pytest.mark.parametrize("on_missing", ["review", "fail"])
@pytest.mark.parametrize("oc", [None, OrderContext(), OrderContext(values={"other": 1})])
def test_missing_order_value_not_specified(on_missing, oc):
    rules = {"r": {"from_order": True, "on_missing": on_missing}}
    check, res = _one(rules, {"r": 5}, oc, "r")
    assert check.status == CheckStatus.NOT_SPECIFIED
    assert check.source == CheckSource.ORDER
    assert check.required is None
    assert res.flags == []


def test_missing_order_value_even_with_missing_fact_and_strengths():
    for strength in ("required", "review", "info"):
        rules = {"r": {"from_order": True, "strength": strength, "on_missing": "fail"}}
        check, _ = _one(rules, {}, OrderContext(), "r")
        assert check.status == CheckStatus.NOT_SPECIFIED


def test_from_order_equals_and_source():
    rules = {"r": {"from_order": True}}
    oc = OrderContext(values={"r": "1920x1080"})
    c, _ = _one(rules, {"r": "1920X1080"}, oc, "r")
    assert (c.status, c.source) == (CheckStatus.PASS, CheckSource.ORDER)
    c, _ = _one(rules, {"r": "1080x1920"}, oc, "r")
    assert (c.status, c.source) == (CheckStatus.FAIL, CheckSource.ORDER)


def test_from_order_ignores_rule_equals_constant():
    rules = {"r": {"from_order": True, "equals": 99}}
    oc = OrderContext(values={"r": 5})
    c, _ = _one(rules, {"r": 5}, oc, "r")
    assert c.status == CheckStatus.PASS
    c, _ = _one(rules, {"r": 99}, oc, "r")
    assert c.status == CheckStatus.FAIL


def test_from_order_missing_fact_uses_order_source_and_on_missing():
    oc = OrderContext(values={"r": 5})
    c, _ = _one({"r": {"from_order": True, "on_missing": "fail"}}, {}, oc, "r")
    assert (c.status, c.source) == (CheckStatus.FAIL, CheckSource.ORDER)
    c, _ = _one({"r": {"from_order": True}}, {}, oc, "r")
    assert c.status == CheckStatus.REVIEW


def test_from_order_with_tol_boundaries():
    rules = {"r": {"from_order": True, "tol": 0.5}}
    oc = OrderContext(values={"r": 10})
    assert _one(rules, {"r": 10.5}, oc, "r")[0].status == CheckStatus.PASS
    c = _one(rules, {"r": 10.5001}, oc, "r")[0]
    assert (c.status, c.source) == (CheckStatus.FAIL, CheckSource.ORDER)


def test_from_order_with_tol_frames():
    rules = {"d": {"from_order": True, "tol_frames": 2}}
    oc = OrderContext(values={"d": 10})
    assert _one(rules, {"d": 10.08, "video.fps": "25"}, oc, "d")[0].status == CheckStatus.PASS
    assert _one(rules, {"d": 10.0801, "video.fps": "25"}, oc, "d")[0].status == CheckStatus.FAIL
    assert _one(rules, {"d": 10.0, "video.fps": "0/1"}, oc, "d")[0].status != CheckStatus.PASS


def test_from_order_with_margin():
    rules = {"r": {"from_order": True, "tol": 1, "measurement_margin": 0.5}}
    oc = OrderContext(values={"r": 10})
    c = _one(rules, {"r": 11.5}, oc, "r")[0]
    assert (c.status, c.source) == (CheckStatus.REVIEW, CheckSource.MEASUREMENT_MARGIN)
    c = _one(rules, {"r": 11.5001}, oc, "r")[0]
    assert (c.status, c.source) == (CheckStatus.FAIL, CheckSource.ORDER)


def test_from_order_non_numeric_expected_with_tol_fails_closed():
    rules = {"r": {"from_order": True, "tol": 1}}
    oc = OrderContext(values={"r": "abc"})
    c = _one(rules, {"r": "abc"}, oc, "r")[0]
    assert c.status != CheckStatus.PASS


def test_from_order_bool_vs_int():
    rules = {"r": {"from_order": True}}
    assert _one(rules, {"r": True}, OrderContext(values={"r": 1}), "r")[0].status == CheckStatus.FAIL
    assert _one(rules, {"r": 1}, OrderContext(values={"r": True}), "r")[0].status == CheckStatus.FAIL
    assert _one(rules, {"r": True}, OrderContext(values={"r": True}), "r")[0].status == CheckStatus.PASS


# ---------------------------------------------------------------- strength / missing / types


def test_bool_vs_int_equals_all_directions():
    assert _status({"equals": 1}, True).status == CheckStatus.FAIL
    assert _status({"equals": True}, 1).status == CheckStatus.FAIL
    assert _status({"equals": 1.0}, True).status == CheckStatus.FAIL
    assert _status({"equals": False}, 0).status == CheckStatus.FAIL
    assert _status({"equals": True}, True).status == CheckStatus.PASS
    assert _status({"equals": False}, False).status == CheckStatus.PASS


@pytest.mark.parametrize(
    "rule",
    [
        {"min": 0},
        {"max": 5},
        {"min": 0, "max": 5},
        {"target": 1, "tol": 1},
        {"equals": 1, "tol": 1},
        {"min": 0, "max": 5, "measurement_margin": 10.0},
    ],
)
@pytest.mark.parametrize("measured", [True, False, "abc", "", "nan", "inf", " ", "1/0", "-1"])
def test_bool_and_garbage_never_pass_numeric_operators(rule, measured):
    c = _status(rule, measured)
    assert c.status in (CheckStatus.FAIL, CheckStatus.REVIEW)
    assert c.status != CheckStatus.PASS


@pytest.mark.parametrize("strength,fail_status", [("required", CheckStatus.FAIL), ("review", CheckStatus.REVIEW), ("info", CheckStatus.INFO)])
def test_type_mismatch_follows_strength(strength, fail_status):
    for rule in ({"min": 1}, {"max": 1}, {"target": 1, "tol": 1}):
        assert _status(dict(rule, strength=strength), "abc").status == fail_status
        assert _status(dict(rule, strength=strength), True).status == fail_status


def test_on_missing_and_strength_matrix():
    cases = [
        ("required", "review", CheckStatus.REVIEW),
        ("required", "fail", CheckStatus.FAIL),
        ("review", "review", CheckStatus.REVIEW),
        ("review", "fail", CheckStatus.REVIEW),
        ("info", "review", CheckStatus.INFO),
        ("info", "fail", CheckStatus.INFO),
    ]
    for strength, on_missing, expected in cases:
        rule = {"equals": 1, "strength": strength, "on_missing": on_missing}
        assert _status(rule, None).status == expected
        # explicit None fact behaves like absent
        check, _ = _one({"x": rule}, {"x": None})
        assert check.status == expected
        assert check.measured is None


def test_info_always_info_and_review_never_fail():
    for measured in (1, 2, "z", True):
        assert _status({"equals": 1, "strength": "info"}, measured).status == CheckStatus.INFO
        assert _status({"equals": 1, "strength": "review"}, measured).status in (
            CheckStatus.PASS,
            CheckStatus.REVIEW,
        )


def test_nonfinite_measured_injected_bypassing_schema_no_crash():
    for bad in (float("nan"), float("inf"), float("-inf")):
        facts = _raw_facts({"x": bad})
        res = evaluate_profile(_profile({"x": {"min": 0, "max": 1}}), facts)
        assert res.checks[0].status != CheckStatus.PASS
        res = evaluate_profile(_profile({"x": {"equals": 1, "tol": 1}}), facts)
        assert res.checks[0].status != CheckStatus.PASS
        json.dumps(res.checks[0].model_dump(mode="json"), allow_nan=False)


def test_huge_and_tiny_numbers_no_crash():
    assert _status({"max": 1e308}, 1e308).status == CheckStatus.PASS
    assert _status({"min": 5e-324}, 0.0).status == CheckStatus.FAIL
    assert _status({"equals": 10**400}, 10**400).status == CheckStatus.PASS


# ---------------------------------------------------------------- purity / determinism


def test_message_no_path_leak_even_with_path_like_facts():
    leaks = ["/Users/secret/video.mp4", "C:\\Users\\secret\\clip.mov", "../../etc/passwd", "secret_name.mp4"]
    for leak in leaks:
        rules = {
            "a": {"equals": "h264"},
            "b": {"allowed": ["x"]},
            "c": {"min": 0},
            "d": {"target": 1, "tol": 1},
            "e": {"from_order": True},
        }
        oc = OrderContext(values={"e": leak})
        res = evaluate_profile(_profile(rules), _facts(a=leak, b=leak, c=leak, d=leak, e=leak), oc)
        for c in res.checks:
            assert leak not in c.message
            assert "/" not in c.message and "\\" not in c.message
            assert ".mp4" not in c.message and ".mov" not in c.message
        # no leak of the extension/file metadata either
        for c in res.checks:
            assert "secret" not in c.message


def test_messages_are_static_strings_independent_of_values():
    r1 = _status({"equals": "a"}, "AAA-1")
    r2 = _status({"equals": "a"}, "BBB-2")
    assert r1.message == r2.message


def test_checks_order_independent_of_input_dict_order():
    rule_ids = ["video.fps", "a.b", "z.z", "container.format", "m"]
    results = []
    for perm in itertools.islice(itertools.permutations(rule_ids), 12):
        rules = {rid: {"equals": 1} for rid in perm}
        facts = {rid: 1 for rid in reversed(perm)}
        res = evaluate_profile(_profile(rules), _facts_dict(facts))
        results.append([c.rule_id for c in res.checks])
    assert all(r == sorted(rule_ids) for r in results)


def test_flags_sorted_deduped():
    p = _profile(
        {"r": {"from_order": True}},
        [
            {"when": {"k": "a"}, "rules": {"r": {"equals": 1}}},
            {"when": {"k": "a"}, "rules": {"r": {"equals": 2}}},
        ],
    )
    oc = OrderContext(dimensions_unparseable=True, values={"k": "a"})
    res = evaluate_profile(p, _facts(), oc)
    assert res.flags == [Flag.ORDER_DIMENSIONS_UNPARSEABLE, Flag.PROFILE_CONFLICT]
    assert [f.value for f in res.flags] == sorted(f.value for f in res.flags)
    # same profile, repeated -> identical result
    assert res == evaluate_profile(p, _facts(), oc)


def test_conflict_evaluates_base_rules_not_merged():
    p = _profile(
        {"x": {"equals": 1}},
        [
            {"when": {"k": "a"}, "rules": {"x": {"equals": 2}}},
            {"when": {"k": "a"}, "rules": {"x": {"equals": 3}}},
        ],
    )
    res = evaluate_profile(p, _facts(k="a", x=2))
    assert res.flags == [Flag.PROFILE_CONFLICT]
    assert res.checks[0].status == CheckStatus.FAIL  # base equals=1, NOT either variant
    assert res.checks[0].required == 1


def test_evaluation_result_is_frozen():
    res = evaluate_profile(_profile({"x": {"equals": 1}}), _facts(x=1))
    with pytest.raises(Exception):
        res.checks = []


def test_checks_serialise_json_safe():
    p = _profile({"x": {"min": 0, "max": 2, "tol": 0.5}, "y": {"equals": 1, "tol_frames": 1},
                  "z": {"allowed": [1, "a"]}, "w": {"target": 1, "tol": 0.1, "tol_frames": 1}})
    res = evaluate_profile(p, _facts(x=1, y=1, z="a", w=1, **{"video.fps": 25}))
    json.dumps([c.model_dump(mode="json") for c in res.checks], allow_nan=False)


def test_required_repr_contract_shapes():
    c, _ = _one({"x": {"min": -24.0, "max": -22.0}}, {"x": -23.0})
    assert c.required == {"min": -24.0, "max": -22.0}
    c, _ = _one({"x": {"allowed": ["h264"]}}, {"x": "h264"})
    assert c.required == ["h264"]
    c, _ = _one({"x": {"equals": "1080x1920"}}, {"x": "1080x1920"})
    assert c.required == "1080x1920"


# ---------------------------------------------------------------- static / offline


def _imports(path):
    tree = ast.parse(path.read_text())
    mods = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            mods.add(node.module.split(".")[0])
    return mods


def test_evaluator_imports_no_domains_network_or_io():
    mods = _imports(EVALUATOR_SRC)
    forbidden = {
        "domains", "profiles", "socket", "urllib", "http", "requests", "subprocess",
        "os", "pathlib", "shutil", "ftplib", "smtplib", "ssl", "httpx", "aiohttp", "yaml",
    }
    assert not (mods & forbidden), mods & forbidden
    assert "open(" not in EVALUATOR_SRC.read_text()


def test_evaluator_no_cradle_or_platform_names():
    text = EVALUATOR_SRC.read_text().lower()
    assert "cradle" not in text


def test_python39_compat_syntax():
    src = EVALUATOR_SRC.read_text()
    tree = ast.parse(src, feature_version=(3, 9))
    assert "from __future__ import annotations" in src
    assert not any(isinstance(n, ast.Match) for n in ast.walk(tree)) if hasattr(ast, "Match") else True
    assert " | None" not in src.replace("|=", "")  # PEP604 only in annotations guarded by __future__


def test_init_exports():
    import engine

    for name in ("EvaluationResult", "evaluate_profile", "resolve_rules"):
        assert name in engine.__all__
        assert hasattr(engine, name)
    for name in engine.__all__:
        assert hasattr(engine, name), name
    assert len(engine.__all__) == len(set(engine.__all__))


def test_evaluation_makes_no_network_calls(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("network access attempted")

    monkeypatch.setattr(socket.socket, "connect", boom)
    monkeypatch.setattr(socket, "create_connection", boom)
    monkeypatch.setattr(socket, "getaddrinfo", boom)
    p = _profile({"x": {"equals": 1}}, [{"when": {"k": "a"}, "rules": {"x": {"equals": 2}}}])
    evaluate_profile(p, _facts(k="a", x=2))


def test_rule_specs_deepcopy_independent():
    p = _profile({"x": {"equals": 1}})
    rules, _ = resolve_rules(p, _facts())
    clone = copy.deepcopy(rules)
    assert clone == rules
    assert isinstance(rules["x"], RuleSpec)
