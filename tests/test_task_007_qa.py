"""QA edge-case tests for TASK-007 (presenter, package exports, pyproject)."""

from __future__ import annotations

import ast
import json
import socket
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest
import yaml

import engine
from engine import presenter
from engine.presenter import present_profile, present_verdict
from engine.schema import (
    CheckResult,
    CheckSource,
    CheckStatus,
    Flag,
    Profile,
    RuleStrength,
    Verdict,
    VerdictStatus,
)
from engine.verdict import BLOCKING_FLAGS

ROOT = Path(__file__).resolve().parent.parent
PROFILES_DIR = ROOT / "profiles" / "video"
SHA = "a" * 64


@pytest.fixture(autouse=True)
def _block_network(monkeypatch):
    def _deny(*args, **kwargs):
        raise AssertionError("network access attempted")

    monkeypatch.setattr(socket, "socket", _deny)
    monkeypatch.setattr(socket, "create_connection", _deny)
    monkeypatch.setattr(socket, "getaddrinfo", _deny)


def _load(name: str) -> Profile:
    data = yaml.safe_load((PROFILES_DIR / name).read_text(encoding="utf-8"))
    return Profile.model_validate(data)


def _profile_dict(rules: Dict[str, Any], variants: Optional[List[Any]] = None) -> Dict[str, Any]:
    return {
        "profile_id": "qa.test.profile",
        "domain": "video",
        "version": "1",
        "description": "QA profile",
        "source": {"url": None, "files": []},
        "review": {"reviewed_by": "qa", "reviewed_on": "2026-01-01", "valid_months": 6},
        "rules": rules,
        "variants": variants or [],
        "safe_zones": [],
    }


def _check(
    rule_id: str = "video.codec",
    status: CheckStatus = CheckStatus.PASS,
    source: CheckSource = CheckSource.SPEC,
    measured: Any = "h264",
    required: Any = "h264",
    message: str = "m",
) -> CheckResult:
    return CheckResult(
        rule_id=rule_id,
        status=status,
        strength=RuleStrength.REQUIRED,
        source=source,
        measured=measured,
        required=required,
        message=message,
    )


def _verdict(
    status: VerdictStatus = VerdictStatus.PASS,
    checks: Optional[List[CheckResult]] = None,
    flags: Optional[List[Flag]] = None,
    profile_id: Optional[str] = "qa.test.profile",
) -> Verdict:
    return Verdict(
        verdict=status,
        flags=flags or [],
        profile_id=profile_id,
        profile_sha256=SHA,
        checks=checks or [],
    )


def _has_polish_text(text: str) -> bool:
    return bool(text.strip())


# --- Mapping completeness -------------------------------------------------


@pytest.mark.parametrize("status", list(VerdictStatus))
def test_every_verdict_status_has_polish_label_and_summary(status):
    report = present_verdict(_verdict(status))
    assert report.verdict == status
    assert _has_polish_text(report.status_label)
    assert report.status_label != status.value
    assert _has_polish_text(report.summary)


def test_verdict_status_labels_are_unique_and_complete():
    assert set(presenter.VERDICT_STATUS_LABELS) == set(VerdictStatus)
    labels = list(presenter.VERDICT_STATUS_LABELS.values())
    assert len(set(labels)) == len(labels)


@pytest.mark.parametrize("flag", list(Flag))
def test_every_flag_blocking_matches_blocking_flags(flag):
    report = present_verdict(_verdict(VerdictStatus.REVIEW, flags=[flag]))
    assert len(report.flags) == 1
    item = report.flags[0]
    assert item.code == flag
    assert item.blocking == (flag in BLOCKING_FLAGS)
    assert item.label.strip() and item.description.strip()
    assert item.label != flag.value


def test_flags_sorted_and_deduplicated_in_report():
    v = _verdict(
        VerdictStatus.REVIEW,
        flags=[Flag.SPEC_HASH_UNVERIFIED, Flag.PROFILE_STALE, Flag.PROFILE_STALE],
    )
    report = present_verdict(v)
    codes = [f.code.value for f in report.flags]
    assert codes == sorted(set(codes))
    assert len(codes) == 2


_BUCKET = {
    CheckStatus.FAIL: "failed_items",
    CheckStatus.REVIEW: "review_items",
    CheckStatus.PASS: "passed_items",
    CheckStatus.INFO: "info_items",
    CheckStatus.NOT_SPECIFIED: "info_items",
}


@pytest.mark.parametrize("status", list(CheckStatus))
def test_every_check_status_lands_in_exactly_one_correct_list(status):
    report = present_verdict(_verdict(checks=[_check(status=status)]))
    buckets = ["failed_items", "review_items", "passed_items", "info_items"]
    for name in buckets:
        expected = 1 if name == _BUCKET[status] else 0
        assert len(getattr(report, name)) == expected, name
    item = getattr(report, _BUCKET[status])[0]
    assert item.status == status
    assert item.status_label != status.value
    assert item.description.strip()


def test_check_status_labels_complete():
    assert set(presenter.CHECK_STATUS_LABELS) == set(CheckStatus)


@pytest.mark.parametrize("source", list(CheckSource))
@pytest.mark.parametrize("status", list(CheckStatus))
def test_every_source_status_combination_renders(source, status):
    report = present_verdict(_verdict(checks=[_check(status=status, source=source)]))
    item = getattr(report, _BUCKET[status])[0]
    assert item.source == source
    assert item.source_label.strip() and item.source_label != source.value
    assert item.description.strip()


def test_check_source_labels_complete_and_distinct():
    assert set(presenter.CHECK_SOURCE_LABELS) == set(CheckSource)
    labels = list(presenter.CHECK_SOURCE_LABELS.values())
    assert len(set(labels)) == 3


def test_checks_sorted_by_rule_id_within_groups():
    checks = [
        _check("video.fps", CheckStatus.FAIL),
        _check("audio.codec", CheckStatus.FAIL),
        _check("video.codec", CheckStatus.FAIL),
    ]
    report = present_verdict(_verdict(VerdictStatus.FAIL, checks=checks))
    ids = [i.rule_id for i in report.failed_items]
    assert ids == sorted(ids)


# --- Rule labels ----------------------------------------------------------


def test_all_rules_from_shipped_profiles_have_known_labels():
    rule_ids = set()
    for path in PROFILES_DIR.glob("*.yaml"):
        profile = _load(path.name)
        rule_ids.update(profile.rules)
        for variant in profile.variants:
            rule_ids.update(variant.rules)
    assert rule_ids
    missing = sorted(r for r in rule_ids if r not in presenter.KNOWN_RULE_LABELS)
    assert missing == []


def test_ticket_listed_rules_have_labels():
    required = [
        "container.format", "video.codec", "video.profile", "video.pix_fmt",
        "video.width", "video.height", "video.resolution", "video.aspect_ratio",
        "video.fps", "video.duration_s", "video.bitrate_kbps", "video.field_order",
        "video.color_space", "video.color_primaries", "video.color_transfer",
        "audio.present", "audio.codec", "audio.sample_rate_hz", "audio.channels",
        "audio.bitrate_kbps", "audio.loudness.integrated", "audio.loudness.lra",
        "audio.true_peak_db",
    ]
    for rule_id in required:
        label = presenter.KNOWN_RULE_LABELS[rule_id]
        report = present_verdict(_verdict(checks=[_check(rule_id)]))
        assert report.passed_items[0].label == label
        assert label != rule_id


@pytest.mark.parametrize(
    "rule_id",
    ["custom.thing", "video.exotic_param", "x", "html5.some-thing", "Weird.Rule_1"],
)
def test_unknown_rule_id_has_safe_nonempty_fallback(rule_id):
    report = present_verdict(_verdict(checks=[_check(rule_id)]))
    label = report.passed_items[0].label
    assert label.strip()
    assert "/" not in label.replace(" / ", "")


@pytest.mark.parametrize(
    "rule_id",
    ["video.secret.mp4", "../etc/passwd", "/Users/bob/clip.mov", "a b\\c", "C:/x/y.mp4"],
)
def test_suspicious_rule_id_label_does_not_leak(rule_id):
    report = present_verdict(_verdict(checks=[_check(rule_id)]))
    label = report.passed_items[0].label
    assert label == "Parametr niestandardowy"
    assert "passwd" not in label and "bob" not in label


# --- present_profile ------------------------------------------------------


def test_present_profile_shipped_profiles():
    social = _load("social_9x16_1080p.yaml")
    broadcast = _load("broadcast_16x9_1080p25.yaml")
    o1, o2 = present_profile(social), present_profile(broadcast)
    assert o1.profile_id == "social.vertical.1080p"
    assert o2.profile_id == "broadcast.hd.1080p25"
    assert o1.requires_order_duration is True
    assert o2.requires_order_duration is True
    assert [z.name for z in o1.safe_zones] == ["title_safe", "cta_overlay"]
    assert [z.name for z in o2.safe_zones] == ["action_safe", "title_safe"]
    assert o1.safe_zones[1].kind == "rect"
    assert o1.safe_zones[0].top_pct == 14.0


def test_requires_order_duration_from_base_rules_only():
    p = Profile.model_validate(_profile_dict({"video.duration_s": {"from_order": True}}))
    assert present_profile(p).requires_order_duration is True


def test_requires_order_duration_from_variant_only():
    p = Profile.model_validate(
        _profile_dict(
            {"video.codec": {"equals": "h264"}},
            [{"when": {"video.fps": "25/1"}, "rules": {"video.duration_s": {"from_order": True}}}],
        )
    )
    assert present_profile(p).requires_order_duration is True


def test_requires_order_duration_false_without_from_order():
    p = Profile.model_validate(
        _profile_dict(
            {"video.duration_s": {"min": 1}, "video.codec": {"equals": "h264"}},
            [{"when": {"video.fps": "25/1"}, "rules": {"video.duration_s": {"max": 10}}}],
        )
    )
    assert present_profile(p).requires_order_duration is False


def test_present_profile_does_not_mutate_and_copies_zones():
    profile = _load("social_9x16_1080p.yaml")
    before = profile.model_dump(mode="json")
    option = present_profile(profile)
    assert profile.model_dump(mode="json") == before
    option.safe_zones[0].name = "changed"
    assert profile.safe_zones[0].name == "title_safe"


# --- Input validation / robustness ---------------------------------------


@pytest.mark.parametrize("bad", [None, {}, "x", 1, object()])
def test_present_profile_rejects_wrong_types(bad):
    with pytest.raises(TypeError):
        present_profile(bad)  # type: ignore[arg-type]


@pytest.mark.parametrize("bad", [None, {}, "x", 1, object()])
def test_present_verdict_rejects_wrong_verdict_type(bad):
    with pytest.raises(TypeError):
        present_verdict(bad)  # type: ignore[arg-type]


@pytest.mark.parametrize("bad", [{}, "x", 1, object()])
def test_present_verdict_rejects_wrong_profile_type(bad):
    with pytest.raises(TypeError):
        present_verdict(_verdict(), bad)  # type: ignore[arg-type]


def test_profile_id_mismatch_raises_value_error_without_leak():
    profile = _load("social_9x16_1080p.yaml")
    with pytest.raises(ValueError) as exc:
        present_verdict(_verdict(profile_id="other.profile"), profile)
    assert "other.profile" not in str(exc.value)
    assert profile.profile_id not in str(exc.value)


def test_none_verdict_profile_id_with_profile_is_allowed():
    profile = _load("social_9x16_1080p.yaml")
    report = present_verdict(_verdict(VerdictStatus.NO_PROFILE, profile_id=None), profile)
    assert report.profile_description == profile.description
    assert report.profile_id is None


def test_profile_none_yields_no_description_and_no_zones():
    report = present_verdict(_verdict())
    assert report.profile_description is None
    assert report.safe_zones == []


def test_matching_profile_populates_description_and_zones():
    profile = _load("broadcast_16x9_1080p25.yaml")
    v = _verdict(profile_id=profile.profile_id)
    report = present_verdict(v, profile)
    assert report.profile_description == profile.description
    assert [z.name for z in report.safe_zones] == ["action_safe", "title_safe"]
    assert report.safe_zones[0] is not profile.safe_zones[0]


def test_present_verdict_does_not_mutate_verdict():
    nested = {"min": 1, "max": [1, 2]}
    v = _verdict(
        VerdictStatus.FAIL,
        checks=[_check("video.fps", CheckStatus.FAIL, measured=nested, required=[1, 2])],
        flags=[Flag.PROFILE_STALE, Flag.PROFILE_EXPIRED],
    )
    before = v.model_dump(mode="json")
    report = present_verdict(v)
    report.failed_items[0].measured["min"] = 999
    assert v.model_dump(mode="json") == before
    assert nested == {"min": 1, "max": [1, 2]}


def test_report_is_deterministic():
    checks = [_check("b.x", CheckStatus.INFO), _check("a.x", CheckStatus.NOT_SPECIFIED)]
    v = _verdict(checks=checks, flags=[Flag.SPEC_HASH_UNVERIFIED, Flag.PROFILE_STALE])
    first = present_verdict(v).model_dump(mode="json")
    assert present_verdict(v).model_dump(mode="json") == first


def test_report_json_strict_serialization():
    profile = _load("social_9x16_1080p.yaml")
    checks = [
        _check("audio.loudness.integrated", CheckStatus.REVIEW, CheckSource.MEASUREMENT_MARGIN,
               measured=-15.2, required={"target": -14.0, "tol": 1.0}),
        _check("video.fps", CheckStatus.FAIL, measured=None, required=["25/1", "30/1"]),
        _check("video.duration_s", CheckStatus.INFO, CheckSource.ORDER, measured=1.5, required=None),
    ]
    v = _verdict(VerdictStatus.FAIL, checks=checks, flags=list(Flag), profile_id=profile.profile_id)
    report = present_verdict(v, profile)
    dumped = json.dumps(report.model_dump(mode="json"), allow_nan=False)
    assert json.loads(dumped)["verdict"] == "FAIL"
    json.dumps(present_profile(profile).model_dump(mode="json"), allow_nan=False)


def test_rationals_in_fps_are_not_treated_as_paths():
    c = _check("video.fps", measured="30000/1001", required=["25/1", "30000/1001"])
    item = present_verdict(_verdict(checks=[c])).passed_items[0]
    assert "30000/1001" in item.description
    assert "[wartość ukryta]" not in item.description


# --- Privacy / isolation --------------------------------------------------


@pytest.mark.parametrize(
    "leak",
    ["/Users/bob/secret/clip.mp4", "C:\\Users\\bob\\clip.mp4", "file:///tmp/x", "../../etc/passwd", "~/clip.mov"],
)
def test_paths_in_measured_and_required_are_redacted_in_descriptions(leak):
    c = _check("video.codec", CheckStatus.FAIL, measured=leak, required=[leak, "h264"])
    report = present_verdict(_verdict(VerdictStatus.FAIL, checks=[c]))
    desc = report.failed_items[0].description
    assert "bob" not in desc and "passwd" not in desc and "/tmp" not in desc
    assert "[wartość ukryta]" in desc


def test_check_message_with_path_never_reaches_report():
    c = _check(message="failed on /Users/bob/secret/clip.mp4", status=CheckStatus.FAIL)
    dumped = json.dumps(present_verdict(_verdict(VerdictStatus.FAIL, checks=[c])).model_dump(mode="json"))
    assert "bob" not in dumped and "clip.mp4" not in dumped


def test_rule_id_passthrough_but_label_and_description_are_safe():
    # rule_id is a profile-controlled identity key and is echoed as-is (same as in Verdict);
    # human-facing label/description must never expose it.
    c = _check(rule_id="/Users/bob/clip.mp4", status=CheckStatus.FAIL)
    item = present_verdict(_verdict(VerdictStatus.FAIL, checks=[c])).failed_items[0]
    assert item.rule_id == c.rule_id
    assert "bob" not in item.label and "bob" not in item.description


def test_presenter_source_has_no_domains_import_io_or_network():
    src = (ROOT / "engine" / "presenter.py").read_text(encoding="utf-8")
    tree = ast.parse(src, feature_version=(3, 9))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0
            imported.add((node.module or "").split(".")[0])
            assert not (node.module or "").startswith("domains")
    assert imported <= {"__future__", "copy", "math", "re", "typing", "pydantic", "engine"}
    forbidden_calls = {"open", "print", "eval", "exec", "__import__", "input"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            assert node.func.id not in forbidden_calls
        if isinstance(node, ast.Attribute):
            assert node.attr not in {"read_text", "write_text", "read_bytes", "write_bytes"}


def test_presenter_has_future_annotations():
    tree = ast.parse((ROOT / "engine" / "presenter.py").read_text(encoding="utf-8"))
    assert any(
        isinstance(n, ast.ImportFrom) and n.module == "__future__"
        and any(a.name == "annotations" for a in n.names)
        for n in tree.body
    )


def test_python39_syntax_compat_for_task_files():
    for rel in ("engine/presenter.py", "engine/__init__.py"):
        ast.parse((ROOT / rel).read_text(encoding="utf-8"), feature_version=(3, 9))


def test_presenter_models_are_closed_contract_models():
    for model in (
        presenter.ProfileOption,
        presenter.HumanFlagItem,
        presenter.HumanCheckItem,
        presenter.HumanVerdictReport,
    ):
        assert model.model_config.get("extra") == "forbid"
        assert model.model_config.get("allow_inf_nan") is False


def test_human_check_item_rejects_nan():
    with pytest.raises(ValueError):
        presenter.HumanCheckItem(
            rule_id="a.b", label="l", status=CheckStatus.PASS, status_label="s",
            strength=RuleStrength.REQUIRED, source=CheckSource.SPEC, source_label="s",
            measured=float("nan"), required=None, description="d",
        )


def test_engine_exports_presenter_api():
    names = [
        "HumanCheckItem", "HumanFlagItem", "HumanVerdictReport",
        "ProfileOption", "present_profile", "present_verdict",
    ]
    for name in names:
        assert name in engine.__all__
        assert getattr(engine, name) is getattr(presenter, name)
    assert len(engine.__all__) == len(set(engine.__all__))
    for name in engine.__all__:
        assert hasattr(engine, name)


# --- pyproject / distribution --------------------------------------------


def test_pyproject_valid_per_setuptools():
    from setuptools.config.pyprojecttoml import read_configuration

    cfg = read_configuration(str(ROOT / "pyproject.toml"))
    project = cfg["project"]
    assert project["name"] == "spec-qa-engine"
    assert project["version"] == "0.1.0"
    assert project["requires-python"] == ">=3.9"
    assert project["description"].strip()
    assert sorted(project["dependencies"]) == ["PyYAML>=6.0", "pydantic>=2.0"]
    assert sorted(project["optional-dependencies"]["dev"]) == ["pyflakes", "pytest"]
    packages = cfg["tool"]["setuptools"]["packages"]
    if isinstance(packages, dict):
        assert packages["find"]["include"] == ["engine*", "domains*"]
    else:
        assert "engine" in packages
    assert cfg["tool"]["pytest"]["ini_options"]["testpaths"] == ["tests"]


def test_distribution_installed_in_venv():
    from importlib import metadata

    dist = metadata.distribution("spec-qa-engine")
    assert dist.metadata["Name"] == "spec-qa-engine"
