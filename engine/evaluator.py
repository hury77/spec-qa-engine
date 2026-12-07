"""Deterministic offline rule evaluator and variant resolver for spec-qa-engine."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from fractions import Fraction
from typing import Any, Dict, List, Optional, Tuple

from engine.schema import (
    CheckResult,
    CheckSource,
    CheckStatus,
    FactSet,
    Flag,
    OnMissing,
    OrderContext,
    Profile,
    RuleSpec,
    RuleStrength,
    ScalarValue,
    VariantConditionValue,
)

_RESOLUTION_RE = re.compile(r"^([1-9][0-9]*)[xX]([1-9][0-9]*)$")
_RATIONAL_STR_RE = re.compile(r"^([0-9]+)/([0-9]+)$")
_DECIMAL_STR_RE = re.compile(r"^(?:[1-9][0-9]*|0)(?:\.[0-9]+)?$")


@dataclass(frozen=True)
class EvaluationResult:
    """Immutable deterministic result of evaluating a Profile against a FactSet."""

    checks: List[CheckResult]
    flags: List[Flag]

    def __post_init__(self) -> None:
        sorted_checks = sorted(self.checks, key=lambda check: check.rule_id)
        sorted_flags = sorted(set(self.flags), key=lambda flag: flag.value)
        object.__setattr__(self, "checks", sorted_checks)
        object.__setattr__(self, "flags", sorted_flags)


def _parse_resolution(value: Any) -> Optional[Tuple[int, int]]:
    """Parse canonical 'WxH' / 'WXH' positive integer resolution strings."""
    if not isinstance(value, str):
        return None
    match = _RESOLUTION_RE.fullmatch(value.strip())
    if match is None:
        return None
    width = int(match.group(1))
    height = int(match.group(2))
    if width <= 0 or height <= 0:
        return None
    return (width, height)


def _parse_positive_rational_str(value: str) -> Optional[Fraction]:
    """Parse positive rational ('N/D') or positive decimal/integer strings to Fraction.

    Rejects zero denominators, negative or zero values, non-finite representations,
    leading-zero integer strings (except '0.x'), and arbitrary non-numeric text.
    """
    stripped = value.strip()
    if not stripped:
        return None

    rational_match = _RATIONAL_STR_RE.fullmatch(stripped)
    if rational_match is not None:
        numerator = int(rational_match.group(1))
        denominator = int(rational_match.group(2))
        if denominator <= 0 or numerator <= 0:
            return None
        return Fraction(numerator, denominator)

    if _DECIMAL_STR_RE.fullmatch(stripped):
        frac = Fraction(stripped)
        if frac <= 0:
            return None
        return frac

    return None


def _number_to_fraction(value: Any) -> Optional[Fraction]:
    """Convert strict Python int/float (excluding bool and non-finite floats) to Fraction."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return Fraction(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            return None
        return Fraction(str(value))
    return None


def _parse_numeric_value(value: Any) -> Optional[Fraction]:
    """Convert numeric scalars or positive rational/FPS strings to exact Fraction."""
    num_frac = _number_to_fraction(value)
    if num_frac is not None:
        return num_frac
    if isinstance(value, str):
        return _parse_positive_rational_str(value)
    return None


def _parse_fps_fraction(value: Any) -> Optional[Fraction]:
    """Parse an FPS value into a strictly positive Fraction, or None if invalid."""
    frac = _parse_numeric_value(value)
    if frac is None or frac <= 0:
        return None
    return frac


def _scalars_equal(left: Any, right: Any) -> bool:
    """Compare two scalar values deterministically without float drift or bool/int coercion."""
    if left is None or right is None:
        return False

    if isinstance(left, bool) or isinstance(right, bool):
        return isinstance(left, bool) and isinstance(right, bool) and (left is right)

    left_res = _parse_resolution(left)
    right_res = _parse_resolution(right)
    if left_res is not None or right_res is not None:
        return left_res is not None and right_res is not None and left_res == right_res

    left_num = _parse_numeric_value(left)
    right_num = _parse_numeric_value(right)
    if left_num is not None and right_num is not None:
        return left_num == right_num
    if left_num is not None or right_num is not None:
        return False

    if isinstance(left, str) and isinstance(right, str):
        return left == right

    return False


def _matches_when_condition(observed: Any, expected: VariantConditionValue) -> bool:
    if observed is None:
        return False
    if isinstance(expected, list):
        return any(_scalars_equal(observed, item) for item in expected)
    return _scalars_equal(observed, expected)


def resolve_rules(
    profile: Profile,
    fact_set: FactSet,
    order_context: Optional[OrderContext] = None,
) -> Tuple[Dict[str, RuleSpec], List[Flag]]:
    """Resolve conditional profile variants against FactSet and optional OrderContext.

    - 0 matching variants: returns a copy of base profile.rules and no flags.
    - 1 matching variant: replaces matching rule keys wholesale (no deep-merge).
    - >1 matching variants: fail-closed; returns base profile.rules with PROFILE_CONFLICT.
    """
    base_rules: Dict[str, RuleSpec] = dict(profile.rules)
    if not profile.variants:
        return base_rules, []

    matched_variants = []
    for variant in profile.variants:
        all_matched = True
        for cond_key, expected_val in variant.when.items():
            observed = fact_set.facts.get(cond_key)
            if observed is None and order_context is not None:
                observed = order_context.values.get(cond_key)
            if not _matches_when_condition(observed, expected_val):
                all_matched = False
                break
        if all_matched:
            matched_variants.append(variant)

    if len(matched_variants) == 0:
        return base_rules, []

    if len(matched_variants) > 1:
        return base_rules, [Flag.PROFILE_CONFLICT]

    winning_variant = matched_variants[0]
    resolved_rules = dict(base_rules)
    for rule_id, replacement_rule in winning_variant.rules.items():
        resolved_rules[rule_id] = replacement_rule
    return resolved_rules, []


def _missing_fact_status(rule: RuleSpec) -> CheckStatus:
    if rule.strength == RuleStrength.INFO:
        return CheckStatus.INFO
    if rule.strength == RuleStrength.REQUIRED and rule.on_missing == OnMissing.FAIL:
        return CheckStatus.FAIL
    return CheckStatus.REVIEW


def _violation_status(strength: RuleStrength) -> CheckStatus:
    if strength == RuleStrength.INFO:
        return CheckStatus.INFO
    if strength == RuleStrength.REVIEW:
        return CheckStatus.REVIEW
    return CheckStatus.FAIL


def _pass_status(strength: RuleStrength) -> CheckStatus:
    if strength == RuleStrength.INFO:
        return CheckStatus.INFO
    return CheckStatus.PASS


def _build_required_repr(
    rule: RuleSpec,
    order_value: Optional[ScalarValue] = None,
) -> Any:
    """Build JSON-safe canonical representation of a rule's requirement."""
    has_range = rule.min is not None or rule.max is not None
    range_dict: Dict[str, Any] = {}
    if rule.min is not None:
        range_dict["min"] = rule.min
    if rule.max is not None:
        range_dict["max"] = rule.max

    primary: Any = None
    has_primary = False

    if rule.from_order:
        has_primary = True
        if order_value is None:
            primary = None
        elif rule.tol is not None or rule.tol_frames is not None:
            primary_dict: Dict[str, Any] = {"target": order_value}
            if rule.tol is not None:
                primary_dict["tol"] = rule.tol
            if rule.tol_frames is not None:
                primary_dict["tol_frames"] = rule.tol_frames
            primary = primary_dict
        else:
            primary = order_value
    elif rule.equals is not None:
        has_primary = True
        if rule.tol is not None or rule.tol_frames is not None:
            eq_dict: Dict[str, Any] = {"equals": rule.equals}
            if rule.tol is not None:
                eq_dict["tol"] = rule.tol
            if rule.tol_frames is not None:
                eq_dict["tol_frames"] = rule.tol_frames
            primary = eq_dict
        else:
            primary = rule.equals
    elif rule.allowed is not None:
        has_primary = True
        primary = list(rule.allowed)
    elif rule.target is not None:
        has_primary = True
        target_dict: Dict[str, Any] = {"target": rule.target, "tol": rule.tol}
        if rule.tol_frames is not None:
            target_dict["tol_frames"] = rule.tol_frames
        primary = target_dict

    if has_primary and has_range:
        combined: Dict[str, Any] = dict(range_dict)
        if isinstance(primary, dict):
            combined.update(primary)
        elif rule.allowed is not None:
            combined["allowed"] = primary
        else:
            combined["equals"] = primary
        return combined

    if has_primary:
        return primary

    if rule.tol is not None:
        range_dict["tol"] = rule.tol
    if rule.tol_frames is not None:
        range_dict["tol_frames"] = rule.tol_frames
    return range_dict


def _evaluate_target_or_equals(
    rule: RuleSpec,
    measured: Any,
    expected_value: ScalarValue,
    base_source: CheckSource,
    frame_tol: Fraction,
) -> Tuple[CheckStatus, CheckSource, str]:
    has_numeric_tol = rule.tol is not None or rule.tol_frames is not None
    margin_frac = _number_to_fraction(rule.measurement_margin) or Fraction(0)
    expected_frac = _parse_numeric_value(expected_value)

    if has_numeric_tol or (margin_frac > 0 and expected_frac is not None):
        if expected_frac is None:
            return (
                _violation_status(rule.strength),
                base_source,
                "Numeric tolerance cannot be applied to a non-numeric expected value.",
            )
        measured_frac = _parse_numeric_value(measured)
        if measured_frac is None:
            return (
                _violation_status(rule.strength),
                base_source,
                "Measured value has incompatible type for numeric comparison.",
            )

        base_tol = _number_to_fraction(rule.tol) if rule.tol is not None else Fraction(0)
        if base_tol is None:
            return (
                _violation_status(rule.strength),
                base_source,
                "Invalid numeric tolerance configuration.",
            )
        total_tol = base_tol + frame_tol
        diff = abs(measured_frac - expected_frac)

        if diff <= total_tol:
            return (
                _pass_status(rule.strength),
                base_source,
                "Measured value matches target within tolerance.",
            )
        if margin_frac > 0 and diff <= total_tol + margin_frac:
            if rule.strength == RuleStrength.INFO:
                return (
                    CheckStatus.INFO,
                    base_source,
                    "Measured value is within measurement margin (informational).",
                )
            return (
                CheckStatus.REVIEW,
                CheckSource.MEASUREMENT_MARGIN,
                "Measured value exceeds tolerance but falls within measurement margin.",
            )
        return (
            _violation_status(rule.strength),
            base_source,
            "Measured value is outside allowed tolerance.",
        )

    if _scalars_equal(measured, expected_value):
        return (
            _pass_status(rule.strength),
            base_source,
            "Measured value matches specification.",
        )
    return (
        _violation_status(rule.strength),
        base_source,
        "Measured value does not match required value.",
    )


def _evaluate_range(
    rule: RuleSpec,
    measured: Any,
    base_source: CheckSource,
    frame_tol: Fraction,
    apply_extra_tol: bool,
) -> Tuple[CheckStatus, CheckSource, str]:
    measured_frac = _parse_numeric_value(measured)
    if measured_frac is None:
        return (
            _violation_status(rule.strength),
            base_source,
            "Measured value has incompatible type for numeric range comparison.",
        )

    extra_tol = Fraction(0)
    if apply_extra_tol:
        base_tol = _number_to_fraction(rule.tol) if rule.tol is not None else Fraction(0)
        if base_tol is None:
            return (
                _violation_status(rule.strength),
                base_source,
                "Invalid numeric tolerance configuration.",
            )
        extra_tol = base_tol + frame_tol

    margin_frac = _number_to_fraction(rule.measurement_margin) or Fraction(0)
    violation = Fraction(0)
    violated_min = False
    violated_max = False

    if rule.min is not None:
        min_frac = _number_to_fraction(rule.min)
        if min_frac is None:
            return (
                _violation_status(rule.strength),
                base_source,
                "Invalid minimum bound configuration.",
            )
        lower_bound = min_frac - extra_tol
        if measured_frac < lower_bound:
            violation = lower_bound - measured_frac
            violated_min = True

    if rule.max is not None:
        max_frac = _number_to_fraction(rule.max)
        if max_frac is None:
            return (
                _violation_status(rule.strength),
                base_source,
                "Invalid maximum bound configuration.",
            )
        upper_bound = max_frac + extra_tol
        if measured_frac > upper_bound:
            upper_violation = measured_frac - upper_bound
            if upper_violation > violation:
                violation = upper_violation
            violated_max = True

    if not violated_min and not violated_max:
        return (
            _pass_status(rule.strength),
            base_source,
            "Measured value is within required range.",
        )

    if margin_frac > 0 and violation <= margin_frac:
        if rule.strength == RuleStrength.INFO:
            return (
                CheckStatus.INFO,
                base_source,
                "Measured value is within range measurement margin (informational).",
            )
        return (
            CheckStatus.REVIEW,
            CheckSource.MEASUREMENT_MARGIN,
            "Measured value violates range limit but falls within measurement margin.",
        )

    if violated_min:
        msg = "Measured value is below minimum required threshold."
    else:
        msg = "Measured value exceeds maximum allowed threshold."
    return (_violation_status(rule.strength), base_source, msg)


_STATUS_SEVERITY: Dict[CheckStatus, int] = {
    CheckStatus.PASS: 0,
    CheckStatus.INFO: 0,
    CheckStatus.REVIEW: 1,
    CheckStatus.FAIL: 2,
}


def _combine_outcomes(
    first: Tuple[CheckStatus, CheckSource, str],
    second: Tuple[CheckStatus, CheckSource, str],
) -> Tuple[CheckStatus, CheckSource, str]:
    if _STATUS_SEVERITY[second[0]] > _STATUS_SEVERITY[first[0]]:
        return second
    if _STATUS_SEVERITY[first[0]] > _STATUS_SEVERITY[second[0]]:
        return first
    if first[0] == CheckStatus.REVIEW:
        if first[1] != CheckSource.MEASUREMENT_MARGIN:
            return first
        if second[1] != CheckSource.MEASUREMENT_MARGIN:
            return second
    return first


def _sanitize_measured_for_json(value: Any) -> Any:
    """Ensure non-finite float values injected bypassing schema validation do not crash CheckResult."""
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _evaluate_single_rule(
    rule_id: str,
    rule: RuleSpec,
    fact_set: FactSet,
    order_context: Optional[OrderContext],
) -> CheckResult:
    base_source = CheckSource.ORDER if rule.from_order else CheckSource.SPEC
    raw_measured = fact_set.facts.get(rule_id)
    measured_json = _sanitize_measured_for_json(raw_measured)
    order_value: Optional[ScalarValue] = None

    if rule.from_order:
        if order_context is not None and order_context.dimensions_unparseable:
            unparseable_status = (
                CheckStatus.INFO
                if rule.strength == RuleStrength.INFO
                else CheckStatus.REVIEW
            )
            return CheckResult(
                rule_id=rule_id,
                status=unparseable_status,
                strength=rule.strength,
                source=CheckSource.ORDER,
                measured=measured_json,
                required=None,
                message="Order dimensions are unparseable; manual review required.",
            )

        if order_context is None or rule_id not in order_context.values:
            return CheckResult(
                rule_id=rule_id,
                status=CheckStatus.NOT_SPECIFIED,
                strength=rule.strength,
                source=CheckSource.ORDER,
                measured=measured_json,
                required=None,
                message="Requirement is not specified in order context.",
            )

        order_value = order_context.values[rule_id]

    required_repr = _build_required_repr(rule, order_value=order_value)

    if rule_id not in fact_set.facts or raw_measured is None:
        return CheckResult(
            rule_id=rule_id,
            status=_missing_fact_status(rule),
            strength=rule.strength,
            source=base_source,
            measured=None,
            required=required_repr,
            message="Required fact is missing from extracted facts.",
        )

    frame_tol = Fraction(0)
    if rule.tol_frames is not None:
        fps_frac = _parse_fps_fraction(fact_set.facts.get("video.fps"))
        if fps_frac is None:
            return CheckResult(
                rule_id=rule_id,
                status=_missing_fact_status(rule),
                strength=rule.strength,
                source=base_source,
                measured=measured_json,
                required=required_repr,
                message="Cannot evaluate frame tolerance without valid positive video.fps.",
            )
        frame_tol = Fraction(rule.tol_frames) / fps_frac

    outcomes: List[Tuple[CheckStatus, CheckSource, str]] = []
    has_primary = False

    if rule.from_order and order_value is not None:
        has_primary = True
        outcomes.append(
            _evaluate_target_or_equals(
                rule=rule,
                measured=raw_measured,
                expected_value=order_value,
                base_source=base_source,
                frame_tol=frame_tol,
            )
        )
    elif rule.equals is not None:
        has_primary = True
        outcomes.append(
            _evaluate_target_or_equals(
                rule=rule,
                measured=raw_measured,
                expected_value=rule.equals,
                base_source=base_source,
                frame_tol=frame_tol,
            )
        )
    elif rule.allowed is not None:
        has_primary = True
        if any(_scalars_equal(raw_measured, item) for item in rule.allowed):
            outcomes.append(
                (
                    _pass_status(rule.strength),
                    base_source,
                    "Measured value is in allowed set.",
                )
            )
        else:
            outcomes.append(
                (
                    _violation_status(rule.strength),
                    base_source,
                    "Measured value is not in allowed set.",
                )
            )
    elif rule.target is not None:
        has_primary = True
        outcomes.append(
            _evaluate_target_or_equals(
                rule=rule,
                measured=raw_measured,
                expected_value=rule.target,
                base_source=base_source,
                frame_tol=frame_tol,
            )
        )

    if rule.min is not None or rule.max is not None:
        outcomes.append(
            _evaluate_range(
                rule=rule,
                measured=raw_measured,
                base_source=base_source,
                frame_tol=frame_tol,
                apply_extra_tol=not has_primary,
            )
        )

    final_outcome = outcomes[0]
    for extra_outcome in outcomes[1:]:
        final_outcome = _combine_outcomes(final_outcome, extra_outcome)

    status, source, message = final_outcome
    return CheckResult(
        rule_id=rule_id,
        status=status,
        strength=rule.strength,
        source=source,
        measured=measured_json,
        required=required_repr,
        message=message,
    )


def evaluate_profile(
    profile: Profile,
    fact_set: FactSet,
    order_context: Optional[OrderContext] = None,
) -> EvaluationResult:
    """Evaluate a Profile against a FactSet and optional OrderContext deterministically."""
    resolved_rules, flags = resolve_rules(profile, fact_set, order_context)
    all_flags = list(flags)

    if order_context is not None and order_context.dimensions_unparseable:
        all_flags.append(Flag.ORDER_DIMENSIONS_UNPARSEABLE)

    checks: List[CheckResult] = []
    for rule_id in sorted(resolved_rules.keys()):
        rule = resolved_rules[rule_id]
        checks.append(
            _evaluate_single_rule(
                rule_id=rule_id,
                rule=rule,
                fact_set=fact_set,
                order_context=order_context,
            )
        )

    return EvaluationResult(checks=checks, flags=all_flags)
