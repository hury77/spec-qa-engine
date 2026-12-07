"""Independent adversarial QA tests for TASK-001 (engine.schema / engine.registry)."""

import ast
import copy
import hashlib
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from engine.registry import (
    DuplicateProfileError,
    ProfileLoadError,
    ProfileNotFoundError,
    ProfileRegistry,
    ProfileValidationError,
    load_profile_from_bytes,
    load_profile_from_file,
)
from engine.schema import (
    CheckResult,
    FactSet,
    OrderContext,
    Profile,
    ReviewSpec,
    RuleSpec,
    RuntimeSpecContext,
    SafeZoneSpec,
    SourceFileSpec,
    VariantSpec,
    Verdict,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
NAN = float("nan")
INF = float("inf")
SHA = "a" * 64


def _profile_dict(pid="qa.sample"):
    return {
        "profile_id": pid,
        "domain": "video",
        "version": "1.0.0",
        "description": "qa",
        "source": {"url": None, "files": []},
        "review": {"reviewed_by": "qa", "reviewed_on": "2026-01-01", "valid_months": 6},
        "rules": {"video.fps": {"equals": 25}},
    }


def _profile_yaml(pid="qa.sample", extra=""):
    return (
        "profile_id: %s\ndomain: video\nversion: '1'\ndescription: d\n"
        "source: {url: null, files: []}\n"
        "review: {reviewed_by: qa, reviewed_on: '2026-01-01', valid_months: 6}\n"
        "rules:\n  video.fps: {equals: 25}\n%s" % (pid, extra)
    )


def _factset(**over):
    base = {
        "schema_version": "1.0",
        "domain": "video",
        "file_extension": ".mp4",
        "file_size_bytes": 1,
        "facts": {"a": 1},
        "raw_probe": {},
        "extraction_errors": [],
    }
    base.update(over)
    return base


def _check(**over):
    base = {
        "rule_id": "r",
        "status": "PASS",
        "strength": "required",
        "source": "spec",
        "measured": 1,
        "required": 1,
        "message": "ok",
    }
    base.update(over)
    return base


# ---------------------------------------------------------------- bool-as-int


@pytest.mark.parametrize("bad", [True, False])
def test_bool_rejected_as_valid_months(bad):
    with pytest.raises(ValidationError):
        ReviewSpec(reviewed_by="a", reviewed_on="2026-01-01", valid_months=bad)


@pytest.mark.parametrize("bad", [True, False])
def test_bool_rejected_as_file_size(bad):
    with pytest.raises(ValidationError):
        FactSet(**_factset(file_size_bytes=bad))


@pytest.mark.parametrize("field", ["tol", "min", "max", "target", "tol_frames", "measurement_margin"])
@pytest.mark.parametrize("bad", [True, False])
def test_bool_rejected_in_numeric_rule_fields(field, bad):
    kwargs = {"equals": 1, field: bad}
    if field == "target":
        kwargs = {"target": bad, "tol": 1}
    with pytest.raises(ValidationError):
        RuleSpec(**kwargs)


@pytest.mark.parametrize("field", ["top_pct", "bottom_pct", "left_pct", "right_pct"])
@pytest.mark.parametrize("bad", [True, False])
def test_bool_rejected_in_margin_safe_zone(field, bad):
    kw = dict(name="z", top_pct=1.0, bottom_pct=1.0, left_pct=1.0, right_pct=1.0)
    kw[field] = bad
    with pytest.raises(ValidationError):
        SafeZoneSpec(**kw)


@pytest.mark.parametrize("field", ["x_pct", "y_pct", "w_pct", "h_pct"])
@pytest.mark.parametrize("bad", [True, False])
def test_bool_rejected_in_rect_safe_zone(field, bad):
    kw = dict(name="z", x_pct=0.0, y_pct=0.0, w_pct=1.0, h_pct=1.0)
    kw[field] = bad
    with pytest.raises(ValidationError):
        SafeZoneSpec(**kw)


def test_int_percentages_in_safe_zone_do_not_crash():
    # YAML authors write `10` rather than `10.0`; must either be accepted or rejected
    # cleanly via ValidationError (never another exception type).
    try:
        SafeZoneSpec(name="z", top_pct=10, bottom_pct=10, left_pct=5, right_pct=5)
    except ValidationError:
        pass


def test_bool_rejected_in_variant_when_is_scalar_by_contract():
    # `when` values are ScalarValue (bool is legit scalar); must stay bool, not coerced to int.
    v = VariantSpec(when={"k": True}, rules={"r": {"equals": 1}})
    assert v.when["k"] is True


def test_equals_true_not_coerced_to_int():
    assert RuleSpec(equals=True).equals is True
    assert RuleSpec(equals=1).equals == 1 and RuleSpec(equals=1).equals is not True


def test_order_context_bool_flag_strict():
    for bad in (0, 1, "true", None):
        with pytest.raises(ValidationError):
            OrderContext(dimensions_unparseable=bad)


def test_from_order_strict_bool():
    for bad in (0, 1, "true", "yes"):
        with pytest.raises(ValidationError):
            RuleSpec(equals=1, from_order=bad)


def test_yaml_boolean_valid_months_rejected_end_to_end():
    raw = _profile_yaml().replace("valid_months: 6", "valid_months: true").encode()
    with pytest.raises(ProfileValidationError):
        load_profile_from_bytes(raw)


# ------------------------------------------------------------- NaN / Infinity


@pytest.mark.parametrize("bad", [NAN, INF, -INF])
def test_non_finite_in_rule_numbers(bad):
    for field in ("min", "max", "tol", "equals", "measurement_margin"):
        kw = {"equals": 1}
        kw[field] = bad
        with pytest.raises(ValidationError):
            RuleSpec(**kw)
    with pytest.raises(ValidationError):
        RuleSpec(target=bad, tol=1)
    with pytest.raises(ValidationError):
        RuleSpec(allowed=[1, bad])


@pytest.mark.parametrize("bad", [NAN, INF, -INF])
def test_non_finite_in_variant_when(bad):
    for cond in (bad, [1, bad]):
        with pytest.raises(ValidationError):
            VariantSpec(when={"k": cond}, rules={"r": {"equals": 1}})


@pytest.mark.parametrize("bad", [NAN, INF, -INF])
def test_non_finite_in_facts(bad):
    with pytest.raises(ValidationError):
        FactSet(**_factset(facts={"a": bad}))


@pytest.mark.parametrize("bad", [NAN, INF, -INF])
@pytest.mark.parametrize(
    "probe",
    [
        lambda b: {"x": b},
        lambda b: {"x": [b]},
        lambda b: {"x": {"y": [{"z": b}]}},
        lambda b: {"x": ({"y": b},)},
        lambda b: {"streams": [{"a": [[[b]]]}]},
    ],
)
def test_non_finite_hidden_in_raw_probe(bad, probe):
    with pytest.raises(ValidationError):
        FactSet(**_factset(raw_probe=probe(bad)))


def test_finite_raw_probe_accepted_and_nested_preserved():
    probe = {"format": {"duration": "15.0"}, "streams": [{"w": 1, "x": 1.5}]}
    fs = FactSet(**_factset(raw_probe=copy.deepcopy(probe)))
    assert fs.raw_probe == probe


@pytest.mark.parametrize("bad", [NAN, INF, -INF])
@pytest.mark.parametrize("field", ["measured", "required"])
@pytest.mark.parametrize(
    "wrap",
    [lambda b: b, lambda b: [b], lambda b: {"min": b}, lambda b: {"a": [{"b": (b,)}]}],
)
def test_non_finite_in_check_result(bad, field, wrap):
    with pytest.raises(ValidationError):
        CheckResult(**_check(**{field: wrap(bad)}))


def test_check_result_none_measured_ok():
    assert CheckResult(**_check(measured=None, required={"min": -24.0, "max": -22.0})).measured is None


@pytest.mark.parametrize("bad", [NAN, INF, -INF])
def test_non_finite_in_safe_zone(bad):
    with pytest.raises(ValidationError):
        SafeZoneSpec(name="z", x_pct=bad, y_pct=0.0, w_pct=1.0, h_pct=1.0)
    with pytest.raises(ValidationError):
        SafeZoneSpec(name="z", top_pct=bad, bottom_pct=0.0, left_pct=0.0, right_pct=0.0)


def test_yaml_nan_inf_rejected_end_to_end():
    for token in (".nan", ".inf", "-.inf"):
        raw = _profile_yaml().replace("equals: 25", "min: %s" % token).encode()
        with pytest.raises(ProfileValidationError):
            load_profile_from_bytes(raw)


def test_order_context_non_finite_rejected():
    for bad in (NAN, INF):
        with pytest.raises(ValidationError):
            OrderContext(values={"video.duration_s": bad})


# ------------------------------------------------------- contract rule matrix


def test_rule_requires_condition_and_exclusivity():
    for kw in (
        {},
        {"tol": 1},
        {"tol_frames": 1},
        {"measure": "ebu_r128"},
        {"strength": "info"},
        {"equals": 1, "allowed": [1]},
        {"equals": 1, "target": 1, "tol": 1},
        {"allowed": [1], "target": 1, "tol": 1},
        {"target": 1},
        {"equals": 1, "tol": -0.0001},
        {"equals": 1, "tol_frames": -1},
        {"equals": 1, "measurement_margin": -0.1},
        {"min": 2, "max": 1},
        {"allowed": []},
        {"equals": 1, "bogus": 1},
        {"equals": 1, "strength": "FAIL"},
        {"equals": 1, "on_missing": "ignore"},
        {"equals": 1, "measure": "   "},
        {"equals": [1]},
        {"equals": {"a": 1}},
        {"allowed": [[1]]},
        {"allowed": "abc"},
        {"min": "1"},
        {"tol_frames": 1.5, "equals": 1},
    ):
        with pytest.raises(ValidationError):
            RuleSpec(**kw)


def test_rule_accepts_valid_combinations():
    RuleSpec(min=1, max=1)
    RuleSpec(min=-1.5)
    RuleSpec(max=0)
    RuleSpec(from_order=True)
    RuleSpec(from_order=True, tol=0.1)
    RuleSpec(from_order=True, equals=1, tol_frames=2)
    RuleSpec(target=0, tol=0)
    RuleSpec(equals="x", strength="review", on_missing="fail")
    r = RuleSpec(equals=1)
    assert r.measurement_margin == 0.0 and r.strength.value == "required" and r.on_missing.value == "review"


def test_equals_zero_and_empty_string_count_as_conditions():
    RuleSpec(equals=0)
    RuleSpec(equals="")
    RuleSpec(equals=False)
    RuleSpec(allowed=[0])


def test_extra_forbidden_everywhere():
    base = _profile_dict()
    Profile.model_validate(base)
    mutations = [
        lambda d: d.update(extra=1),
        lambda d: d["source"].update(extra=1),
        lambda d: d["review"].update(extra=1),
        lambda d: d["rules"]["video.fps"].update(extra=1),
        lambda d: d.update(source={"url": None, "files": [{"name": "a", "sha256": SHA, "x": 1}]}),
        lambda d: d.update(variants=[{"when": {"a": 1}, "rules": {"r": {"equals": 1}}, "x": 1}]),
        lambda d: d.update(safe_zones=[{"name": "z", "x_pct": 0, "y_pct": 0, "w_pct": 1, "h_pct": 1, "x": 1}]),
    ]
    for m in mutations:
        d = copy.deepcopy(base)
        m(d)
        with pytest.raises(ValidationError):
            Profile.model_validate(d)


def test_profile_required_fields_and_source_url_key_explicit():
    for key in ("profile_id", "domain", "version", "description", "source", "review", "rules"):
        d = _profile_dict()
        del d[key]
        with pytest.raises(ValidationError):
            Profile.model_validate(d)
    d = _profile_dict()
    d["source"] = {"files": []}
    with pytest.raises(ValidationError):
        Profile.model_validate(d)
    d["source"] = {"url": ""}
    assert Profile.model_validate(d).source.url == ""
    assert Profile.model_validate(_profile_dict()).variants == []
    assert Profile.model_validate(_profile_dict()).safe_zones == []


@pytest.mark.parametrize("pid", ["", " ", "nodots", ".a", "a.", "a..b", "a/b.c", "../x.y", "a b.c", "a.b\n", "ż.a", "a.b/c"])
def test_profile_id_must_be_dot_notation(pid):
    d = _profile_dict(pid)
    with pytest.raises(ValidationError):
        Profile.model_validate(d)


def test_profile_domain_and_empty_rules():
    d = _profile_dict()
    d["domain"] = "audio"
    with pytest.raises(ValidationError):
        Profile.model_validate(d)
    d = _profile_dict()
    d["rules"] = {"": {"equals": 1}}
    with pytest.raises(ValidationError):
        Profile.model_validate(d)


@pytest.mark.parametrize("sha", ["a" * 63, "a" * 65, "g" * 64, "", " " + "a" * 63, "a" * 64 + "\n", "a" * 32 + "é" * 32])
def test_source_sha256_strict(sha):
    with pytest.raises(ValidationError):
        SourceFileSpec(name="x", sha256=sha)


def test_source_sha256_uppercase_normalised_and_name_nonempty():
    assert SourceFileSpec(name="x", sha256="A" * 64).sha256 == "a" * 64
    for n in ("", "  "):
        with pytest.raises(ValidationError):
            SourceFileSpec(name=n, sha256=SHA)


@pytest.mark.parametrize("val", ["2026-13-01", "2026-02-30", "2026-1-1", "20260101", "2026-01-01T00:00:00", "", None, 20260101, "2026-01-01\n"])
def test_reviewed_on_strict(val):
    with pytest.raises(ValidationError):
        ReviewSpec(reviewed_by="a", reviewed_on=val, valid_months=1)


@pytest.mark.parametrize("vm", [0, -1, 1.0, "6", None])
def test_valid_months_strict(vm):
    with pytest.raises(ValidationError):
        ReviewSpec(reviewed_by="a", reviewed_on="2026-01-01", valid_months=vm)


def test_variant_when_rules_rejections():
    ok = {"r": {"equals": 1}}
    for when in ({}, {"": 1}, {"a": None}, {"a": []}, {"a": {}}, {"a": [None]}, {"a": [[1]]}, {"a": [{"x": 1}]}, {"a": (1, 2)}, {"a": {1}}, [("a", 1)], None):
        with pytest.raises(ValidationError):
            VariantSpec(when=when, rules=ok)
    for rules in ({}, {"": {"equals": 1}}, {"r": {}}, {"r": None}):
        with pytest.raises(ValidationError):
            VariantSpec(when={"a": 1}, rules=rules)
    VariantSpec(when={"a": ["x", 1, 1.5, True]}, rules=ok)


def test_safe_zone_matrix():
    bad = [
        dict(name="z"),
        dict(name="", top_pct=1.0, bottom_pct=1.0, left_pct=1.0, right_pct=1.0),
        dict(name="z", top_pct=1.0, bottom_pct=1.0, left_pct=1.0),
        dict(name="z", x_pct=0.0, y_pct=0.0, w_pct=1.0),
        dict(name="z", top_pct=1.0, bottom_pct=1.0, left_pct=1.0, right_pct=1.0, x_pct=0.0, y_pct=0.0, w_pct=1.0, h_pct=1.0),
        dict(name="z", top_pct=1.0, bottom_pct=1.0, left_pct=1.0, right_pct=1.0, x_pct=0.0),
        dict(name="z", top_pct=-0.1, bottom_pct=1.0, left_pct=1.0, right_pct=1.0),
        dict(name="z", top_pct=100.1, bottom_pct=0.0, left_pct=1.0, right_pct=1.0),
        dict(name="z", top_pct=50.0, bottom_pct=50.0, left_pct=1.0, right_pct=1.0),
        dict(name="z", top_pct=1.0, bottom_pct=1.0, left_pct=50.0, right_pct=50.0),
        dict(name="z", x_pct=60.0, y_pct=0.0, w_pct=40.1, h_pct=1.0),
        dict(name="z", x_pct=0.0, y_pct=60.0, w_pct=1.0, h_pct=40.1),
        dict(name="z", x_pct=-1.0, y_pct=0.0, w_pct=1.0, h_pct=1.0),
        dict(name="z", x_pct=0.0, y_pct=0.0, w_pct=100.1, h_pct=1.0),
    ]
    for kw in bad:
        with pytest.raises(ValidationError):
            SafeZoneSpec(**kw)
    SafeZoneSpec(name="z", x_pct=0.0, y_pct=80.0, w_pct=100.0, h_pct=20.0)
    SafeZoneSpec(name="z", top_pct=0.0, bottom_pct=0.0, left_pct=0.0, right_pct=0.0)
    SafeZoneSpec(name="z", top_pct=99.9, bottom_pct=0.0, left_pct=0.0, right_pct=99.9)


def test_safe_zone_margin_with_zero_top_pct_serialises_as_margin():
    z = SafeZoneSpec(name="z", top_pct=0.0, bottom_pct=1.0, left_pct=1.0, right_pct=1.0)
    assert z.kind == "margin"
    assert set(z.model_dump()) == {"name", "top_pct", "bottom_pct", "left_pct", "right_pct"}


def test_factset_rules():
    for ext in ("/tmp/a.mp4", ".MP4", "mp4", "a.mp4", "..mp4", ".", ".mp4/", "C:\\a.mp4", ".mp4\n", ". mp4", ".mp4 ", "\\.mp4", ".m/p4", "movie.mp4"):
        with pytest.raises(ValidationError):
            FactSet(**_factset(file_extension=ext))
    for ext in ("", ".mp4", ".mov", ".zip", ".7z"):
        FactSet(**_factset(file_extension=ext))
    for size in (-1, 1.5, "1", None):
        with pytest.raises(ValidationError):
            FactSet(**_factset(file_size_bytes=size))
    FactSet(**_factset(file_size_bytes=0))
    for facts in ({"a": {"b": 1}}, {"a": [1]}, {"a": (1,)}, {"a": {1}}, {"a": b"x"}, {"": 1}, [("a", 1)], None):
        with pytest.raises(ValidationError):
            FactSet(**_factset(facts=facts))
    FactSet(**_factset(facts={"a": None, "b": "x", "c": 1, "d": 1.5, "e": True}))
    with pytest.raises(ValidationError):
        FactSet(**_factset(domain="audio"))
    with pytest.raises(ValidationError):
        FactSet(**_factset(extra_field=1))
    for k in ("schema_version", "domain", "file_extension", "file_size_bytes", "facts", "raw_probe", "extraction_errors"):
        d = _factset()
        del d[k]
        with pytest.raises(ValidationError):
            FactSet(**d)
    with pytest.raises(ValidationError):
        FactSet(**_factset(extraction_errors=[1]))
    with pytest.raises(ValidationError):
        FactSet(**_factset(schema_version=""))


def test_facts_preserve_bool_vs_int_types():
    fs = FactSet(**_factset(facts={"t": True, "one": 1, "f": 1.0}))
    assert fs.facts["t"] is True
    assert type(fs.facts["one"]) is int
    assert type(fs.facts["f"]) is float


def test_verdict_flags_dedupe_sort_and_strictness():
    v = Verdict(
        verdict="REVIEW",
        flags=["SPEC_HASH_UNVERIFIED", "PROFILE_STALE", "PROFILE_STALE", "ORDER_DIMENSIONS_UNPARSEABLE", "PROFILE_CONFLICT", "PROFILE_EXPIRED"],
        profile_id=None,
        profile_sha256=None,
        checks=[],
    )
    assert [f.value for f in v.flags] == sorted(f.value for f in v.flags)
    assert len(v.flags) == 5
    for bad_flags in (["NOPE"], ["profile_stale"], [None], "PROFILE_STALE"):
        with pytest.raises(ValidationError):
            Verdict(verdict="PASS", flags=bad_flags, profile_id=None, profile_sha256=None, checks=[])


def test_verdict_other_validation():
    base = dict(verdict="PASS", flags=[], profile_id="a.b", profile_sha256=SHA, checks=[])
    Verdict(**base)
    for over in (
        {"verdict": "pass"},
        {"verdict": "MAYBE"},
        {"profile_id": "/etc/a.b"},
        {"profile_id": "a\\b"},
        {"profile_id": ""},
        {"profile_sha256": "xyz"},
        {"profile_sha256": "a" * 63},
        {"checks": [{"rule_id": ""}]},
        {"extra": 1},
    ):
        d = dict(base)
        d.update(over)
        with pytest.raises(ValidationError):
            Verdict(**d)
    assert Verdict(**dict(base, profile_sha256="A" * 64)).profile_sha256 == "a" * 64
    for k in ("verdict", "flags", "profile_id", "profile_sha256", "checks"):
        d = dict(base)
        del d[k]
        with pytest.raises(ValidationError):
            Verdict(**d)


def test_verdict_json_roundtrip_is_strict_json():
    import json

    v = Verdict(
        verdict="PASS",
        flags=["PROFILE_STALE"],
        profile_id="a.b",
        profile_sha256=SHA,
        checks=[CheckResult(**_check(required={"min": -24.0, "max": -22.0}))],
    )
    dumped = json.dumps(v.model_dump(mode="json"), allow_nan=False)
    assert Verdict.model_validate_json(dumped) == v


def test_check_result_enum_strictness():
    for over in ({"status": "OK"}, {"strength": "high"}, {"source": "user"}, {"rule_id": " "}, {"message": 1}, {"extra": 1}):
        with pytest.raises(ValidationError):
            CheckResult(**_check(**over))
    for k in ("rule_id", "status", "strength", "source", "measured", "required", "message"):
        d = _check()
        del d[k]
        with pytest.raises(ValidationError):
            CheckResult(**d)


def test_order_context_and_runtime_context():
    OrderContext(values={"a": 1, "b": "x", "c": 1.5, "d": False}, dimensions_unparseable=True)
    for bad in ({"a": None}, {"a": [1]}, {"a": {"b": 1}}, {"": 1}, [("a", 1)]):
        with pytest.raises(ValidationError):
            OrderContext(values=bad)
    with pytest.raises(ValidationError):
        OrderContext(unknown=1)
    ctx = RuntimeSpecContext(observed_url=None, observed_file_hashes={"a.pdf": "A" * 64})
    assert ctx.observed_file_hashes["a.pdf"] == "a" * 64
    for bad in ({"/x/a.pdf": SHA}, {"..\\a.pdf": SHA}, {"": SHA}, {"a": 1}):
        with pytest.raises(ValidationError):
            RuntimeSpecContext(observed_file_hashes=bad)
    with pytest.raises(ValidationError):
        RuntimeSpecContext(observed_url=5)


# ------------------------------------------------------ loader: hashing / bytes


def test_sha256_over_exact_raw_bytes_and_sensitivity():
    raw = _profile_yaml().encode()
    a = load_profile_from_bytes(raw)
    assert a.sha256 == hashlib.sha256(raw).hexdigest()
    b = load_profile_from_bytes(raw + b"# c\n")
    assert b.sha256 != a.sha256 and b.profile == a.profile
    crlf = load_profile_from_bytes(raw.replace(b"\n", b"\r\n"))
    assert crlf.sha256 != a.sha256
    assert load_profile_from_bytes(raw).sha256 == a.sha256


def test_utf8_bom_is_hashed_raw_not_stripped():
    raw = b"\xef\xbb\xbf" + _profile_yaml().encode()
    try:
        lp = load_profile_from_bytes(raw)
    except ProfileLoadError:
        return  # fail-closed acceptable
    assert lp.sha256 == hashlib.sha256(raw).hexdigest()


@pytest.mark.parametrize("payload", ["str", 1, None, bytearray(b"a: 1"), memoryview(b"a: 1"), ["a"]])
def test_non_bytes_payload_rejected_cleanly(payload):
    with pytest.raises(ProfileLoadError):
        load_profile_from_bytes(payload)


# ----------------------------------------- loader: corrupted input & redaction

SECRET_DIR = "very_secret_dir_xyz"
SECRET_NAME = "secret_name_qa.yaml"


def _assert_redacted(exc, *needles):
    text = str(exc) + repr(exc) + " ".join(str(a) for a in exc.args)
    for n in needles:
        assert n not in text, "leak of %r in %r" % (n, text)
    assert SECRET_DIR not in text and SECRET_NAME not in text and "secret_name_qa" not in text
    assert "/tmp" not in text and "/var/" not in text and "/Users" not in text and ".yaml" not in text


def _write(tmp_path, data, name=SECRET_NAME):
    d = tmp_path / SECRET_DIR
    d.mkdir(exist_ok=True)
    p = d / name
    p.write_bytes(data)
    return p


CORRUPT = {
    "invalid_utf8": b"\xff\xfe\x00\xc3\x28",
    "binary": bytes(range(256)) * 4,
    "empty": b"",
    "whitespace": b"  \n\n",
    "comment_only": b"# only comment\n",
    "list_root": b"- a\n- b\n",
    "scalar_root": b"just a scalar\n",
    "int_root": b"42\n",
    "bad_syntax": b"a: [1, 2\nb: {\n",
    "tab_indent": b"a:\n\t- b\n",
    "python_tag": b"a: !!python/object/apply:os.system ['echo pwned']\n",
    "unknown_tag": b"a: !secret_name_qa x\n",
    "null_bytes": b"a: 1\x00\n",
    "bad_date": _profile_yaml().replace("'2026-01-01'", "2026-13-45").encode(),
    "bad_date2": _profile_yaml().replace("'2026-01-01'", "2026-02-30").encode(),
    "schema_error": b"profile_id: 1\n",
    "extra_key": _profile_yaml(extra="zzz: 1\n").encode(),
    "anchors_bomb": (b"a: &a [x,x,x,x,x,x,x,x,x]\n" b"b: &b [*a,*a,*a,*a,*a,*a,*a,*a,*a]\n" b"c: &c [*b,*b,*b,*b,*b,*b,*b,*b,*b]\n"),
    "deep_nesting": b"[" * 100000 + b"]" * 100000,
    "deep_nesting_map": b"a: " + b"{a: " * 50000 + b"1" + b"}" * 50000,
}


@pytest.mark.parametrize("name", sorted(CORRUPT))
def test_corrupt_payload_raises_only_profile_load_error_and_is_redacted_from_file(tmp_path, name):
    p = _write(tmp_path, CORRUPT[name])
    with pytest.raises(ProfileLoadError) as ei:
        load_profile_from_file(p)
    _assert_redacted(ei.value, str(tmp_path), str(p), SECRET_NAME)
    with pytest.raises(ProfileLoadError) as ei2:
        load_profile_from_bytes(CORRUPT[name])
    _assert_redacted(ei2.value)


@pytest.mark.parametrize("name", sorted(CORRUPT))
def test_corrupt_payload_in_registry_is_fail_closed_and_redacted(tmp_path, name):
    _write(tmp_path, CORRUPT[name])
    with pytest.raises(ProfileLoadError) as ei:
        ProfileRegistry([tmp_path / SECRET_DIR])
    _assert_redacted(ei.value, str(tmp_path), SECRET_NAME)


def test_missing_file_and_directory_instead_of_file_redacted(tmp_path):
    missing = tmp_path / SECRET_DIR / SECRET_NAME
    with pytest.raises(ProfileLoadError) as ei:
        load_profile_from_file(missing)
    _assert_redacted(ei.value, str(missing), str(tmp_path))
    d = tmp_path / SECRET_DIR / "dir.yaml"
    d.mkdir(parents=True)
    with pytest.raises(ProfileLoadError) as ei:
        load_profile_from_file(d)
    _assert_redacted(ei.value, str(d), str(tmp_path))
    with pytest.raises(ProfileLoadError) as ei:
        load_profile_from_file(str(missing))
    _assert_redacted(ei.value, str(missing))


@pytest.mark.skipif(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0), reason="needs non-root POSIX")
def test_unreadable_file_and_directory_redacted(tmp_path):
    p = _write(tmp_path, _profile_yaml().encode())
    p.chmod(0)
    try:
        with pytest.raises(ProfileLoadError) as ei:
            load_profile_from_file(p)
        _assert_redacted(ei.value, str(p), str(tmp_path))
        with pytest.raises(ProfileLoadError) as ei:
            ProfileRegistry([p.parent])
        _assert_redacted(ei.value, str(p), str(tmp_path))
    finally:
        p.chmod(stat.S_IRUSR | stat.S_IWUSR)
    p.parent.chmod(0)
    try:
        with pytest.raises(ProfileLoadError) as ei:
            ProfileRegistry([p.parent])
        _assert_redacted(ei.value, str(p.parent), str(tmp_path))
    finally:
        p.parent.chmod(stat.S_IRWXU)


@pytest.mark.skipif(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0), reason="needs non-root POSIX")
def test_walk_error_does_not_chain_original_oserror_with_path(tmp_path):
    """Traceback-level leak: __context__/__cause__ must not carry an OSError holding a path."""
    p = _write(tmp_path, _profile_yaml().encode())
    sub = p.parent / "sub"
    sub.mkdir()
    sub.chmod(0)
    try:
        with pytest.raises(ProfileLoadError) as ei:
            ProfileRegistry([p.parent])
        exc = ei.value
        chain = []
        while exc is not None:
            chain.append(exc)
            exc = exc.__cause__ or (None if exc.__suppress_context__ else exc.__context__)
        for e in chain:
            assert not isinstance(e, OSError), "OSError with filename chained into ProfileLoadError"
    finally:
        sub.chmod(stat.S_IRWXU)


def test_error_chains_have_no_foreign_leaking_context(tmp_path):
    p = _write(tmp_path, CORRUPT["bad_syntax"])
    with pytest.raises(ProfileLoadError) as ei:
        load_profile_from_file(p)
    e = ei.value
    assert e.__cause__ is None
    assert e.__suppress_context__ or e.__context__ is None
    p2 = _write(tmp_path, CORRUPT["schema_error"], name="b.yaml")
    with pytest.raises(ProfileValidationError) as ei:
        load_profile_from_file(p2)
    assert ei.value.__suppress_context__ or ei.value.__context__ is None


@pytest.mark.parametrize(
    "bad_path",
    [
        pytest.param(123, marks=pytest.mark.xfail(reason="advisory: non-path type raises TypeError", strict=False)),
        pytest.param(None, marks=pytest.mark.xfail(reason="advisory: non-path type raises TypeError", strict=False)),
        pytest.param(b"x.yaml", marks=pytest.mark.xfail(reason="advisory: bytes path raises TypeError", strict=False)),
        "a\x00b.yaml",
        "",
    ],
)
def test_invalid_path_arguments_raise_profile_load_error(bad_path):
    with pytest.raises(ProfileLoadError) as ei:
        load_profile_from_file(bad_path)
    assert "a\x00b" not in str(ei.value)


def test_validation_error_message_has_no_input_values_or_urls():
    secret = "/Users/alice/secret_project/file.mov"
    raw = _profile_yaml().replace("version: '1'", "version: 5").replace("description: d", "description: %s" % secret).encode()
    with pytest.raises(ProfileValidationError) as ei:
        load_profile_from_bytes(raw)
    assert secret not in str(ei.value) and "errors.pydantic.dev" not in str(ei.value)
    raw = _profile_yaml().replace("domain: video", "domain: %s" % secret).encode()
    with pytest.raises(ProfileValidationError) as ei:
        load_profile_from_bytes(raw)
    assert secret not in str(ei.value) and "alice" not in str(ei.value)


def test_validation_error_does_not_echo_secret_values_in_nested_fields():
    secret = "S3CRET_TOKEN_VALUE"
    raw = _profile_yaml(extra="variants:\n  - when: {a: [%s, null]}\n    rules: {r: {equals: 1}}\n" % secret).encode()
    with pytest.raises(ProfileValidationError) as ei:
        load_profile_from_bytes(raw)
    assert secret not in str(ei.value)
    raw = _profile_yaml().replace("equals: 25", "equals: 25, min: %s" % secret).encode()
    with pytest.raises(ProfileValidationError) as ei:
        load_profile_from_bytes(raw)
    assert secret not in str(ei.value)


@pytest.mark.xfail(reason="advisory hardening: contract silent on duplicate YAML keys", strict=False)
def test_yaml_duplicate_keys_are_not_silently_accepted():
    """Duplicate YAML mapping keys silently take the last value in PyYAML (fail-open risk)."""
    raw = _profile_yaml().replace("rules:\n", "rules:\n  video.fps: {equals: 30}\n").encode()
    with pytest.raises(ProfileLoadError):
        load_profile_from_bytes(raw)


# ------------------------------------------------------------ registry behaviour


def test_symlink_to_same_file_is_deduplicated(tmp_path):
    a = tmp_path / "a"
    b = tmp_path / "b"
    a.mkdir()
    b.mkdir()
    target = a / "p.yaml"
    target.write_bytes(_profile_yaml("qa.one").encode())
    (b / "link.yaml").symlink_to(target)
    reg = ProfileRegistry([a, b])
    assert reg.list_ids() == ["qa.one"] and len(reg) == 1
    reg2 = ProfileRegistry([b, a])
    assert reg2.list_ids() == ["qa.one"]
    assert reg.get("qa.one").sha256 == hashlib.sha256(target.read_bytes()).hexdigest()


def test_same_directory_listed_twice_is_deduplicated(tmp_path):
    (tmp_path / "p.yaml").write_bytes(_profile_yaml("qa.one").encode())
    assert ProfileRegistry([tmp_path, tmp_path]).list_ids() == ["qa.one"]
    assert ProfileRegistry([tmp_path, str(tmp_path) + "/."]).list_ids() == ["qa.one"]


def test_symlink_inside_same_dir_deduplicated(tmp_path):
    (tmp_path / "p.yaml").write_bytes(_profile_yaml("qa.one").encode())
    (tmp_path / "q.yml").symlink_to(tmp_path / "p.yaml")
    assert ProfileRegistry([tmp_path]).list_ids() == ["qa.one"]


def test_two_different_files_same_profile_id_is_duplicate_error(tmp_path):
    secret_dir = tmp_path / SECRET_DIR
    secret_dir.mkdir()
    (secret_dir / "a.yaml").write_bytes(_profile_yaml("qa.dup").encode())
    # different bytes (comment), same id
    (secret_dir / SECRET_NAME).write_bytes(_profile_yaml("qa.dup").encode() + b"# x\n")
    with pytest.raises(DuplicateProfileError) as ei:
        ProfileRegistry([secret_dir])
    _assert_redacted(ei.value, str(tmp_path))


def test_identical_content_two_real_copies_is_still_duplicate(tmp_path):
    (tmp_path / "a.yaml").write_bytes(_profile_yaml("qa.dup").encode())
    (tmp_path / "b.yaml").write_bytes(_profile_yaml("qa.dup").encode())
    with pytest.raises(DuplicateProfileError):
        ProfileRegistry([tmp_path])


def test_duplicate_across_directories_and_custom_subdir(tmp_path):
    root = tmp_path / "profiles"
    (root / "custom").mkdir(parents=True)
    (root / "x.yaml").write_bytes(_profile_yaml("qa.dup").encode())
    (root / "custom" / "y.yml").write_bytes(_profile_yaml("qa.dup").encode() + b"#\n")
    with pytest.raises(DuplicateProfileError):
        ProfileRegistry([root])
    with pytest.raises(DuplicateProfileError):
        ProfileRegistry([root, root / "custom"])


def test_deterministic_order_and_sorted_ids(tmp_path):
    for name, pid in (("z.yaml", "qa.zeta"), ("a.yml", "qa.alpha"), ("m.YAML", "qa.mid")):
        (tmp_path / name).write_bytes(_profile_yaml(pid).encode())
    (tmp_path / "ignored.txt").write_bytes(b"not yaml: [")
    (tmp_path / "ignored.yaml.bak").write_bytes(b"\xff")
    reg = ProfileRegistry([tmp_path])
    assert reg.list_ids() == ["qa.alpha", "qa.mid", "qa.zeta"]
    assert "qa.alpha" in reg and reg.contains("qa.mid") and "nope" not in reg
    assert not reg.contains(None) and (None not in reg) and (5 not in reg)


def test_get_unknown_raises_not_found_redacted(tmp_path):
    reg = ProfileRegistry([tmp_path])
    assert reg.list_ids() == []
    for pid in ("nope.id", "", None, 5, "/etc/passwd"):
        with pytest.raises(ProfileNotFoundError) as ei:
            reg.get(pid)
        assert "/etc/passwd" not in str(ei.value)


def test_registry_nonexistent_or_file_root_redacted(tmp_path):
    missing = tmp_path / SECRET_DIR / "nope"
    with pytest.raises(ProfileLoadError) as ei:
        ProfileRegistry([missing])
    _assert_redacted(ei.value, str(missing), str(tmp_path))
    f = tmp_path / SECRET_NAME
    f.write_bytes(b"x")
    with pytest.raises(ProfileLoadError) as ei:
        ProfileRegistry([f])
    _assert_redacted(ei.value, str(f), str(tmp_path))
    with pytest.raises(ProfileLoadError):
        ProfileRegistry([tmp_path, missing])


def test_registry_single_str_or_path_not_iterated_as_chars(tmp_path):
    (tmp_path / "p.yaml").write_bytes(_profile_yaml("qa.one").encode())
    assert ProfileRegistry(tmp_path).list_ids() == ["qa.one"]
    assert ProfileRegistry(str(tmp_path)).list_ids() == ["qa.one"]
    assert ProfileRegistry().list_ids() == []


def test_registry_broken_symlink_and_symlink_loop_fail_closed(tmp_path):
    (tmp_path / "ok.yaml").write_bytes(_profile_yaml("qa.one").encode())
    (tmp_path / "broken.yaml").symlink_to(tmp_path / "missing_target")
    with pytest.raises(ProfileLoadError) as ei:
        ProfileRegistry([tmp_path])
    _assert_redacted(ei.value, str(tmp_path))


def test_registry_symlink_loop_directory_terminates(tmp_path):
    (tmp_path / "ok.yaml").write_bytes(_profile_yaml("qa.one").encode())
    (tmp_path / "loop").symlink_to(tmp_path, target_is_directory=True)
    reg = ProfileRegistry([tmp_path])
    assert reg.list_ids() == ["qa.one"]


def test_registry_failure_is_atomic_no_partial_state_exposed(tmp_path):
    (tmp_path / "a.yaml").write_bytes(_profile_yaml("qa.one").encode())
    (tmp_path / "b.yaml").write_bytes(b"- broken")
    with pytest.raises(ProfileLoadError):
        ProfileRegistry([tmp_path])


def test_loaded_profile_is_frozen_and_validated():
    from dataclasses import FrozenInstanceError

    from engine.registry import LoadedProfile

    lp = load_profile_from_bytes(_profile_yaml().encode())
    with pytest.raises(FrozenInstanceError):
        lp.sha256 = "b" * 64
    with pytest.raises((TypeError, ValueError)):
        LoadedProfile(profile=lp.profile, sha256="zz")
    with pytest.raises((TypeError, ValueError)):
        LoadedProfile(profile={}, sha256=SHA)


def test_sha_in_verdict_matches_loaded_profile_sha():
    lp = load_profile_from_bytes(_profile_yaml().encode())
    v = Verdict(verdict="PASS", flags=[], profile_id=lp.profile.profile_id, profile_sha256=lp.sha256, checks=[])
    assert v.profile_sha256 == lp.sha256


# ------------------------------------------------- architecture / offline / py39


def _run_py(code):
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_ROOT)
    return subprocess.run([sys.executable, "-c", code], cwd=str(REPO_ROOT), env=env, capture_output=True, text=True, timeout=60)


def test_import_engine_does_not_load_domains_or_network_libs():
    code = (
        "import sys, engine, engine.schema, engine.registry\n"
        "bad = ['domains', 'socket_wrapper', 'requests', 'urllib3', 'httpx', 'aiohttp', 'http.client',"
        " 'urllib.request', 'ftplib', 'smtplib', 'ssl', 'websocket', 'websockets', 'subprocess']\n"
        "loaded = [m for m in bad if m in sys.modules or any(k.startswith(m + '.') for k in sys.modules)]\n"
        "print('LOADED=' + ','.join(sorted(loaded)))\n"
    )
    r = _run_py(code)
    assert r.returncode == 0, r.stderr
    loaded = r.stdout.strip().split("LOADED=")[1]
    assert loaded == "", loaded


def test_engine_has_no_network_or_domain_imports_statically():
    forbidden = {"socket", "requests", "urllib", "urllib3", "httpx", "aiohttp", "http", "ftplib", "smtplib", "ssl", "domains", "subprocess", "telnetlib", "xmlrpc"}
    for src in sorted((REPO_ROOT / "engine").glob("*.py")):
        tree = ast.parse(src.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            for n in names:
                assert n.split(".")[0] not in forbidden, "%s imports %s" % (src.name, n)


def test_import_engine_blocks_socket_creation():
    code = (
        "import socket\n"
        "def _deny(*a, **k): raise RuntimeError('NETWORK')\n"
        "socket.socket = _deny; socket.create_connection = _deny; socket.getaddrinfo = _deny\n"
        "import engine\n"
        "from engine import ProfileRegistry\n"
        "import tempfile\n"
        "ProfileRegistry([tempfile.mkdtemp()])\n"
        "print('OK')\n"
    )
    r = _run_py(code)
    assert r.returncode == 0 and "OK" in r.stdout, r.stderr


def test_engine_public_exports_resolve():
    import engine

    for name in engine.__all__:
        assert hasattr(engine, name), name


def test_engine_sources_are_python39_syntax_compatible():
    for src in sorted((REPO_ROOT / "engine").glob("*.py")):
        text = src.read_text(encoding="utf-8")
        ast.parse(text, feature_version=(3, 9))
        assert "from __future__ import annotations" in text, src.name
        tree = ast.parse(text, feature_version=(3, 9))
        for node in ast.walk(tree):
            assert not isinstance(node, getattr(ast, "Match", ())), "match statement"
            if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
                raise AssertionError("runtime `X | Y` expression in %s:%d" % (src.name, node.lineno))
            if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name) and node.value.id in ("list", "dict", "set", "tuple"):
                # PEP585 builtin generics at runtime are fine in 3.9, but flag in assignments for 3.8 safety
                pass


def test_pydantic_annotations_resolve_without_pep604_at_runtime():
    # Forces resolution of all string annotations (model_rebuild) as Python 3.9 would.
    import typing

    import engine.schema as schema

    for name in dir(schema):
        obj = getattr(schema, name)
        if isinstance(obj, type) and issubclass(obj, schema.ContractModel):
            typing.get_type_hints(obj, vars(schema))


def test_no_prod_edits_outside_allowed_files():
    r = subprocess.run(["git", "status", "--porcelain", "--untracked-files=all"], cwd=str(REPO_ROOT), capture_output=True, text=True)
    allowed_prefixes = (
        "engine/__init__.py", "engine/schema.py", "engine/registry.py",
        "tests/", "tasks/", "engine/__pycache__",
    )
    for line in r.stdout.splitlines():
        path = line[3:].strip()
        assert path.startswith(allowed_prefixes) or "__pycache__" in path or path == ".gitignore", path
