"""Unit tests for offline YAML profile loading and ProfileRegistry in engine.registry."""

from __future__ import annotations

import hashlib
import os
import stat
import traceback
from pathlib import Path
from typing import Dict

import pytest

from engine.registry import (
    DuplicateProfileError,
    ProfileLoadError,
    ProfileNotFoundError,
    ProfileRegistry,
    ProfileValidationError,
    load_profile_from_bytes,
    load_profile_from_file,
)

SAMPLE_SHA256 = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"


def _make_yaml(profile_id: str = "meta.ig.stories_9x16", comment: str = "") -> bytes:
    header = f"# {comment}\n" if comment else ""
    content = (
        f"{header}"
        f'profile_id: "{profile_id}"\n'
        'domain: "video"\n'
        'version: "1.0.0"\n'
        'description: "Test profile"\n'
        "source:\n"
        '  url: "https://example.com/spec"\n'
        "  files:\n"
        '    - name: "spec.pdf"\n'
        f'      sha256: "{SAMPLE_SHA256}"\n'
        "review:\n"
        '  reviewed_by: "qa-team"\n'
        '  reviewed_on: "2026-11-15"\n'
        "  valid_months: 6\n"
        "rules:\n"
        "  video.codec:\n"
        '    equals: "h264"\n'
    )
    return content.encode("utf-8")


def _assert_no_path_leak(exc: BaseException, *forbidden_tokens: str) -> None:
    rendered_message = str(exc)
    rendered_repr = repr(exc)
    rendered_tb_only = "".join(traceback.format_exception_only(type(exc), exc))
    assert exc.__cause__ is None
    for token in forbidden_tokens:
        if not token:
            continue
        assert token not in rendered_message
        assert token not in rendered_repr
        assert token not in rendered_tb_only


class TestLoadProfileFunctions:
    def test_sha256_computed_from_exact_raw_bytes(self) -> None:
        raw_v1 = _make_yaml("meta.ig.stories_9x16", comment="rev 1")
        raw_v2 = _make_yaml("meta.ig.stories_9x16", comment="rev 2")

        loaded_v1 = load_profile_from_bytes(raw_v1)
        loaded_v2 = load_profile_from_bytes(raw_v2)

        assert loaded_v1.sha256 == hashlib.sha256(raw_v1).hexdigest()
        assert loaded_v2.sha256 == hashlib.sha256(raw_v2).hexdigest()
        assert loaded_v1.sha256 != loaded_v2.sha256
        assert loaded_v1.profile == loaded_v2.profile

    def test_load_profile_from_file_matches_raw_bytes_digest(self, tmp_path: Path) -> None:
        raw = _make_yaml("xr.es.tvc_hd") + b"\n# trailing comment\n"
        profile_file = tmp_path / "tvc_hd.yaml"
        profile_file.write_bytes(raw)

        loaded = load_profile_from_file(profile_file)
        assert loaded.profile.profile_id == "xr.es.tvc_hd"
        assert loaded.sha256 == hashlib.sha256(raw).hexdigest()

    @pytest.mark.parametrize(
        "bad_bytes,expected_exc",
        [
            (b"", ProfileValidationError),
            (b"# comment only\n", ProfileValidationError),
            (b"null\n", ProfileValidationError),
            (b"- item1\n- item2\n", ProfileValidationError),
            (b'"just a string"\n', ProfileValidationError),
            (b"profile_id: [unclosed\n", ProfileLoadError),
            (b"\xff\xfe\xfa", ProfileLoadError),
        ],
    )
    def test_load_profile_from_bytes_fail_closed_on_malformed_inputs(
        self, bad_bytes: bytes, expected_exc: type[ProfileLoadError]
    ) -> None:
        with pytest.raises(expected_exc):
            load_profile_from_bytes(bad_bytes)

    def test_load_profile_from_bytes_rejects_nan_and_inf_in_yaml(self) -> None:
        yaml_with_nan = (
            _make_yaml("custom.nan_test")
            + b"  audio.loudness:\n    min: .nan\n"
        )
        yaml_with_inf = (
            _make_yaml("custom.inf_test")
            + b"  audio.loudness:\n    max: .inf\n"
        )
        with pytest.raises(ProfileValidationError):
            load_profile_from_bytes(yaml_with_nan)
        with pytest.raises(ProfileValidationError):
            load_profile_from_bytes(yaml_with_inf)


class TestProfileRegistry:
    def test_loads_profiles_recursively_in_deterministic_sorted_order(
        self, tmp_path: Path
    ) -> None:
        profiles_dir = tmp_path / "profiles"
        video_dir = profiles_dir / "video"
        nested_dir = video_dir / "eu"
        custom_dir = tmp_path / "external_custom"
        nested_dir.mkdir(parents=True)
        custom_dir.mkdir(parents=True)

        (nested_dir / "z_profile.yaml").write_bytes(_make_yaml("xr.es.tvc_hd"))
        (video_dir / "a_profile.yml").write_bytes(_make_yaml("meta.ig.stories_9x16"))
        (custom_dir / "c_profile.yaml").write_bytes(_make_yaml("custom.agency_spot"))
        (video_dir / "notes.txt").write_text("ignored non-yaml file", encoding="utf-8")

        registry = ProfileRegistry([profiles_dir, custom_dir])
        assert len(registry) == 3
        assert registry.list_ids() == [
            "custom.agency_spot",
            "meta.ig.stories_9x16",
            "xr.es.tvc_hd",
        ]
        assert registry.contains("xr.es.tvc_hd") is True
        assert "meta.ig.stories_9x16" in registry
        assert registry.contains("unknown.id") is False
        assert "unknown.id" not in registry

        loaded = registry.get("custom.agency_spot")
        assert loaded.profile.profile_id == "custom.agency_spot"

    def test_overlapping_directories_deduplicate_resolved_file_paths(
        self, tmp_path: Path
    ) -> None:
        profiles_dir = tmp_path / "profiles"
        video_dir = profiles_dir / "video"
        custom_dir = profiles_dir / "custom"
        video_dir.mkdir(parents=True)
        custom_dir.mkdir(parents=True)

        (video_dir / "stories.yaml").write_bytes(_make_yaml("meta.ig.stories_9x16"))
        (custom_dir / "local.yaml").write_bytes(_make_yaml("custom.local_v1"))

        # Passing both parent profiles/ and nested profiles/custom/ (in either order)
        # must NOT reload the same physical file twice or raise DuplicateProfileError.
        reg_forward = ProfileRegistry([profiles_dir, custom_dir])
        reg_reverse = ProfileRegistry([custom_dir, profiles_dir])

        assert reg_forward.list_ids() == ["custom.local_v1", "meta.ig.stories_9x16"]
        assert reg_reverse.list_ids() == ["custom.local_v1", "meta.ig.stories_9x16"]

    def test_two_distinct_files_with_same_profile_id_raise_duplicate_error(
        self, tmp_path: Path
    ) -> None:
        profiles_dir = tmp_path / "profiles"
        video_dir = profiles_dir / "video"
        custom_dir = profiles_dir / "custom"
        video_dir.mkdir(parents=True)
        custom_dir.mkdir(parents=True)

        same_payload = _make_yaml("xr.es.tvc_hd")
        (video_dir / "canonical.yaml").write_bytes(same_payload)
        (custom_dir / "shadow_copy.yaml").write_bytes(same_payload)

        with pytest.raises(DuplicateProfileError):
            ProfileRegistry([profiles_dir, custom_dir])

        # Even when scanning only the parent directory recursively, distinct files collide:
        with pytest.raises(DuplicateProfileError):
            ProfileRegistry([profiles_dir])

    def test_unknown_profile_raises_not_found_error(self, tmp_path: Path) -> None:
        empty_dir = tmp_path / "profiles"
        empty_dir.mkdir()
        registry = ProfileRegistry([empty_dir])

        with pytest.raises(ProfileNotFoundError) as exc_info:
            registry.get("missing.secret_profile")
        _assert_no_path_leak(exc_info.value, str(tmp_path), "missing.secret_profile")

    def test_error_privacy_never_leaks_paths_or_filenames(self, tmp_path: Path) -> None:
        secret_dir = tmp_path / "confidential_client_dir"
        secret_dir.mkdir()
        forbidden = (
            str(tmp_path),
            tmp_path.name,
            str(secret_dir),
            "confidential_client_dir",
            "secret_name.yaml",
            "secret_dup_a.yaml",
            "secret_dup_b.yaml",
            "nonexistent_secret_dir",
        )

        # 1. Missing file in load_profile_from_file
        missing_file = secret_dir / "secret_name.yaml"
        with pytest.raises(ProfileLoadError) as exc_missing:
            load_profile_from_file(missing_file)
        _assert_no_path_leak(exc_missing.value, *forbidden)

        # 2. Missing directory in ProfileRegistry
        with pytest.raises(ProfileLoadError) as exc_missing_dir:
            ProfileRegistry([tmp_path / "nonexistent_secret_dir"])
        _assert_no_path_leak(exc_missing_dir.value, *forbidden)

        # 3. Invalid YAML syntax in file and registry
        secret_file = secret_dir / "secret_name.yaml"
        secret_file.write_bytes(b"rules: [broken_yaml\n")
        with pytest.raises(ProfileLoadError) as exc_yaml_file:
            load_profile_from_file(secret_file)
        _assert_no_path_leak(exc_yaml_file.value, *forbidden)

        with pytest.raises(ProfileLoadError) as exc_yaml_reg:
            ProfileRegistry([secret_dir])
        _assert_no_path_leak(exc_yaml_reg.value, *forbidden)

        # 4. Schema validation failure in file and registry
        secret_file.write_bytes(
            b'profile_id: "xr.es.tvc_hd"\n'
            b'domain: "video"\n'
            b'unexpected_secret_field: "secret_name.yaml"\n'
        )
        with pytest.raises(ProfileValidationError) as exc_val_file:
            load_profile_from_file(secret_file)
        _assert_no_path_leak(exc_val_file.value, *forbidden)

        with pytest.raises(ProfileValidationError) as exc_val_reg:
            ProfileRegistry([secret_dir])
        _assert_no_path_leak(exc_val_reg.value, *forbidden)

        # 5. Duplicate profile_id in ProfileRegistry
        secret_file.unlink()
        (secret_dir / "secret_dup_a.yaml").write_bytes(_make_yaml("xr.es.tvc_hd"))
        (secret_dir / "secret_dup_b.yaml").write_bytes(_make_yaml("xr.es.tvc_hd"))
        with pytest.raises(DuplicateProfileError) as exc_dup:
            ProfileRegistry([secret_dir])
        _assert_no_path_leak(exc_dup.value, *forbidden)


class TestQaRegressionsD1ToD4:
    @pytest.mark.parametrize("bad_date", [b"2026-13-45", b"2026-02-30"])
    def test_d1_unquoted_invalid_yaml_date_raises_profile_load_error(
        self, bad_date: bytes
    ) -> None:
        raw = _make_yaml("xr.es.tvc_hd").replace(b'"2026-11-15"', bad_date)
        with pytest.raises(ProfileLoadError) as exc_info:
            load_profile_from_bytes(raw)
        assert exc_info.value.__cause__ is None
        assert exc_info.value.__context__ is None

    def test_d2_deeply_nested_yaml_raises_profile_load_error(self) -> None:
        for payload in (
            b"[" * 50000 + b"]" * 50000,
            b"a: " + b"{a: " * 25000 + b"1" + b"}" * 25000,
        ):
            with pytest.raises(ProfileLoadError) as exc_info:
                load_profile_from_bytes(payload)
            assert exc_info.value.__cause__ is None
            assert exc_info.value.__context__ is None

    @pytest.mark.skipif(
        os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
        reason="POSIX non-root chmod test",
    )
    def test_d3_walk_error_does_not_chain_oserror_in_context_or_cause(
        self, tmp_path: Path
    ) -> None:
        root = tmp_path / "secret_root"
        blocked = root / "blocked_subdir"
        blocked.mkdir(parents=True)
        blocked.chmod(0)
        try:
            with pytest.raises(ProfileLoadError) as exc_info:
                ProfileRegistry([root])
            assert exc_info.value.__cause__ is None
            assert exc_info.value.__context__ is None
            _assert_no_path_leak(exc_info.value, str(tmp_path), "secret_root", "blocked_subdir")
        finally:
            blocked.chmod(stat.S_IRWXU)

    def test_d4_nul_byte_in_path_raises_redacted_profile_load_error(self) -> None:
        with pytest.raises(ProfileLoadError) as exc_info:
            load_profile_from_file("secret\x00name.yaml")
        assert exc_info.value.__cause__ is None
        assert exc_info.value.__context__ is None
        assert "secret" not in str(exc_info.value)

        with pytest.raises(ProfileLoadError) as reg_exc:
            ProfileRegistry(["secret\x00dir"])
        assert reg_exc.value.__cause__ is None
        assert reg_exc.value.__context__ is None
        assert "secret" not in str(reg_exc.value)


class TestYamlDuplicateAndUnhashableKeys:
    @staticmethod
    def _duplicate_key_payloads() -> Dict[str, bytes]:
        base = _make_yaml("social.vertical.1080p").decode("utf-8")
        return {
            "root_profile_id": (
                base + 'profile_id: "secret.duplicate.root_value"\n'
            ).encode("utf-8"),
            "source_nested": base.replace(
                '  url: "https://example.com/spec"\n',
                '  url: "https://example.com/spec"\n  url: "https://secret.internal/dup"\n',
            ).encode("utf-8"),
            "review_nested": base.replace(
                "  valid_months: 6\n",
                "  valid_months: 6\n  valid_months: 12\n",
            ).encode("utf-8"),
            "rules_mapping": (
                base + '  video.codec:\n    equals: "secret_codec_override"\n'
            ).encode("utf-8"),
            "rule_operators": base.replace(
                '    equals: "h264"\n',
                '    equals: "h264"\n    equals: "secret_operator_override"\n',
            ).encode("utf-8"),
            "variants_when": (
                base
                + "variants:\n"
                + "  - when:\n"
                + '      video.fps: "25/1"\n'
                + '      video.fps: "secret_fps_dup"\n'
                + "    rules:\n"
                + "      video.codec:\n"
                + '        equals: "h264"\n'
            ).encode("utf-8"),
            "variants_rules": (
                base
                + "variants:\n"
                + "  - when:\n"
                + '      video.fps: "25/1"\n'
                + "    rules:\n"
                + "      video.codec:\n"
                + '        equals: "h264"\n'
                + "      video.codec:\n"
                + '        equals: "secret_variant_rule_dup"\n'
            ).encode("utf-8"),
            "safe_zones_item": (
                base
                + "safe_zones:\n"
                + '  - name: "title_safe"\n'
                + "    top_pct: 10.0\n"
                + "    top_pct: 20.0\n"
                + "    bottom_pct: 10.0\n"
                + "    left_pct: 5.0\n"
                + "    right_pct: 5.0\n"
            ).encode("utf-8"),
            "yaml_merge_inline_dup": base.replace(
                '    equals: "h264"\n',
                '    <<: {equals: "h264", equals: "secret_merge_dup"}\n',
            ).encode("utf-8"),
            "yaml_merge_override_dup": base.replace(
                '    equals: "h264"\n',
                '    <<: {equals: "h264"}\n    equals: "secret_merge_override"\n',
            ).encode("utf-8"),
        }

    @pytest.mark.parametrize(
        "case_name",
        [
            "root_profile_id",
            "source_nested",
            "review_nested",
            "rules_mapping",
            "rule_operators",
            "variants_when",
            "variants_rules",
            "safe_zones_item",
            "yaml_merge_inline_dup",
            "yaml_merge_override_dup",
        ],
    )
    def test_duplicate_keys_rejected_across_bytes_file_and_registry(
        self,
        tmp_path: Path,
        case_name: str,
    ) -> None:
        payload = self._duplicate_key_payloads()[case_name]
        secret_dir = tmp_path / "secret_dup_client_dir"
        secret_dir.mkdir(parents=True, exist_ok=True)
        secret_file = secret_dir / "secret_dup_profile.yaml"
        secret_file.write_bytes(payload)

        forbidden = (
            str(tmp_path),
            tmp_path.name,
            str(secret_dir),
            "secret_dup_client_dir",
            "secret_dup_profile.yaml",
            "secret_dup_profile",
            "secret.duplicate.root_value",
            "secret.internal",
            "secret_codec_override",
            "secret_operator_override",
            "secret_fps_dup",
            "secret_variant_rule_dup",
            "secret_merge_dup",
            "secret_merge_override",
        )

        with pytest.raises(ProfileLoadError) as exc_bytes:
            load_profile_from_bytes(payload)
        assert exc_bytes.value.__cause__ is None
        assert exc_bytes.value.__context__ is None
        _assert_no_path_leak(exc_bytes.value, *forbidden)

        with pytest.raises(ProfileLoadError) as exc_file:
            load_profile_from_file(secret_file)
        assert exc_file.value.__cause__ is None
        assert exc_file.value.__context__ is None
        _assert_no_path_leak(exc_file.value, *forbidden)

        with pytest.raises(ProfileLoadError) as exc_reg:
            ProfileRegistry([secret_dir])
        assert exc_reg.value.__cause__ is None
        assert exc_reg.value.__context__ is None
        _assert_no_path_leak(exc_reg.value, *forbidden)

    @pytest.mark.parametrize(
        "unhashable_yaml",
        [
            b'[secret_key_a, secret_key_b]: "value"\n',
            b'{secret_map_key: 1}: "value"\n',
            b'rules:\n  ? [secret_nested_list_key]\n  : {equals: "h264"}\n',
            b'rules:\n  ? !!set {secret_set_key: null}\n  : {equals: "h264"}\n',
        ],
    )
    def test_unhashable_yaml_keys_raise_clean_redacted_profile_load_error(
        self,
        tmp_path: Path,
        unhashable_yaml: bytes,
    ) -> None:
        secret_dir = tmp_path / "secret_unhashable_dir"
        secret_dir.mkdir(parents=True, exist_ok=True)
        secret_file = secret_dir / "secret_unhashable.yaml"
        secret_file.write_bytes(unhashable_yaml)

        forbidden = (
            str(tmp_path),
            tmp_path.name,
            "secret_unhashable_dir",
            "secret_unhashable.yaml",
            "secret_key_a",
            "secret_key_b",
            "secret_map_key",
            "secret_nested_list_key",
            "secret_set_key",
        )

        with pytest.raises(ProfileLoadError) as exc_bytes:
            load_profile_from_bytes(unhashable_yaml)
        assert exc_bytes.value.__cause__ is None
        assert exc_bytes.value.__context__ is None
        _assert_no_path_leak(exc_bytes.value, *forbidden)

        with pytest.raises(ProfileLoadError) as exc_file:
            load_profile_from_file(secret_file)
        assert exc_file.value.__cause__ is None
        assert exc_file.value.__context__ is None
        _assert_no_path_leak(exc_file.value, *forbidden)

        with pytest.raises(ProfileLoadError) as exc_reg:
            ProfileRegistry([secret_dir])
        assert exc_reg.value.__cause__ is None
        assert exc_reg.value.__context__ is None
        _assert_no_path_leak(exc_reg.value, *forbidden)

