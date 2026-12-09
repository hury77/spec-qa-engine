"""Unit tests for engine.presenter (TASK-007)."""

from __future__ import annotations

import ast
import copy
import json
import socket
from pathlib import Path
from typing import Any, List

import pytest
import yaml
from pydantic import ValidationError

import engine
from engine import (
    BLOCKING_FLAGS,
    CheckResult,
    CheckSource,
    CheckStatus,
    ContractModel,
    Domain,
    Flag,
    HumanCheckItem,
    HumanFlagItem,
    HumanVerdictReport,
    Profile,
    ProfileOption,
    RuleSpec,
    RuleStrength,
    VariantSpec,
    Verdict,
    VerdictStatus,
    build_error_verdict,
    build_no_profile_verdict,
    build_not_applicable_verdict,
    present_profile,
    present_verdict,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
PROFILES_DIR = REPO_ROOT / "profiles" / "video"
PRESENTER_PATH = REPO_ROOT / "engine" / "presenter.py"
SAMPLE_SHA256 = "a" * 64

REQUIRED_KNOWN_RULES: List[str] = [
    "container.format",
    "video.codec",
    "video.profile",
    "video.pix_fmt",
    "video.width",
    "video.height",
    "video.resolution",
    "video.aspect_ratio",
    "video.fps",
    "video.duration_s",
    "video.bitrate_kbps",
    "video.field_order",
    "video.color_space",
    "video.color_primaries",
    "video.color_transfer",
    "audio.present",
    "audio.codec",
    "audio.sample_rate_hz",
    "audio.channels",
    "audio.bitrate_kbps",
    "audio.loudness.integrated",
    "audio.loudness.lra",
    "audio.true_peak_db",
]


@pytest.fixture(autouse=True)
def _block_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Guarantee 100% offline execution throughout presenter tests."""

    def _forbidden(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("Network access is strictly forbidden in spec-qa-engine.")

    monkeypatch.setattr(socket, "socket", _forbidden)
    monkeypatch.setattr(socket, "create_connection", _forbidden)


def _load_yaml_profile(filename: str) -> Profile:
    raw = yaml.safe_load((PROFILES_DIR / filename).read_text(encoding="utf-8"))
    return Profile.model_validate(raw)


def _make_check(
    rule_id: str = "video.codec",
    status: CheckStatus = CheckStatus.PASS,
    strength: RuleStrength = RuleStrength.REQUIRED,
    source: CheckSource = CheckSource.SPEC,
    measured: Any = "h264",
    required: Any = "h264",
    message: str = "ok",
) -> CheckResult:
    return CheckResult(
        rule_id=rule_id,
        status=status,
        strength=strength,
        source=source,
        measured=measured,
        required=required,
        message=message,
    )


def test_presenter_module_architecture_and_exports() -> None:
    source_code = PRESENTER_PATH.read_text(encoding="utf-8")
    tree = ast.parse(source_code)

    forbidden_roots = {
        "domains",
        "socket",
        "urllib",
        "http",
        "requests",
        "httpx",
        "subprocess",
        "pathlib",
        "os",
    }

    has_future_annotations = False
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                assert root not in forbidden_roots
        elif isinstance(node, ast.ImportFrom):
            if node.module == "__future__" and any(a.name == "annotations" for a in node.names):
                has_future_annotations = True
            if node.module:
                root = node.module.split(".")[0]
                assert root not in forbidden_roots

    assert has_future_annotations

    expected_exports = {
        "HumanCheckItem",
        "HumanFlagItem",
        "HumanVerdictReport",
        "ProfileOption",
        "present_profile",
        "present_verdict",
    }
    assert expected_exports.issubset(set(engine.__all__))

    for model_cls in (ProfileOption, HumanFlagItem, HumanCheckItem, HumanVerdictReport):
        assert issubclass(model_cls, ContractModel)


def test_contract_models_forbid_extra_and_non_finite_numbers() -> None:
    with pytest.raises(ValidationError):
        HumanFlagItem(
            code=Flag.PROFILE_STALE,
            blocking=True,
            label="Etykieta",
            description="Opis",
            unexpected="x",  # type: ignore[call-arg]
        )

    for bad_float in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValidationError):
            HumanCheckItem(
                rule_id="audio.true_peak_db",
                label="Szczyt rzeczywisty audio (dBTP)",
                status=CheckStatus.FAIL,
                status_label="Niezgodny",
                strength=RuleStrength.REQUIRED,
                source=CheckSource.SPEC,
                source_label="Specyfikacja profilu",
                measured=bad_float,
                required=-1.0,
                description="Opis",
            )
        with pytest.raises(ValidationError):
            HumanCheckItem(
                rule_id="audio.true_peak_db",
                label="Szczyt rzeczywisty audio (dBTP)",
                status=CheckStatus.FAIL,
                status_label="Niezgodny",
                strength=RuleStrength.REQUIRED,
                source=CheckSource.SPEC,
                source_label="Specyfikacja profilu",
                measured=-1.0,
                required={"max": bad_float},
                description="Opis",
            )


def test_present_profile_real_video_profiles_and_safe_zones() -> None:
    social = _load_yaml_profile("social_9x16_1080p.yaml")
    broadcast = _load_yaml_profile("broadcast_16x9_1080p25.yaml")

    social_before = social.model_dump(mode="json")
    social_opt = present_profile(social)
    assert social_opt.profile_id == "social.vertical.1080p"
    assert social_opt.domain == Domain.VIDEO
    assert social_opt.version == "1.0.0"
    assert social_opt.description == social.description
    assert social_opt.requires_order_duration is True
    assert len(social_opt.safe_zones) == 2
    assert social_opt.safe_zones[0].name == "title_safe"
    assert social_opt.safe_zones[0].kind == "margin"
    assert social_opt.safe_zones[1].name == "cta_overlay"
    assert social_opt.safe_zones[1].kind == "rect"

    # Mutating returned safe_zones must not mutate input profile
    social_opt.safe_zones.clear()
    assert social.model_dump(mode="json") == social_before

    broadcast_opt = present_profile(broadcast)
    assert broadcast_opt.profile_id == "broadcast.hd.1080p25"
    assert broadcast_opt.domain == Domain.VIDEO
    assert broadcast_opt.requires_order_duration is True
    assert [z.name for z in broadcast_opt.safe_zones] == ["action_safe", "title_safe"]

    serialized = json.dumps(broadcast_opt.model_dump(mode="json"), allow_nan=False)
    assert '"profile_id": "broadcast.hd.1080p25"' in serialized


def test_present_profile_requires_order_duration_from_rules_variants_or_false() -> None:
    base_profile = _load_yaml_profile("broadcast_16x9_1080p25.yaml")

    # 1. Fixed duration in rules, no variants -> False
    no_order_rules = dict(base_profile.rules)
    no_order_rules["video.duration_s"] = RuleSpec(equals=30.0, from_order=False)
    profile_fixed = base_profile.model_copy(update={"rules": no_order_rules, "variants": []})
    assert present_profile(profile_fixed).requires_order_duration is False

    # 2. No duration rule in base rules, but present with from_order=True in variants -> True
    rules_without_duration = {k: v for k, v in base_profile.rules.items() if k != "video.duration_s"}
    variant_with_order = VariantSpec(
        when={"video.fps": "25/1"},
        rules={"video.duration_s": RuleSpec(from_order=True, tol_frames=1)},
    )
    profile_variant_order = base_profile.model_copy(
        update={"rules": rules_without_duration, "variants": [variant_with_order]}
    )
    assert present_profile(profile_variant_order).requires_order_duration is True

    # 3. Fixed in base rules (from_order=False), but from_order=True in variant -> True
    profile_fixed_base_order_variant = base_profile.model_copy(
        update={"rules": no_order_rules, "variants": [variant_with_order]}
    )
    assert present_profile(profile_fixed_base_order_variant).requires_order_duration is True

    # 4. No duration rule with from_order anywhere -> False
    variant_without_order = VariantSpec(
        when={"video.fps": "25/1"},
        rules={"video.duration_s": RuleSpec(equals=15.0, from_order=False)},
    )
    profile_no_order_anywhere = base_profile.model_copy(
        update={"rules": rules_without_duration, "variants": [variant_without_order]}
    )
    assert present_profile(profile_no_order_anywhere).requires_order_duration is False


@pytest.mark.parametrize("bad_input", [None, "social.vertical.1080p", {}, 123])
def test_present_profile_rejects_invalid_types(bad_input: Any) -> None:
    with pytest.raises(TypeError):
        present_profile(bad_input)  # type: ignore[arg-type]


def test_present_verdict_all_six_verdict_statuses() -> None:
    verdicts = [
        Verdict(
            verdict=VerdictStatus.PASS,
            flags=[],
            profile_id="social.vertical.1080p",
            profile_sha256=SAMPLE_SHA256,
            checks=[_make_check(status=CheckStatus.PASS)],
        ),
        Verdict(
            verdict=VerdictStatus.FAIL,
            flags=[],
            profile_id="social.vertical.1080p",
            profile_sha256=SAMPLE_SHA256,
            checks=[_make_check(status=CheckStatus.FAIL, measured="vp9", required="h264")],
        ),
        Verdict(
            verdict=VerdictStatus.REVIEW,
            flags=[Flag.PROFILE_EXPIRED],
            profile_id="social.vertical.1080p",
            profile_sha256=SAMPLE_SHA256,
            checks=[_make_check(status=CheckStatus.PASS)],
        ),
        build_not_applicable_verdict("social.vertical.1080p", SAMPLE_SHA256),
        build_no_profile_verdict("social.vertical.1080p"),
        build_error_verdict("social.vertical.1080p", SAMPLE_SHA256),
    ]

    seen_labels = set()
    for verdict_obj in verdicts:
        report = present_verdict(verdict_obj)
        assert report.verdict == verdict_obj.verdict
        assert report.status_label.strip()
        assert report.summary.strip()
        assert report.profile_description is None
        assert report.safe_zones == []
        seen_labels.add(report.status_label)

    assert len(seen_labels) == 6


def test_present_verdict_all_five_flags_and_blocking_semantics() -> None:
    all_flags = list(Flag)
    assert len(all_flags) == 5

    verdict = Verdict(
        verdict=VerdictStatus.REVIEW,
        flags=list(reversed(all_flags)),
        profile_id="social.vertical.1080p",
        profile_sha256=SAMPLE_SHA256,
        checks=[],
    )
    # Intentionally scramble verdict.flags in-place to verify presenter sorts deterministically
    verdict.flags = [
        Flag.SPEC_HASH_UNVERIFIED,
        Flag.PROFILE_STALE,
        Flag.ORDER_DIMENSIONS_UNPARSEABLE,
        Flag.PROFILE_EXPIRED,
        Flag.PROFILE_CONFLICT,
    ]
    flags_snapshot = list(verdict.flags)

    report = present_verdict(verdict)
    assert verdict.flags == flags_snapshot  # input not mutated
    assert [f.code.value for f in report.flags] == sorted(f.value for f in Flag)

    by_code = {item.code: item for item in report.flags}
    assert set(by_code.keys()) == set(Flag)
    for flag, item in by_code.items():
        assert item.blocking is (flag in BLOCKING_FLAGS)
        assert item.label.strip()
        assert item.description.strip()

    assert by_code[Flag.SPEC_HASH_UNVERIFIED].blocking is False
    assert by_code[Flag.PROFILE_STALE].blocking is True
    assert by_code[Flag.PROFILE_EXPIRED].blocking is True
    assert by_code[Flag.PROFILE_CONFLICT].blocking is True
    assert by_code[Flag.ORDER_DIMENSIONS_UNPARSEABLE].blocking is True


def test_present_verdict_groups_all_five_check_statuses_and_three_sources() -> None:
    checks = [
        _make_check(
            rule_id="video.resolution",
            status=CheckStatus.FAIL,
            source=CheckSource.SPEC,
            measured="1280x720",
            required="1920x1080",
        ),
        _make_check(
            rule_id="audio.codec",
            status=CheckStatus.FAIL,
            source=CheckSource.SPEC,
            measured=None,
            required="aac",
        ),
        _make_check(
            rule_id="audio.loudness.integrated",
            status=CheckStatus.REVIEW,
            source=CheckSource.MEASUREMENT_MARGIN,
            measured=-15.3,
            required={"target": -14.0, "tol": 1.0},
        ),
        _make_check(
            rule_id="video.duration_s",
            status=CheckStatus.REVIEW,
            source=CheckSource.ORDER,
            measured=15.0,
            required=None,
            message="Order dimensions unparseable",
        ),
        _make_check(
            rule_id="video.fps",
            status=CheckStatus.PASS,
            source=CheckSource.SPEC,
            measured="25/1",
            required=["25/1", "30/1", "30000/1001"],
        ),
        _make_check(
            rule_id="video.aspect_ratio",
            status=CheckStatus.PASS,
            source=CheckSource.ORDER,
            measured="16:9",
            required="16:9",
        ),
        _make_check(
            rule_id="video.field_order",
            status=CheckStatus.INFO,
            strength=RuleStrength.INFO,
            source=CheckSource.SPEC,
            measured="progressive",
            required="progressive",
        ),
        _make_check(
            rule_id="video.bitrate_kbps",
            status=CheckStatus.NOT_SPECIFIED,
            strength=RuleStrength.INFO,
            source=CheckSource.ORDER,
            measured=8500,
            required=None,
        ),
    ]

    verdict = Verdict(
        verdict=VerdictStatus.FAIL,
        flags=[Flag.ORDER_DIMENSIONS_UNPARSEABLE],
        profile_id="broadcast.hd.1080p25",
        profile_sha256=SAMPLE_SHA256,
        checks=checks,
    )
    profile = _load_yaml_profile("broadcast_16x9_1080p25.yaml")

    verdict_before = copy.deepcopy(verdict.model_dump(mode="json"))
    profile_before = copy.deepcopy(profile.model_dump(mode="json"))

    report = present_verdict(verdict, profile=profile)

    assert verdict.model_dump(mode="json") == verdict_before
    assert profile.model_dump(mode="json") == profile_before

    assert report.profile_id == "broadcast.hd.1080p25"
    assert report.profile_sha256 == SAMPLE_SHA256
    assert report.profile_description == profile.description
    assert [z.name for z in report.safe_zones] == ["action_safe", "title_safe"]

    # Check deterministic sorting by rule_id in every group
    assert [c.rule_id for c in report.failed_items] == ["audio.codec", "video.resolution"]
    assert [c.rule_id for c in report.review_items] == [
        "audio.loudness.integrated",
        "video.duration_s",
    ]
    assert [c.rule_id for c in report.passed_items] == ["video.aspect_ratio", "video.fps"]
    assert [c.rule_id for c in report.info_items] == ["video.bitrate_kbps", "video.field_order"]
    assert {c.status for c in report.info_items} == {CheckStatus.INFO, CheckStatus.NOT_SPECIFIED}

    # Verify rational FPS "25/1" and aspect ratio "16:9" are preserved cleanly in descriptions
    fps_item = next(c for c in report.passed_items if c.rule_id == "video.fps")
    assert "25/1" in fps_item.description
    assert "30000/1001" in fps_item.description
    assert fps_item.source_label == "Specyfikacja profilu"

    margin_item = next(c for c in report.review_items if c.rule_id == "audio.loudness.integrated")
    assert margin_item.source == CheckSource.MEASUREMENT_MARGIN
    assert margin_item.source_label == "Margines pomiarowy"
    assert "marginesu pomiarowego" in margin_item.description

    order_item = next(c for c in report.review_items if c.rule_id == "video.duration_s")
    assert order_item.source == CheckSource.ORDER
    assert order_item.source_label == "Zlecenie produkcyjne"
    assert "nieparsowalnych wymiarów" in order_item.description

    missing_fact_item = next(c for c in report.failed_items if c.rule_id == "audio.codec")
    assert "Brak wymaganego faktu wejściowego" in missing_fact_item.description

    # Strict JSON serialization
    payload = report.model_dump(mode="json")
    encoded = json.dumps(payload, allow_nan=False, ensure_ascii=False)
    decoded = json.loads(encoded)
    assert decoded["verdict"] == "FAIL"
    assert len(decoded["failed_items"]) == 2


def test_known_rule_labels_and_safe_fallback_without_path_leakage() -> None:
    checks = [
        _make_check(rule_id=rule_id, status=CheckStatus.PASS, measured=1, required=1)
        for rule_id in REQUIRED_KNOWN_RULES
    ]
    checks.extend(
        [
            _make_check(
                rule_id="video.custom_gop_length",
                status=CheckStatus.PASS,
                measured=50,
                required=50,
            ),
            _make_check(
                rule_id="custom.vendor_metric",
                status=CheckStatus.REVIEW,
                source=CheckSource.ORDER,
                measured=10,
                required=None,
                message="Missing value in /Users/secret/orders/campaign.json",
            ),
            _make_check(
                rule_id="/Users/secret/Desktop/spot_final.mp4",
                status=CheckStatus.FAIL,
                measured="/Users/secret/Desktop/spot_final.mp4",
                required="C:\\Users\\Admin\\Videos\\reference.mov",
                message="Failed probing /Users/secret/Desktop/spot_final.mp4",
            ),
            _make_check(
                rule_id="tests/fixtures/sample.mp4",
                status=CheckStatus.FAIL,
                measured="tests/fixtures/sample.mp4",
                required="file:///tmp/secret/spec.yaml",
                message="Path tests/fixtures/sample.mp4 failed",
            ),
        ]
    )

    verdict = Verdict(
        verdict=VerdictStatus.FAIL,
        flags=[],
        profile_id="social.vertical.1080p",
        profile_sha256=SAMPLE_SHA256,
        checks=checks,
    )
    report = present_verdict(verdict)

    all_items = (
        report.failed_items
        + report.review_items
        + report.passed_items
        + report.info_items
    )
    by_id = {item.rule_id: item for item in all_items}

    # Every required known rule has a dedicated Polish label (not fallback)
    for rule_id in REQUIRED_KNOWN_RULES:
        label = by_id[rule_id].label
        assert label.strip()
        assert not label.startswith("Parametr")
        assert rule_id not in label

    # Clean unknown dotted rule gets readable Polish fallback
    assert by_id["video.custom_gop_length"].label == "Wideo: custom gop length"
    assert by_id["custom.vendor_metric"].label == "Parametr: custom / vendor metric"
    assert "Brak wartości w zleceniu produkcyjnym" in by_id["custom.vendor_metric"].description

    # No filesystem paths leaked into labels, descriptions, or summary
    forbidden_fragments = [
        "/Users/secret",
        "spot_final.mp4",
        "C:\\Users",
        "reference.mov",
        "tests/fixtures",
        "sample.mp4",
        "file:///tmp",
        "campaign.json",
    ]
    for item in all_items:
        for fragment in forbidden_fragments:
            assert fragment not in item.label
            assert fragment not in item.description
    for fragment in forbidden_fragments:
        assert fragment not in report.summary


def test_present_verdict_type_and_profile_mismatch_errors() -> None:
    social = _load_yaml_profile("social_9x16_1080p.yaml")
    broadcast = _load_yaml_profile("broadcast_16x9_1080p25.yaml")

    verdict = Verdict(
        verdict=VerdictStatus.PASS,
        flags=[],
        profile_id="social.vertical.1080p",
        profile_sha256=SAMPLE_SHA256,
        checks=[],
    )

    with pytest.raises(TypeError):
        present_verdict("not-a-verdict")  # type: ignore[arg-type]

    with pytest.raises(TypeError):
        present_verdict(verdict, profile="not-a-profile")  # type: ignore[arg-type]

    with pytest.raises(ValueError) as exc_info:
        present_verdict(verdict, profile=broadcast)

    # Error message must not leak paths or identifiers unnecessarily
    assert "/" not in str(exc_info.value)
    assert "\\" not in str(exc_info.value)

    # Matching profile succeeds
    matched = present_verdict(verdict, profile=social)
    assert matched.profile_id == "social.vertical.1080p"
    assert matched.profile_description == social.description
    assert len(matched.safe_zones) == 2

    # Verdict with profile_id=None and provided profile is allowed per contract
    error_verdict = build_error_verdict(profile_id=None)
    error_with_profile = present_verdict(error_verdict, profile=social)
    assert error_with_profile.profile_id is None
    assert error_with_profile.profile_description == social.description
    assert len(error_with_profile.safe_zones) == 2


def test_all_check_status_and_source_combinations_and_deep_immutability() -> None:
    mutable_required = ["25/1", "30/1"]
    checks: List[CheckResult] = []
    idx = 0
    for status in CheckStatus:
        for source in CheckSource:
            idx += 1
            req: Any = mutable_required if idx == 1 else {"min": -24.0, "max": -22.0}
            meas: Any = "25/1" if idx % 2 == 1 else True
            checks.append(
                _make_check(
                    rule_id=f"video.rule_{idx:02d}",
                    status=status,
                    source=source,
                    measured=meas,
                    required=req,
                )
            )

    verdict = Verdict(
        verdict=VerdictStatus.FAIL,
        flags=[Flag.PROFILE_STALE, Flag.PROFILE_EXPIRED],
        profile_id="social.vertical.1080p",
        profile_sha256=SAMPLE_SHA256,
        checks=checks,
    )
    report = present_verdict(verdict)
    all_items = (
        report.failed_items
        + report.review_items
        + report.passed_items
        + report.info_items
    )
    assert len(all_items) == len(CheckStatus) * len(CheckSource)
    assert len({item.status_label for item in all_items}) == len(CheckStatus)
    assert len({item.source_label for item in all_items}) == len(CheckSource)
    assert "Aktywne flagi blokujące (2)" in report.summary

    # Mutating nested list in report must not mutate original CheckResult
    first_item = next(item for item in all_items if item.rule_id == "video.rule_01")
    first_item.required.append("60/1")
    assert verdict.checks[0].required == ["25/1", "30/1"]

