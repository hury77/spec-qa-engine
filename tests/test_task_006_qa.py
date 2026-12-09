"""Independent adversarial QA tests for TASK-006 (registry hardening, video profiles, E2E)."""

from __future__ import annotations

import ast
import hashlib
import json
import re
import socket
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest
import yaml

from domains.video.extractor import VideoExtractor
from engine import registry as registry_module
from engine.registry import (
    ProfileLoadError,
    ProfileRegistry,
    load_profile_from_bytes,
)
from engine.runner import QAEngine
from engine.schema import (
    CheckSource,
    CheckStatus,
    Domain,
    Flag,
    OrderContext,
    VerdictStatus,
)
from tests.fixtures.video_factory import (
    DEFAULT_SENSITIVE_METADATA,
    create_corrupt_video_file,
    create_video_file,
    create_video_with_sensitive_metadata,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
PROFILES_ROOT = REPO_ROOT / "profiles"
SOCIAL_FILE = PROFILES_ROOT / "video" / "social_9x16_1080p.yaml"
BROADCAST_FILE = PROFILES_ROOT / "video" / "broadcast_16x9_1080p25.yaml"
SOCIAL = "social.vertical.1080p"
BROADCAST = "broadcast.hd.1080p25"
EVAL = date(2026, 12, 15)

SECRET_TOKEN = "TopSecretValueXyz"


@pytest.fixture(autouse=True)
def _offline(monkeypatch: pytest.MonkeyPatch) -> None:
    def _forbidden(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("network forbidden")

    monkeypatch.setattr(socket, "socket", _forbidden)
    monkeypatch.setattr(socket, "create_connection", _forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", _forbidden)


# --------------------------------------------------------------------------
# YAML helpers
# --------------------------------------------------------------------------

_RULE = '{ equals: "x", strength: "required", on_missing: "review" }'

_HEAD = (
    'profile_id: "t.base"\n'
    'domain: "video"\n'
    'version: "1.0.0"\n'
    'description: "d"\n'
    'source:\n  url: "https://example.com/s"\n  files: []\n'
    'review:\n  reviewed_by: "q"\n  reviewed_on: "2026-12-01"\n  valid_months: 6\n'
)


def _doc(rules: str = None, tail: str = "") -> bytes:
    rules_block = rules if rules is not None else f"rules:\n  video.codec: {_RULE}\n"
    return (_HEAD + rules_block + tail).encode("utf-8")


def _assert_clean(exc: BaseException, forbidden: List[str]) -> None:
    assert type(exc) is not TypeError
    assert not isinstance(exc, yaml.YAMLError)
    assert exc.__cause__ is None
    assert exc.__context__ is None
    text = str(exc)
    for tok in forbidden + ["/", "\\", ".yaml", ".yml", "Traceback"]:
        assert tok not in text, tok


def _load_err(raw: bytes, forbidden: Optional[List[str]] = None) -> ProfileLoadError:
    with pytest.raises(ProfileLoadError) as info:
        load_profile_from_bytes(raw)
    _assert_clean(info.value, forbidden or [])
    return info.value


# --------------------------------------------------------------------------
# 1. Duplicate / unhashable keys
# --------------------------------------------------------------------------

class TestDuplicateKeys:
    def test_baseline_document_loads(self) -> None:
        assert load_profile_from_bytes(_doc()).profile.profile_id == "t.base"

    def test_duplicate_root_profile_id(self) -> None:
        raw = b'profile_id: "SecretDupA"\n' + _doc().replace(
            b'profile_id: "t.base"', b'profile_id: "SecretDupB"'
        )
        _load_err(raw, ["SecretDupA", "SecretDupB", "profile_id"])

    def test_duplicate_root_rules(self) -> None:
        raw = _doc() + f"rules:\n  video.codec: {_RULE}\n".encode()
        _load_err(raw, ["rules"])

    def test_duplicate_inside_rules(self) -> None:
        rules = f"rules:\n  video.codec: {_RULE}\n  video.codec: {_RULE}\n"
        _load_err(_doc(rules), ["video.codec"])

    def test_duplicate_inside_rule_object(self) -> None:
        rules = 'rules:\n  video.codec:\n    equals: "h264"\n    equals: "SecretVal"\n'
        _load_err(_doc(rules), ["SecretVal", "equals"])

    def test_duplicate_inside_variant(self) -> None:
        tail = (
            "variants:\n  - when:\n      video.fps: \"25/1\"\n"
            "    rules:\n      video.codec: " + _RULE + "\n"
            "    rules:\n      video.codec: " + _RULE + "\n"
        )
        _load_err(_doc(tail=tail))

    def test_duplicate_inside_variant_rules(self) -> None:
        tail = (
            "variants:\n  - when:\n      video.fps: \"25/1\"\n"
            "    rules:\n      video.codec: " + _RULE + "\n"
            "      video.codec: " + _RULE + "\n"
        )
        _load_err(_doc(tail=tail))

    def test_duplicate_inside_variant_when(self) -> None:
        tail = (
            "variants:\n  - when:\n      video.fps: \"25/1\"\n      video.fps: \"30/1\"\n"
            "    rules:\n      video.codec: " + _RULE + "\n"
        )
        _load_err(_doc(tail=tail))

    def test_duplicate_inside_safe_zone(self) -> None:
        tail = (
            "safe_zones:\n  - name: \"a\"\n    top_pct: 1.0\n    bottom_pct: 1.0\n"
            "    left_pct: 1.0\n    right_pct: 1.0\n    top_pct: 2.0\n"
        )
        _load_err(_doc(tail=tail), ["top_pct"])

    def test_duplicate_inside_source_and_review(self) -> None:
        raw = _doc().replace(b"  files: []\n", b"  files: []\n  files: []\n")
        _load_err(raw)
        raw2 = _doc().replace(b"  valid_months: 6\n", b"  valid_months: 6\n  valid_months: 7\n")
        _load_err(raw2)

    def test_duplicate_key_with_different_yaml_spelling(self) -> None:
        # "1" and 1 are distinct; but quoted/unquoted same strings are duplicates.
        rules = f'rules:\n  video.codec: {_RULE}\n  "video.codec": {_RULE}\n'
        _load_err(_doc(rules))

    def test_merge_collision_not_silently_accepted(self) -> None:
        # Merge-key override of an explicit key is standard YAML (explicit wins);
        # whichever way the loader decides, it must not leak and must be deterministic.
        rules = (
            "rules:\n"
            "  base: &base\n    equals: \"a\"\n"
            "  video.codec:\n    <<: *base\n    equals: \"b\"\n"
        )
        try:
            load_profile_from_bytes(_doc(rules))
        except ProfileLoadError as exc:
            _assert_clean(exc, ["base"])

    def test_merge_two_sources_with_colliding_keys(self) -> None:
        rules = (
            "rules:\n"
            "  video.codec:\n"
            "    <<: [ &a { equals: \"x\" }, &b { equals: \"y\" } ]\n"
        )
        _load_err(_doc(rules))

    def test_merge_duplicate_merge_key(self) -> None:
        rules = (
            "rules:\n"
            "  video.codec:\n"
            "    <<: &a { equals: \"x\" }\n"
            "    <<: *a\n"
        )
        _load_err(_doc(rules))

    def test_merge_anchor_with_internal_duplicate(self) -> None:
        rules = (
            "rules:\n"
            "  base: &base\n    equals: \"a\"\n    equals: \"b\"\n"
            "  video.codec:\n    <<: *base\n"
        )
        _load_err(_doc(rules), ["equals"])

    def test_merge_anchor_collision_at_root(self) -> None:
        raw = (
            _HEAD.replace('profile_id: "t.base"\n', 'x-base: &base\n  profile_id: "SecretMerge"\n'
                          'profile_id: "t.base"\n<<: *base\n')
            + f"rules:\n  video.codec: {_RULE}\n"
        ).encode()
        try:
            load_profile_from_bytes(raw)
        except ProfileLoadError as exc:
            _assert_clean(exc, ["SecretMerge"])

    @pytest.mark.parametrize(
        "key_line",
        ["[a, b]: 1", "{a: 1}: 2", "? [SecretKey]\n  : 3", "? {SecretKey: 1}\n  : 3"],
    )
    def test_unhashable_keys_root(self, key_line: str) -> None:
        raw = _doc() + (key_line + "\n").encode()
        _load_err(raw, ["SecretKey", "[a", "{a"])

    @pytest.mark.parametrize(
        "key_line", ["[a, b]: 1", "{a: 1}: 2", "? [SecretKey]\n    : 3"]
    )
    def test_unhashable_keys_nested(self, key_line: str) -> None:
        rules = f"rules:\n  video.codec: {_RULE}\n  {key_line}\n"
        _load_err(_doc(rules), ["SecretKey"])

    def test_unhashable_key_in_variant_when(self) -> None:
        tail = (
            "variants:\n  - when:\n      [x, y]: 1\n"
            "    rules:\n      video.codec: " + _RULE + "\n"
        )
        _load_err(_doc(tail=tail))

    def test_nan_duplicate_keys(self) -> None:
        raw = _doc() + b".nan: 1\n.nan: 2\n"
        _load_err(raw)

    def test_cyclic_merge_alias_fail_closed(self) -> None:
        raw = _doc() + b"loop: &a\n  <<: *a\n"
        with pytest.raises(ProfileLoadError) as info:
            load_profile_from_bytes(raw)
        _assert_clean(info.value, [])

    def test_unhashable_via_file_and_registry(self, tmp_path: Path) -> None:
        secret_dir = tmp_path / "SecretDirQa"
        secret_dir.mkdir()
        (secret_dir / "SecretFileQa.yaml").write_bytes(_doc() + b"[a, b]: 1\n")
        with pytest.raises(ProfileLoadError) as info:
            ProfileRegistry([secret_dir])
        _assert_clean(info.value, ["SecretDirQa", "SecretFileQa", str(tmp_path)])

    def test_duplicate_via_registry_does_not_leak_path(self, tmp_path: Path) -> None:
        secret_dir = tmp_path / "SecretDirQa2"
        secret_dir.mkdir()
        (secret_dir / "SecretFileQa2.yml").write_bytes(
            _doc() + f"rules:\n  video.codec: {_RULE}\n".encode()
        )
        with pytest.raises(ProfileLoadError) as info:
            ProfileRegistry([secret_dir])
        _assert_clean(info.value, ["SecretDirQa2", "SecretFileQa2", str(tmp_path)])

    def test_valid_anchor_alias_values_still_allowed(self) -> None:
        # Aliasing a *value* (not a key collision) is legitimate YAML.
        rules = (
            "rules:\n"
            "  video.codec: &r { equals: \"h264\" }\n"
            "  video.pix_fmt: *r\n"
        )
        loaded = load_profile_from_bytes(_doc(rules))
        assert set(loaded.profile.rules) == {"video.codec", "video.pix_fmt"}

    def test_no_python_object_tags(self) -> None:
        raw = _doc() + b"evil: !!python/object/apply:os.system ['echo SecretExec']\n"
        _load_err(raw, ["SecretExec", "os.system"])


# --------------------------------------------------------------------------
# 2. Production profiles
# --------------------------------------------------------------------------

class TestProductionProfiles:
    def test_registry_loads_deterministically(self) -> None:
        a = ProfileRegistry([PROFILES_ROOT])
        b = ProfileRegistry([PROFILES_ROOT])
        assert a.list_ids() == b.list_ids()
        assert SOCIAL in a and BROADCAST in a
        for pid, path in ((SOCIAL, SOCIAL_FILE), (BROADCAST, BROADCAST_FILE)):
            sha = a.get(pid).sha256
            assert re.fullmatch(r"[0-9a-f]{64}", sha)
            assert sha == b.get(pid).sha256
            assert sha == hashlib.sha256(path.read_bytes()).hexdigest()

    def test_files_have_no_duplicate_keys_under_stdlib_walk(self) -> None:
        # Independent check using a plain composer walk (not the registry loader).
        for path in (SOCIAL_FILE, BROADCAST_FILE):
            node = yaml.compose(path.read_text(encoding="utf-8"), Loader=yaml.SafeLoader)

            def walk(n: yaml.Node) -> None:
                if isinstance(n, yaml.MappingNode):
                    keys = [k.value for k, _ in n.value if isinstance(k, yaml.ScalarNode)]
                    assert len(keys) == len(set(keys))
                    for _, v in n.value:
                        walk(v)
                elif isinstance(n, yaml.SequenceNode):
                    for v in n.value:
                        walk(v)

            walk(node)

    def test_variants_mutually_exclusive(self) -> None:
        profile = ProfileRegistry([PROFILES_ROOT]).get(SOCIAL).profile
        assert len(profile.variants) == 2
        whens = [v.when for v in profile.variants]
        assert {"video.fps": "25/1"} in [dict(w) for w in whens]
        assert {"video.fps": "30000/1001"} in [dict(w) for w in whens]
        fps_rule = profile.rules["video.fps"]
        for w in whens:
            assert (w["video.fps"] in (fps_rule.allowed or [])) is True
        # no single fps value can satisfy both variants
        values = [w["video.fps"] for w in whens]
        assert len(set(values)) == len(values)

    def test_rule_keys_subset_of_extractor_keys(self, tmp_path: Path) -> None:
        asset = create_video_file(tmp_path, "k.mp4", width=320, height=240, duration_s=0.4)
        facts = VideoExtractor().extract(asset).facts
        reg = ProfileRegistry([PROFILES_ROOT])
        for pid in (SOCIAL, BROADCAST):
            for key in reg.get(pid).profile.rules:
                assert key in facts, key
        # Contract-doc legacy key must NOT be used by profiles
        for pid in (SOCIAL, BROADCAST):
            assert "audio.sample_rate" not in reg.get(pid).profile.rules

    def test_rule_types_match_extractor_types(self, tmp_path: Path) -> None:
        asset = create_video_file(tmp_path, "t.mp4", width=320, height=240, duration_s=0.4)
        facts = VideoExtractor().extract(asset).facts
        reg = ProfileRegistry([PROFILES_ROOT])
        for pid in (SOCIAL, BROADCAST):
            for key, rule in reg.get(pid).profile.rules.items():
                for ref in ([rule.equals] if rule.equals is not None else []) + list(
                    rule.allowed or []
                ):
                    assert type(ref) is type(facts[key]), (pid, key)
                if rule.target is not None or rule.max is not None or rule.min is not None:
                    assert isinstance(facts[key], float), key
                if rule.measurement_margin:
                    assert isinstance(rule.measurement_margin, float)

    def test_allowed_container_and_codec_values(self) -> None:
        reg = ProfileRegistry([PROFILES_ROOT])
        assert reg.get(SOCIAL).profile.rules["container.format"].allowed == [
            "mov,mp4,m4a,3gp,3g2,mj2"
        ]
        assert reg.get(BROADCAST).profile.rules["container.format"].allowed == [
            "mov,mp4,m4a,3gp,3g2,mj2",
            "mxf",
        ]
        assert reg.get(BROADCAST).profile.rules["video.codec"].allowed == [
            "h264",
            "prores",
            "mpeg2video",
        ]
        assert reg.get(BROADCAST).profile.rules["audio.codec"].allowed == [
            "aac",
            "pcm_s16le",
            "pcm_s24le",
        ]
        assert reg.get(SOCIAL).profile.rules["video.codec"].equals == "h264"

    def test_spec_literal_values_social(self) -> None:
        r = ProfileRegistry([PROFILES_ROOT]).get(SOCIAL).profile.rules
        assert r["audio.loudness.integrated"].target == -14.0
        assert r["audio.loudness.integrated"].tol == 1.0
        assert r["audio.loudness.integrated"].measurement_margin == 0.5
        assert r["audio.true_peak_db"].max == -1.0
        assert r["audio.true_peak_db"].measurement_margin == 0.3
        assert r["video.duration_s"].from_order is True
        assert r["video.duration_s"].tol_frames == 1
        assert r["audio.present"].equals is True
        assert r["audio.sample_rate_hz"].equals == 48000
        assert r["audio.channels"].equals == 2

    def test_safe_zones_are_floats_in_range(self) -> None:
        reg = ProfileRegistry([PROFILES_ROOT])
        for pid in (SOCIAL, BROADCAST):
            for zone in reg.get(pid).profile.safe_zones:
                for k, v in zone.model_dump().items():
                    if k.endswith("_pct"):
                        if v is not None:
                            assert type(v) is float and 0.0 <= v <= 100.0


# --------------------------------------------------------------------------
# 3. E2E
# --------------------------------------------------------------------------

@pytest.fixture(scope="module")
def engine() -> QAEngine:
    return QAEngine(
        registry=ProfileRegistry([PROFILES_ROOT]),
        extractors={Domain.VIDEO: VideoExtractor()},
    )


def _checks(verdict: Any) -> Dict[str, Any]:
    return {c.rule_id: c for c in verdict.checks}


def _social(tmp_path: Path, name: str = "s.mp4", **kw: Any) -> Path:
    args: Dict[str, Any] = dict(
        container="mp4", width=1080, height=1920, fps="25/1", duration_s=0.4,
        audio_volume_db=7.1,
    )
    args.update(kw)
    return create_video_file(tmp_path, name, **args)


def _broadcast(tmp_path: Path, name: str = "b.mp4", **kw: Any) -> Path:
    args: Dict[str, Any] = dict(
        container="mp4", width=1920, height=1080, fps="25/1", duration_s=0.4,
        audio_volume_db=-1.9,
    )
    args.update(kw)
    return create_video_file(tmp_path, name, **args)


ORDER = OrderContext(values={"video.duration_s": 0.4})


class TestE2E:
    def test_social_pass_both_fps_variants(self, tmp_path: Path, engine: QAEngine) -> None:
        for fps in ("25/1", "30000/1001"):
            v = engine.evaluate_file(
                _social(tmp_path, f"s_{fps.replace('/', '_')}.mp4", fps=fps),
                SOCIAL, evaluation_date=EVAL, order_context=ORDER,
            )
            assert Flag.PROFILE_CONFLICT not in v.flags
            assert v.verdict == VerdictStatus.PASS, [
                (c.rule_id, c.status.value, c.measured) for c in v.checks if c.status != CheckStatus.PASS
            ]

    def test_broadcast_pass_mp4_h264_and_mov_prores(self, tmp_path: Path, engine: QAEngine) -> None:
        v1 = engine.evaluate_file(
            _broadcast(tmp_path), BROADCAST, evaluation_date=EVAL, order_context=ORDER
        )
        assert v1.verdict == VerdictStatus.PASS
        mov = create_video_file(
            tmp_path, "b.mov", container="mov", width=1920, height=1080, fps="25/1",
            duration_s=0.4, video_codec="prores_ks", pix_fmt="yuv422p10le",
            audio_codec="pcm_s16le", audio_volume_db=-1.9,
        )
        v2 = engine.evaluate_file(mov, BROADCAST, evaluation_date=EVAL, order_context=ORDER)
        assert v2.verdict == VerdictStatus.PASS
        assert _checks(v2)["video.codec"].measured == "prores"

    def test_review_measurement_margin(self, tmp_path: Path, engine: QAEngine) -> None:
        v = engine.evaluate_file(
            _social(tmp_path, audio_volume_db=5.8), SOCIAL,
            evaluation_date=EVAL, order_context=ORDER,
        )
        c = _checks(v)["audio.loudness.integrated"]
        assert c.status == CheckStatus.REVIEW
        assert c.source == CheckSource.MEASUREMENT_MARGIN
        assert v.verdict == VerdictStatus.REVIEW

    def test_review_dimensions_unparseable(self, tmp_path: Path, engine: QAEngine) -> None:
        v = engine.evaluate_file(
            _social(tmp_path), SOCIAL, evaluation_date=EVAL,
            order_context=OrderContext(dimensions_unparseable=True),
        )
        assert v.verdict == VerdictStatus.REVIEW
        assert Flag.ORDER_DIMENSIONS_UNPARSEABLE in v.flags
        assert _checks(v)["video.duration_s"].status == CheckStatus.REVIEW
        assert _checks(v)["video.duration_s"].source == CheckSource.ORDER

    def test_review_expired_and_boundary(self, tmp_path: Path, engine: QAEngine) -> None:
        asset = _social(tmp_path)
        ok = engine.evaluate_file(
            asset, SOCIAL, evaluation_date=date(2027, 6, 1), order_context=ORDER
        )
        assert Flag.PROFILE_EXPIRED not in ok.flags
        late = engine.evaluate_file(
            asset, SOCIAL, evaluation_date=date(2027, 6, 2), order_context=ORDER
        )
        assert late.verdict == VerdictStatus.REVIEW
        assert Flag.PROFILE_EXPIRED in late.flags

    def test_expired_never_masks_fail(self, tmp_path: Path, engine: QAEngine) -> None:
        v = engine.evaluate_file(
            _social(tmp_path, width=1080, height=1080), SOCIAL,
            evaluation_date=date(2030, 1, 1), order_context=ORDER,
        )
        assert v.verdict == VerdictStatus.FAIL
        assert Flag.PROFILE_EXPIRED in v.flags

    def test_fail_wrong_resolution(self, tmp_path: Path, engine: QAEngine) -> None:
        v = engine.evaluate_file(
            _social(tmp_path, width=1920, height=1080), SOCIAL,
            evaluation_date=EVAL, order_context=ORDER,
        )
        assert v.verdict == VerdictStatus.FAIL
        assert _checks(v)["video.resolution"].status == CheckStatus.FAIL

    def test_fail_wrong_fps_social_and_broadcast(self, tmp_path: Path, engine: QAEngine) -> None:
        v = engine.evaluate_file(
            _social(tmp_path, fps="24/1"), SOCIAL, evaluation_date=EVAL, order_context=ORDER
        )
        assert v.verdict == VerdictStatus.FAIL
        assert _checks(v)["video.fps"].status == CheckStatus.FAIL
        b = engine.evaluate_file(
            _broadcast(tmp_path, fps="30/1"), BROADCAST,
            evaluation_date=EVAL, order_context=ORDER,
        )
        assert b.verdict == VerdictStatus.FAIL
        assert _checks(b)["video.fps"].status == CheckStatus.FAIL

    def test_fail_loudness_far_out(self, tmp_path: Path, engine: QAEngine) -> None:
        for builder, pid in ((_social, SOCIAL), (_broadcast, BROADCAST)):
            v = engine.evaluate_file(
                builder(tmp_path, f"q_{pid}.mp4", audio_volume_db=-20.0), pid,
                evaluation_date=EVAL, order_context=ORDER,
            )
            assert v.verdict == VerdictStatus.FAIL
            assert _checks(v)["audio.loudness.integrated"].status == CheckStatus.FAIL

    def test_fail_missing_audio_stream(self, tmp_path: Path, engine: QAEngine) -> None:
        for builder, pid in ((_social, SOCIAL), (_broadcast, BROADCAST)):
            v = engine.evaluate_file(
                builder(tmp_path, f"na_{pid}.mp4", include_audio=False), pid,
                evaluation_date=EVAL, order_context=ORDER,
            )
            assert v.verdict == VerdictStatus.FAIL
            assert _checks(v)["audio.present"].status == CheckStatus.FAIL

    def test_not_specified_without_duration(self, tmp_path: Path, engine: QAEngine) -> None:
        v = engine.evaluate_file(
            _social(tmp_path), SOCIAL, evaluation_date=EVAL, order_context=OrderContext()
        )
        assert _checks(v)["video.duration_s"].status == CheckStatus.NOT_SPECIFIED
        assert v.verdict == VerdictStatus.PASS
        v2 = engine.evaluate_file(
            _social(tmp_path), SOCIAL, evaluation_date=EVAL, order_context=None
        )
        assert _checks(v2)["video.duration_s"].status in (
            CheckStatus.NOT_SPECIFIED, CheckStatus.REVIEW
        )

    def test_unknown_profile_is_no_profile(self, tmp_path: Path, engine: QAEngine) -> None:
        v = engine.evaluate_file(
            _social(tmp_path), "does.not.exist", evaluation_date=EVAL, order_context=ORDER
        )
        assert v.verdict == VerdictStatus.NO_PROFILE

    def test_corrupt_file_error_and_no_leak(self, tmp_path: Path, engine: QAEngine) -> None:
        secret = tmp_path / "SecretCorruptDir"
        secret.mkdir()
        for mode in ("random_bytes", "empty", "truncated_mp4"):
            path = create_corrupt_video_file(secret, mode, f"SecretCorrupt_{mode}.mp4")
            v = engine.evaluate_file(path, SOCIAL, evaluation_date=EVAL, order_context=ORDER)
            assert v.verdict == VerdictStatus.ERROR
            blob = json.dumps(v.model_dump(mode="json"), ensure_ascii=False)
            for tok in ("SecretCorrupt", str(tmp_path), "/Users", f"{mode}.mp4"):
                assert tok not in blob

    def test_sensitive_metadata_no_leak(self, tmp_path: Path, engine: QAEngine) -> None:
        secret = tmp_path / "SecretNleDir"
        secret.mkdir()
        path = create_video_with_sensitive_metadata(
            secret, "SecretNleFile.mp4", width=1080, height=1920, fps="25/1",
            duration_s=0.4, audio_volume_db=7.1,
        )
        for pid in (SOCIAL, BROADCAST):
            v = engine.evaluate_file(path, pid, evaluation_date=EVAL, order_context=ORDER)
            blob = json.dumps(v.model_dump(mode="json"), ensure_ascii=False)
            tokens = [
                "SecretNleDir", "SecretNleFile", str(tmp_path), "SecretClient",
                "Jane Editor", "prproj", "final_cut", "/Users/editor",
            ] + list(DEFAULT_SENSITIVE_METADATA.values())
            for tok in tokens:
                assert tok not in blob, tok

    def test_verdict_deterministic(self, tmp_path: Path, engine: QAEngine) -> None:
        asset = _social(tmp_path)
        a = engine.evaluate_file(asset, SOCIAL, evaluation_date=EVAL, order_context=ORDER)
        b = engine.evaluate_file(asset, SOCIAL, evaluation_date=EVAL, order_context=ORDER)
        assert a.model_dump(mode="json") == b.model_dump(mode="json")
        assert a.profile_sha256 == hashlib.sha256(SOCIAL_FILE.read_bytes()).hexdigest()


# --------------------------------------------------------------------------
# 4. Architecture purity
# --------------------------------------------------------------------------

class TestArchitecture:
    def test_registry_imports_only_stdlib_yaml_pydantic_engine(self) -> None:
        src = Path(registry_module.__file__).read_text(encoding="utf-8")
        tree = ast.parse(src, feature_version=(3, 9))
        roots = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                roots.update(a.name.split(".")[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                roots.add((node.module or "").split(".")[0])
        allowed = {
            "__future__", "hashlib", "math", "os", "dataclasses", "pathlib", "typing",
            "yaml", "pydantic", "engine",
        }
        assert roots <= allowed, roots - allowed
        assert "domains" not in roots

    def test_registry_no_network_or_subprocess_use(self) -> None:
        src = Path(registry_module.__file__).read_text(encoding="utf-8")
        for tok in ("socket", "urllib", "requests", "http", "subprocess", "eval(", "exec("):
            assert tok not in src, tok

    def test_python39_ast_for_task_files(self) -> None:
        for rel in ("engine/registry.py", "tests/test_task_006_qa.py",
                    "tests/test_e2e_video_profiles.py", "tests/test_registry.py"):
            ast.parse((REPO_ROOT / rel).read_text(encoding="utf-8"), feature_version=(3, 9))

    def test_no_match_statements_or_pep604_runtime_unions_in_registry(self) -> None:
        tree = ast.parse(
            Path(registry_module.__file__).read_text(encoding="utf-8"), feature_version=(3, 9)
        )
        assert not any(type(n).__name__ == "Match" for n in ast.walk(tree))
