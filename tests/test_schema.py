"""Unit tests for strict Pydantic v2 contracts in engine.schema."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Dict

import pytest
from pydantic import ValidationError

from engine.schema import (
    CheckResult,
    CheckSource,
    CheckStatus,
    Domain,
    FactSet,
    Flag,
    OnMissing,
    OrderContext,
    Profile,
    ReviewSpec,
    RuleSpec,
    RuleStrength,
    RuntimeSpecContext,
    SafeZoneSpec,
    SourceFileSpec,
    SourceSpec,
    VariantSpec,
    Verdict,
    VerdictStatus,
)

VALID_SHA256 = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
VALID_SHA256_UPPER = VALID_SHA256.upper()


def _base_profile_dict() -> Dict[str, Any]:
    return {
        "profile_id": "xr.es.tvc_hd",
        "domain": "video",
        "version": "1.0.0",
        "description": "Spanish HD broadcast TVC specification",
        "source": {
            "url": "https://example.com/spec",
            "files": [
                {
                    "name": "spec_2026_v2.pdf",
                    "sha256": VALID_SHA256,
                }
            ],
        },
        "review": {
            "reviewed_by": "qa-team",
            "reviewed_on": "2026-11-15",
            "valid_months": 6,
        },
        "rules": {
            "video.codec": {"equals": "h264"},
            "video.fps": {"allowed": ["25/1"]},
            "audio.loudness.integrated": {
                "target": -23.0,
                "tol": 1.0,
                "measure": "ebu_r128",
                "measurement_margin": 0.2,
                "strength": "required",
                "on_missing": "fail",
            },
            "video.duration_s": {
                "from_order": True,
                "tol_frames": 1,
            },
        },
        "variants": [
            {
                "when": {"video.aspect_ratio": "9:16"},
                "rules": {
                    "video.resolution": {
                        "equals": "1080x1920",
                        "strength": "required",
                    }
                },
            }
        ],
        "safe_zones": [
            {
                "name": "title_safe",
                "top_pct": 10.0,
                "bottom_pct": 15.0,
                "left_pct": 5.0,
                "right_pct": 5.0,
            },
            {
                "name": "cta_overlay",
                "x_pct": 0.0,
                "y_pct": 80.0,
                "w_pct": 100.0,
                "h_pct": 20.0,
            },
        ],
    }


def _base_factset_dict() -> Dict[str, Any]:
    return {
        "schema_version": "1.0",
        "domain": "video",
        "file_extension": ".mp4",
        "file_size_bytes": 15482910,
        "facts": {
            "container.format": "mov,mp4,m4a,3gp,3g2,mj2",
            "video.codec": "h264",
            "video.width": 1080,
            "video.height": 1920,
            "video.duration_s": 15.0,
            "audio.present": True,
            "subtitle.codec": None,
        },
        "raw_probe": {
            "format": {"format_name": "mov,mp4,m4a,3gp,3g2,mj2"},
            "streams": [],
        },
        "extraction_errors": [],
    }


class TestEnums:
    def test_enum_values_match_contract(self) -> None:
        assert {e.value for e in Domain} == {"video", "html5"}
        assert {e.value for e in RuleStrength} == {"required", "review", "info"}
        assert {e.value for e in OnMissing} == {"review", "fail"}
        assert {e.value for e in VerdictStatus} == {
            "PASS",
            "FAIL",
            "REVIEW",
            "NOT_APPLICABLE",
            "NO_PROFILE",
            "ERROR",
        }
        assert {e.value for e in CheckStatus} == {
            "PASS",
            "FAIL",
            "REVIEW",
            "INFO",
            "NOT_SPECIFIED",
        }
        assert {e.value for e in CheckSource} == {
            "spec",
            "order",
            "measurement_margin",
        }
        assert {e.value for e in Flag} == {
            "PROFILE_STALE",
            "PROFILE_EXPIRED",
            "PROFILE_CONFLICT",
            "ORDER_DIMENSIONS_UNPARSEABLE",
            "SPEC_HASH_UNVERIFIED",
        }


class TestProfileAndRuleSpec:
    def test_valid_full_profile_and_roundtrip(self) -> None:
        profile = Profile.model_validate(_base_profile_dict())
        assert profile.profile_id == "xr.es.tvc_hd"
        assert profile.domain is Domain.VIDEO
        assert profile.review.reviewed_on == date(2026, 11, 15)
        assert profile.safe_zones[0].kind == "margin"
        assert profile.safe_zones[1].kind == "rect"

        dumped = profile.model_dump()
        revalidated = Profile.model_validate(dumped)
        assert revalidated == profile

    @pytest.mark.parametrize(
        "model_cls,payload",
        [
            (Profile, {**_base_profile_dict(), "unknown_top": 1}),
            (SourceFileSpec, {"name": "a.pdf", "sha256": VALID_SHA256, "extra": True}),
            (SourceSpec, {"url": None, "extra": "x"}),
            (
                ReviewSpec,
                {
                    "reviewed_by": "qa",
                    "reviewed_on": "2026-11-15",
                    "valid_months": 6,
                    "extra": 1,
                },
            ),
            (RuleSpec, {"equals": "h264", "unknown_op": 5}),
            (
                VariantSpec,
                {
                    "when": {"video.aspect_ratio": "9:16"},
                    "rules": {"video.codec": {"equals": "h264"}},
                    "extra": 1,
                },
            ),
            (
                SafeZoneSpec,
                {
                    "name": "title",
                    "top_pct": 5.0,
                    "bottom_pct": 5.0,
                    "left_pct": 5.0,
                    "right_pct": 5.0,
                    "extra": 1.0,
                },
            ),
        ],
    )
    def test_extra_fields_forbidden_everywhere(
        self, model_cls: Any, payload: Dict[str, Any]
    ) -> None:
        with pytest.raises(ValidationError):
            model_cls.model_validate(payload)

    @pytest.mark.parametrize("bad_id", ["", "   ", "nodot", ".leading", "trailing.", "a..b", "a/b.c"])
    def test_invalid_profile_id_rejected(self, bad_id: str) -> None:
        data = _base_profile_dict()
        data["profile_id"] = bad_id
        with pytest.raises(ValidationError):
            Profile.model_validate(data)

    def test_source_spec_url_key_required_but_nullable_or_empty(self) -> None:
        assert SourceSpec.model_validate({"url": None}).files == []
        assert SourceSpec.model_validate({"url": ""}).url == ""
        with pytest.raises(ValidationError):
            SourceSpec.model_validate({})

    def test_source_file_sha256_validation_and_normalization(self) -> None:
        sf = SourceFileSpec(name="spec.pdf", sha256=VALID_SHA256_UPPER)
        assert sf.sha256 == VALID_SHA256

        for invalid_sha in ["", "abc", "0" * 63, "0" * 65, "g" * 64, " " + ("0" * 63)]:
            with pytest.raises(ValidationError):
                SourceFileSpec(name="spec.pdf", sha256=invalid_sha)

        with pytest.raises(ValidationError):
            SourceFileSpec(name="   ", sha256=VALID_SHA256)

    @pytest.mark.parametrize("bad_months", [0, -1, -12, True])
    def test_review_spec_rejects_non_positive_valid_months(self, bad_months: Any) -> None:
        with pytest.raises(ValidationError):
            ReviewSpec.model_validate(
                {
                    "reviewed_by": "qa",
                    "reviewed_on": "2026-11-15",
                    "valid_months": bad_months,
                }
            )

    def test_review_spec_date_formats(self) -> None:
        rev = ReviewSpec(reviewed_by="qa", reviewed_on=date(2026, 11, 15), valid_months=3)
        assert rev.reviewed_on == date(2026, 11, 15)

        for bad_date in [
            "2026/11/15",
            "15-11-2026",
            "2026-11-15T00:00:00",
            datetime(2026, 11, 15, 12, 0),
            1700000000,
            "2026-02-30",
        ]:
            with pytest.raises(ValidationError):
                ReviewSpec.model_validate(
                    {
                        "reviewed_by": "qa",
                        "reviewed_on": bad_date,
                        "valid_months": 6,
                    }
                )

    @pytest.mark.parametrize(
        "rule_payload",
        [
            {},
            {"tol": 1.0},
            {"tol_frames": 2},
            {"measurement_margin": 0.5},
            {"measure": "ebu_r128"},
            {"strength": "review", "on_missing": "fail"},
            {"from_order": False},
        ],
    )
    def test_rule_spec_without_evaluation_condition_rejected(
        self, rule_payload: Dict[str, Any]
    ) -> None:
        with pytest.raises(ValidationError):
            RuleSpec.model_validate(rule_payload)

    def test_rule_spec_falsy_scalar_conditions_allowed(self) -> None:
        assert RuleSpec(equals=False).equals is False
        assert RuleSpec(equals=0).equals == 0
        assert RuleSpec(equals="").equals == ""
        assert RuleSpec(min=0, max=0).min == 0
        assert RuleSpec(target=0, tol=0).target == 0
        assert RuleSpec(from_order=True).from_order is True

    @pytest.mark.parametrize(
        "exclusive_payload",
        [
            {"equals": "h264", "allowed": ["h264", "hevc"]},
            {"equals": -23.0, "target": -23.0, "tol": 1.0},
            {"allowed": [-23.0], "target": -23.0, "tol": 1.0},
            {"equals": 1, "allowed": [1], "target": 1, "tol": 0},
        ],
    )
    def test_rule_spec_mutually_exclusive_operators_rejected(
        self, exclusive_payload: Dict[str, Any]
    ) -> None:
        with pytest.raises(ValidationError):
            RuleSpec.model_validate(exclusive_payload)

    def test_rule_spec_target_requires_tol_and_non_negative_tolerances(self) -> None:
        with pytest.raises(ValidationError):
            RuleSpec(target=-23.0)
        with pytest.raises(ValidationError):
            RuleSpec(target=-23.0, tol_frames=1)
        with pytest.raises(ValidationError):
            RuleSpec(target=-23.0, tol=-0.1)
        with pytest.raises(ValidationError):
            RuleSpec(equals=25, tol=-1)
        with pytest.raises(ValidationError):
            RuleSpec(from_order=True, tol_frames=-1)
        with pytest.raises(ValidationError):
            RuleSpec(min=-24.0, max=-22.0, measurement_margin=-0.01)

    def test_rule_spec_min_gt_max_and_empty_allowed_rejected(self) -> None:
        with pytest.raises(ValidationError):
            RuleSpec(min=10, max=5)
        with pytest.raises(ValidationError):
            RuleSpec(allowed=[])

    def test_variant_spec_validation(self) -> None:
        v = VariantSpec.model_validate(
            {
                "when": {"video.aspect_ratio": ["9:16", "4:5"], "audio.channels": 2},
                "rules": {"video.codec": {"equals": "h264"}},
            }
        )
        assert v.when["audio.channels"] == 2

        for bad_variant in [
            {"when": {}, "rules": {"video.codec": {"equals": "h264"}}},
            {"when": {"a": 1}, "rules": {}},
            {"when": {"a": []}, "rules": {"video.codec": {"equals": "h264"}}},
            {"when": {"a": {"nested": 1}}, "rules": {"video.codec": {"equals": "h264"}}},
            {"when": {"a": None}, "rules": {"video.codec": {"equals": "h264"}}},
        ]:
            with pytest.raises(ValidationError):
                VariantSpec.model_validate(bad_variant)

    @pytest.mark.parametrize(
        "bad_safe_zone",
        [
            # Out of [0, 100]
            {"name": "m", "top_pct": -1.0, "bottom_pct": 10.0, "left_pct": 5.0, "right_pct": 5.0},
            {"name": "m", "top_pct": 101.0, "bottom_pct": 0.0, "left_pct": 5.0, "right_pct": 5.0},
            {"name": "r", "x_pct": -0.1, "y_pct": 0.0, "w_pct": 50.0, "h_pct": 50.0},
            {"name": "r", "x_pct": 0.0, "y_pct": 0.0, "w_pct": 100.1, "h_pct": 50.0},
            # Margin sum >= 100 (strictly < 100 required)
            {"name": "m", "top_pct": 10.0, "bottom_pct": 10.0, "left_pct": 50.0, "right_pct": 50.0},
            {"name": "m", "top_pct": 40.0, "bottom_pct": 60.0, "left_pct": 5.0, "right_pct": 5.0},
            {"name": "m", "top_pct": 60.0, "bottom_pct": 50.0, "left_pct": 5.0, "right_pct": 5.0},
            # Rect sum > 100 (<= 100 allowed, > 100 forbidden)
            {"name": "r", "x_pct": 50.0, "y_pct": 0.0, "w_pct": 50.1, "h_pct": 20.0},
            {"name": "r", "x_pct": 0.0, "y_pct": 80.0, "w_pct": 100.0, "h_pct": 20.1},
            # Mixing margin and rect fields
            {
                "name": "mix",
                "top_pct": 10.0,
                "bottom_pct": 10.0,
                "left_pct": 10.0,
                "right_pct": 10.0,
                "x_pct": 0.0,
            },
            {
                "name": "mix_null",
                "top_pct": 10.0,
                "bottom_pct": 10.0,
                "left_pct": 10.0,
                "right_pct": 10.0,
                "x_pct": None,
            },
            # Missing required fields of chosen variant
            {"name": "incomplete_margin", "top_pct": 10.0, "bottom_pct": 10.0, "left_pct": 5.0},
            {"name": "incomplete_rect", "x_pct": 0.0, "y_pct": 0.0, "w_pct": 50.0},
            {"name": "empty"},
        ],
    )
    def test_invalid_safe_zones_rejected(self, bad_safe_zone: Dict[str, Any]) -> None:
        with pytest.raises(ValidationError):
            SafeZoneSpec.model_validate(bad_safe_zone)

    def test_rect_safe_zone_allows_exact_100_sum(self) -> None:
        sz = SafeZoneSpec(name="full_bottom", x_pct=20.0, y_pct=75.0, w_pct=80.0, h_pct=25.0)
        assert sz.kind == "rect"
        assert sz.model_dump() == {
            "name": "full_bottom",
            "x_pct": 20.0,
            "y_pct": 75.0,
            "w_pct": 80.0,
            "h_pct": 25.0,
        }


class TestFactSetVerdictAndContexts:
    def test_valid_factset(self) -> None:
        fs = FactSet.model_validate(_base_factset_dict())
        assert fs.domain is Domain.VIDEO
        assert fs.file_extension == ".mp4"
        assert fs.facts["audio.present"] is True
        assert fs.facts["subtitle.codec"] is None

        fs_no_ext = FactSet.model_validate({**_base_factset_dict(), "file_extension": ""})
        assert fs_no_ext.file_extension == ""

    @pytest.mark.parametrize(
        "bad_ext",
        [
            "/tmp/a.mp4",
            "C:\\videos\\a.mp4",
            "dir/file.mp4",
            ".MP4",
            ".Mp4",
            "mp4",
            "video.mp4",
            ".video.mp4",
            ".",
            "..",
            ". mp4",
        ],
    )
    def test_factset_rejects_invalid_or_leaky_file_extension(self, bad_ext: str) -> None:
        payload = _base_factset_dict()
        payload["file_extension"] = bad_ext
        with pytest.raises(ValidationError):
            FactSet.model_validate(payload)

    @pytest.mark.parametrize(
        "bad_fact_val",
        [
            {"nested": 1},
            ["h264", "aac"],
            ("25", "1"),
            {1, 2},
        ],
    )
    def test_factset_rejects_nested_containers_in_facts(self, bad_fact_val: Any) -> None:
        payload = _base_factset_dict()
        payload["facts"] = {"video.streams": bad_fact_val}
        with pytest.raises(ValidationError):
            FactSet.model_validate(payload)

    def test_factset_rejects_negative_file_size_and_extra_fields(self) -> None:
        with pytest.raises(ValidationError):
            FactSet.model_validate({**_base_factset_dict(), "file_size_bytes": -1})
        with pytest.raises(ValidationError):
            FactSet.model_validate({**_base_factset_dict(), "filename": "secret.mp4"})

    def test_verdict_deduplicates_and_sorts_flags_deterministically(self) -> None:
        verdict = Verdict.model_validate(
            {
                "verdict": "REVIEW",
                "flags": [
                    "SPEC_HASH_UNVERIFIED",
                    "PROFILE_STALE",
                    "ORDER_DIMENSIONS_UNPARSEABLE",
                    "PROFILE_STALE",
                    "PROFILE_EXPIRED",
                    "SPEC_HASH_UNVERIFIED",
                ],
                "profile_id": "xr.es.tvc_hd",
                "profile_sha256": VALID_SHA256_UPPER,
                "checks": [
                    {
                        "rule_id": "video.resolution",
                        "status": "PASS",
                        "strength": "required",
                        "source": "spec",
                        "measured": "1920x1080",
                        "required": "1920x1080",
                        "message": "Resolution matches specification.",
                    }
                ],
            }
        )
        assert verdict.flags == [
            Flag.ORDER_DIMENSIONS_UNPARSEABLE,
            Flag.PROFILE_EXPIRED,
            Flag.PROFILE_STALE,
            Flag.SPEC_HASH_UNVERIFIED,
        ]
        assert verdict.profile_sha256 == VALID_SHA256

    def test_verdict_nullable_profile_fields_and_invalid_sha(self) -> None:
        no_profile = Verdict(
            verdict=VerdictStatus.NO_PROFILE,
            flags=[],
            profile_id=None,
            profile_sha256=None,
            checks=[],
        )
        assert no_profile.profile_id is None
        assert no_profile.profile_sha256 is None

        with pytest.raises(ValidationError):
            Verdict(
                verdict=VerdictStatus.PASS,
                flags=[],
                profile_id="xr.es.tvc_hd",
                profile_sha256="not-a-valid-sha256",
                checks=[],
            )

    def test_order_context_and_runtime_spec_context_validation(self) -> None:
        oc_default = OrderContext()
        assert oc_default.values == {}
        assert oc_default.dimensions_unparseable is False

        oc = OrderContext.model_validate(
            {
                "values": {
                    "video.duration_s": 15.0,
                    "video.resolution": "1080x1920",
                    "audio.required": True,
                    "video.gop": 50,
                },
                "dimensions_unparseable": True,
            }
        )
        assert oc.values["audio.required"] is True
        assert oc.values["video.gop"] == 50
        assert oc.dimensions_unparseable is True

        with pytest.raises(ValidationError):
            OrderContext.model_validate({"values": {"nested": [1, 2]}})
        with pytest.raises(ValidationError):
            OrderContext.model_validate({"values": {"null_val": None}})
        with pytest.raises(ValidationError):
            OrderContext.model_validate({"extra_key": 1})

        rsc_default = RuntimeSpecContext()
        assert rsc_default.observed_url is None
        assert rsc_default.observed_file_hashes == {}

        rsc = RuntimeSpecContext.model_validate(
            {
                "observed_url": "https://example.com/spec",
                "observed_file_hashes": {"spec.pdf": VALID_SHA256_UPPER},
            }
        )
        assert rsc.observed_file_hashes["spec.pdf"] == VALID_SHA256

        with pytest.raises(ValidationError):
            RuntimeSpecContext.model_validate(
                {"observed_file_hashes": {"/tmp/spec.pdf": VALID_SHA256}}
            )
        with pytest.raises(ValidationError):
            RuntimeSpecContext.model_validate({"extra_key": "nope"})


class TestStrictJsonInfNanForbidden:
    @pytest.mark.parametrize("non_finite", [float("nan"), float("inf"), float("-inf")])
    def test_nan_and_infinity_rejected_across_models(self, non_finite: float) -> None:
        with pytest.raises(ValidationError):
            RuleSpec(min=non_finite)
        with pytest.raises(ValidationError):
            RuleSpec(equals=non_finite)
        with pytest.raises(ValidationError):
            RuleSpec(equals=1, measurement_margin=non_finite)
        with pytest.raises(ValidationError):
            SafeZoneSpec(
                name="m",
                top_pct=non_finite,
                bottom_pct=10.0,
                left_pct=5.0,
                right_pct=5.0,
            )
        with pytest.raises(ValidationError):
            FactSet.model_validate(
                {**_base_factset_dict(), "facts": {"audio.loudness": non_finite}}
            )
        with pytest.raises(ValidationError):
            FactSet.model_validate(
                {**_base_factset_dict(), "raw_probe": {"bad": [non_finite]}}
            )
        with pytest.raises(ValidationError):
            CheckResult(
                rule_id="audio.loudness",
                status=CheckStatus.FAIL,
                strength=RuleStrength.REQUIRED,
                source=CheckSource.SPEC,
                measured=non_finite,
                required=-23.0,
                message="Out of range.",
            )
        with pytest.raises(ValidationError):
            OrderContext(values={"video.duration_s": non_finite})
