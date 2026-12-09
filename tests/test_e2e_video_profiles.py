"""End-to-end offline integration tests for production video YAML profiles (TASK-006)."""

from __future__ import annotations

import hashlib
import json
import socket
from datetime import date
from pathlib import Path
from typing import Any, Dict, Iterable

import pytest

from domains.video.extractor import VideoExtractor
from engine.registry import ProfileRegistry
from engine.runner import QAEngine
from engine.schema import (
    CheckResult,
    CheckSource,
    CheckStatus,
    Domain,
    Flag,
    OrderContext,
    RuntimeSpecContext,
    Verdict,
    VerdictStatus,
)
from tests.fixtures.video_factory import (
    DEFAULT_SENSITIVE_METADATA,
    create_corrupt_video_file,
    create_video_file,
    create_video_with_sensitive_metadata,
)

REPO_ROOT: Path = Path(__file__).resolve().parents[1]
PROFILES_ROOT: Path = REPO_ROOT / "profiles"

SOCIAL_PROFILE_ID = "social.vertical.1080p"
BROADCAST_PROFILE_ID = "broadcast.hd.1080p25"
DIGITAL_OLV_PROFILE_ID = "digital.olv.16x9"
SOCIAL_SQUARE_PROFILE_ID = "social.square.1x1"
SOCIAL_PORTRAIT_PROFILE_ID = "social.portrait.4x5"

VALID_EVAL_DATE = date(2026, 12, 15)
BOUNDARY_VALID_DATE = date(2027, 6, 1)
EXPIRED_EVAL_DATE = date(2027, 6, 2)

# ffmpeg lavfi sine generates mono -18.06 dBFS; stereo upmix (-ac 2) adds -3.01 dB,
# so 0.0 dB volume yields ~-21.1 LUFS:
#   +7.1 dB -> -14.0 LUFS (social target -14.0 +/- 1.0 LUFS)
#   +5.8 dB -> -15.3 LUFS (social margin band: 1.0 < diff=1.3 <= 1.5)
#   -1.9 dB -> -22.9 / -23.0 LUFS (broadcast target -23.0 +/- 0.5 LUFS)
#   -2.5 dB -> -23.6 LUFS (broadcast margin band: 0.5 < diff=0.6 <= 0.7)
SOCIAL_PASS_VOLUME_DB = 7.1
SOCIAL_MARGIN_VOLUME_DB = 5.8
BROADCAST_PASS_VOLUME_DB = -1.9
BROADCAST_MARGIN_VOLUME_DB = -2.5
QUIET_FAIL_VOLUME_DB = -20.0


@pytest.fixture(autouse=True)
def _block_all_network_sockets(monkeypatch: pytest.MonkeyPatch) -> None:
    """Enforce the 100% offline invariant across the entire E2E stack."""

    def _forbidden(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("Offline invariant violated: network socket access is forbidden.")

    monkeypatch.setattr(socket, "socket", _forbidden)
    monkeypatch.setattr(socket, "create_connection", _forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", _forbidden)


@pytest.fixture
def production_registry() -> ProfileRegistry:
    return ProfileRegistry([PROFILES_ROOT])


@pytest.fixture
def qa_engine(production_registry: ProfileRegistry) -> QAEngine:
    return QAEngine(
        registry=production_registry,
        extractors={Domain.VIDEO: VideoExtractor()},
    )


def _checks_by_id(verdict: Verdict) -> Dict[str, CheckResult]:
    return {check.rule_id: check for check in verdict.checks}


def _assert_no_tokens_in_json(payload_obj: Any, forbidden_tokens: Iterable[str]) -> None:
    serialized = json.dumps(payload_obj, ensure_ascii=False, sort_keys=True)
    for token in forbidden_tokens:
        assert token, "Forbidden token test fixture must not be empty."
        assert token not in serialized, f"Leaked forbidden token {token!r} in JSON output."


class TestProductionVideoProfilesRegistry:
    def test_loads_canonical_video_profiles_with_exact_sha256_and_structure(
        self,
        production_registry: ProfileRegistry,
    ) -> None:
        assert production_registry.list_ids() == [
            BROADCAST_PROFILE_ID,
            DIGITAL_OLV_PROFILE_ID,
            SOCIAL_PORTRAIT_PROFILE_ID,
            SOCIAL_SQUARE_PROFILE_ID,
            SOCIAL_PROFILE_ID,
        ]

        expected_files = {
            BROADCAST_PROFILE_ID: PROFILES_ROOT / "video" / "broadcast_16x9_1080p25.yaml",
            DIGITAL_OLV_PROFILE_ID: PROFILES_ROOT / "video" / "digital_olv_16x9.yaml",
            SOCIAL_PORTRAIT_PROFILE_ID: PROFILES_ROOT / "video" / "social_portrait_4x5.yaml",
            SOCIAL_SQUARE_PROFILE_ID: PROFILES_ROOT / "video" / "social_square_1x1.yaml",
            SOCIAL_PROFILE_ID: PROFILES_ROOT / "video" / "social_9x16_1080p.yaml",
        }
        for profile_id, yaml_file in expected_files.items():
            loaded = production_registry.get(profile_id)
            assert len(loaded.sha256) == 64
            assert loaded.sha256 == hashlib.sha256(yaml_file.read_bytes()).hexdigest()
            assert loaded.profile.domain == Domain.VIDEO

        social_loaded = production_registry.get(SOCIAL_PROFILE_ID)
        broadcast_loaded = production_registry.get(BROADCAST_PROFILE_ID)
        olv_loaded = production_registry.get(DIGITAL_OLV_PROFILE_ID)
        square_loaded = production_registry.get(SOCIAL_SQUARE_PROFILE_ID)
        portrait_loaded = production_registry.get(SOCIAL_PORTRAIT_PROFILE_ID)

        assert len(social_loaded.profile.variants) == 2
        assert social_loaded.profile.rules["video.resolution"].allowed == [
            "1080x1920",
            "1440x2560",
            "720x1280",
        ]
        assert {z.kind for z in social_loaded.profile.safe_zones} == {"margin", "rect"}

        assert broadcast_loaded.profile.variants == []
        assert broadcast_loaded.profile.rules["container.format"].allowed == [
            "mov,mp4,m4a,3gp,3g2,mj2",
            "mxf",
        ]
        assert broadcast_loaded.profile.rules["video.codec"].allowed == [
            "h264",
            "prores",
            "mpeg2video",
        ]
        assert broadcast_loaded.profile.rules["audio.codec"].allowed == [
            "aac",
            "pcm_s16le",
            "pcm_s24le",
        ]
        assert [z.kind for z in broadcast_loaded.profile.safe_zones] == [
            "margin",
            "margin",
        ]

        assert olv_loaded.profile.variants == []
        assert olv_loaded.profile.safe_zones == []
        assert olv_loaded.profile.rules["video.resolution"].allowed == [
            "1920x1080",
            "1280x720",
        ]
        assert olv_loaded.profile.rules["audio.loudness.integrated"].tol == 1.5

        assert square_loaded.profile.variants == []
        assert [z.kind for z in square_loaded.profile.safe_zones] == ["margin"]
        assert square_loaded.profile.rules["video.resolution"].allowed == [
            "1080x1080",
            "1440x1440",
        ]

        assert portrait_loaded.profile.variants == []
        assert {z.kind for z in portrait_loaded.profile.safe_zones} == {"margin", "rect"}
        assert portrait_loaded.profile.rules["video.resolution"].allowed == [
            "1080x1350",
            "1440x1800",
        ]


class TestE2EVideoPassAndVariants:
    def test_social_vertical_pass_with_25fps_variant_and_verified_spec(
        self,
        tmp_path: Path,
        qa_engine: QAEngine,
        production_registry: ProfileRegistry,
    ) -> None:
        asset = create_video_file(
            tmp_path,
            "social_25.mp4",
            container="mp4",
            width=1080,
            height=1920,
            fps="25/1",
            duration_s=1.0,
            audio_volume_db=SOCIAL_PASS_VOLUME_DB,
        )
        social_profile = production_registry.get(SOCIAL_PROFILE_ID).profile

        # Without RuntimeSpecContext -> SPEC_HASH_UNVERIFIED is informational, still PASS.
        verdict = qa_engine.evaluate_file(
            asset,
            SOCIAL_PROFILE_ID,
            evaluation_date=VALID_EVAL_DATE,
            order_context=OrderContext(values={"video.duration_s": 1.0}),
        )
        assert verdict.verdict == VerdictStatus.PASS
        assert verdict.flags == [Flag.SPEC_HASH_UNVERIFIED]
        assert verdict.profile_id == SOCIAL_PROFILE_ID

        checks = _checks_by_id(verdict)
        assert all(c.status == CheckStatus.PASS for c in checks.values())
        assert checks["video.duration_s"].source == CheckSource.ORDER
        assert checks["video.duration_s"].required == {"target": 1.0, "tol_frames": 2}

        # With matching RuntimeSpecContext -> zero flags and PASS.
        verified_verdict = qa_engine.evaluate_file(
            asset,
            SOCIAL_PROFILE_ID,
            evaluation_date=VALID_EVAL_DATE,
            order_context=OrderContext(values={"video.duration_s": 1.0}),
            runtime_spec_context=RuntimeSpecContext(observed_url=social_profile.source.url),
        )
        assert verified_verdict.verdict == VerdictStatus.PASS
        assert verified_verdict.flags == []

    def test_social_vertical_pass_with_2997_ntsc_variant_and_30fps_base_rule(
        self,
        tmp_path: Path,
        qa_engine: QAEngine,
    ) -> None:
        ntsc_asset = create_video_file(
            tmp_path,
            "social_2997.mp4",
            container="mp4",
            width=1080,
            height=1920,
            fps="30000/1001",
            duration_s=1.0,
            audio_volume_db=SOCIAL_PASS_VOLUME_DB,
        )
        ntsc_verdict = qa_engine.evaluate_file(
            ntsc_asset,
            SOCIAL_PROFILE_ID,
            evaluation_date=VALID_EVAL_DATE,
            order_context=OrderContext(values={"video.duration_s": 1.0}),
        )
        assert ntsc_verdict.verdict == VerdictStatus.PASS
        ntsc_checks = _checks_by_id(ntsc_verdict)
        assert ntsc_checks["video.fps"].measured == "30000/1001"
        assert ntsc_checks["video.duration_s"].status == CheckStatus.PASS
        assert ntsc_checks["video.duration_s"].required == {
            "target": 1.0,
            "tol_frames": 3,
        }

        fps30_asset = create_video_file(
            tmp_path,
            "social_30.mp4",
            container="mp4",
            width=1080,
            height=1920,
            fps="30/1",
            duration_s=1.0,
            audio_volume_db=SOCIAL_PASS_VOLUME_DB,
        )
        fps30_verdict = qa_engine.evaluate_file(
            fps30_asset,
            SOCIAL_PROFILE_ID,
            evaluation_date=VALID_EVAL_DATE,
            order_context=OrderContext(values={"video.duration_s": 1.0}),
        )
        assert fps30_verdict.verdict == VerdictStatus.PASS
        fps30_checks = _checks_by_id(fps30_verdict)
        assert fps30_checks["video.duration_s"].required == {
            "target": 1.0,
            "tol_frames": 1,
        }

    def test_broadcast_hd_pass_for_h264_mp4_and_prores_mov(
        self,
        tmp_path: Path,
        qa_engine: QAEngine,
    ) -> None:
        mp4_asset = create_video_file(
            tmp_path,
            "broadcast_h264.mp4",
            container="mp4",
            width=1920,
            height=1080,
            fps="25/1",
            duration_s=1.0,
            audio_volume_db=BROADCAST_PASS_VOLUME_DB,
        )
        mp4_verdict = qa_engine.evaluate_file(
            mp4_asset,
            BROADCAST_PROFILE_ID,
            evaluation_date=BOUNDARY_VALID_DATE,
            order_context=OrderContext(values={"video.duration_s": 1.0}),
        )
        assert mp4_verdict.verdict == VerdictStatus.PASS
        assert all(c.status == CheckStatus.PASS for c in mp4_verdict.checks)

        mov_prores_asset = create_video_file(
            tmp_path,
            "broadcast_prores.mov",
            container="mov",
            width=1920,
            height=1080,
            fps="25/1",
            duration_s=0.4,
            video_codec="prores_ks",
            pix_fmt="yuv422p10le",
            audio_codec="pcm_s16le",
            audio_volume_db=BROADCAST_PASS_VOLUME_DB,
        )
        mov_verdict = qa_engine.evaluate_file(
            mov_prores_asset,
            BROADCAST_PROFILE_ID,
            evaluation_date=VALID_EVAL_DATE,
            order_context=OrderContext(values={"video.duration_s": 0.4}),
        )
        assert mov_verdict.verdict == VerdictStatus.PASS
        mov_checks = _checks_by_id(mov_verdict)
        assert mov_checks["video.codec"].measured == "prores"
        assert mov_checks["video.codec"].status == CheckStatus.PASS
        assert mov_checks["audio.codec"].measured == "pcm_s16le"
        assert mov_checks["audio.codec"].status == CheckStatus.PASS

        mov_pcm24_asset = create_video_file(
            tmp_path,
            "broadcast_prores_pcm24.mov",
            container="mov",
            width=1920,
            height=1080,
            fps="25/1",
            duration_s=0.4,
            video_codec="prores_ks",
            pix_fmt="yuv422p10le",
            audio_codec="pcm_s24le",
            audio_volume_db=BROADCAST_PASS_VOLUME_DB,
        )
        mov_pcm24_verdict = qa_engine.evaluate_file(
            mov_pcm24_asset,
            BROADCAST_PROFILE_ID,
            evaluation_date=VALID_EVAL_DATE,
            order_context=OrderContext(values={"video.duration_s": 0.4}),
        )
        assert mov_pcm24_verdict.verdict == VerdictStatus.PASS
        assert _checks_by_id(mov_pcm24_verdict)["audio.codec"].measured == "pcm_s24le"

    def test_social_vertical_pass_for_1440x2560_and_720x1280_resolutions(
        self,
        tmp_path: Path,
        qa_engine: QAEngine,
    ) -> None:
        qhd_asset = create_video_file(
            tmp_path,
            "social_1440x2560.mp4",
            container="mp4",
            width=1440,
            height=2560,
            fps="25/1",
            duration_s=0.5,
            audio_volume_db=SOCIAL_PASS_VOLUME_DB,
        )
        qhd_verdict = qa_engine.evaluate_file(
            qhd_asset,
            SOCIAL_PROFILE_ID,
            evaluation_date=VALID_EVAL_DATE,
            order_context=OrderContext(values={"video.duration_s": 0.5}),
        )
        assert qhd_verdict.verdict == VerdictStatus.PASS
        qhd_checks = _checks_by_id(qhd_verdict)
        assert qhd_checks["video.resolution"].measured == "1440x2560"
        assert qhd_checks["video.aspect_ratio"].measured == "9:16"
        assert all(c.status == CheckStatus.PASS for c in qhd_checks.values())

        hd_asset = create_video_file(
            tmp_path,
            "social_720x1280.mp4",
            container="mp4",
            width=720,
            height=1280,
            fps="30/1",
            duration_s=0.5,
            audio_volume_db=SOCIAL_PASS_VOLUME_DB,
        )
        hd_verdict = qa_engine.evaluate_file(
            hd_asset,
            SOCIAL_PROFILE_ID,
            evaluation_date=VALID_EVAL_DATE,
            order_context=OrderContext(values={"video.duration_s": 0.5}),
        )
        assert hd_verdict.verdict == VerdictStatus.PASS
        assert _checks_by_id(hd_verdict)["video.resolution"].measured == "720x1280"

    def test_digital_olv_16x9_pass_and_fail_e2e(
        self,
        tmp_path: Path,
        qa_engine: QAEngine,
    ) -> None:
        olv_1080p_24 = create_video_file(
            tmp_path,
            "olv_1080p_24.mp4",
            container="mp4",
            width=1920,
            height=1080,
            fps="24/1",
            duration_s=0.5,
            audio_volume_db=SOCIAL_PASS_VOLUME_DB,
        )
        verdict_1080 = qa_engine.evaluate_file(
            olv_1080p_24,
            DIGITAL_OLV_PROFILE_ID,
            evaluation_date=VALID_EVAL_DATE,
            order_context=OrderContext(values={"video.duration_s": 0.5}),
        )
        assert verdict_1080.verdict == VerdictStatus.PASS
        checks_1080 = _checks_by_id(verdict_1080)
        assert checks_1080["video.fps"].measured == "24/1"
        assert checks_1080["video.aspect_ratio"].measured == "16:9"
        assert all(c.status == CheckStatus.PASS for c in checks_1080.values())

        # -15.3 LUFS is within OLV +/- 1.5 LUFS tolerance (unlike social +/- 1.0 LUFS).
        olv_720p_wider_lufs = create_video_file(
            tmp_path,
            "olv_720p_25.mp4",
            container="mp4",
            width=1280,
            height=720,
            fps="25/1",
            duration_s=0.5,
            audio_volume_db=SOCIAL_MARGIN_VOLUME_DB,
        )
        verdict_720 = qa_engine.evaluate_file(
            olv_720p_wider_lufs,
            DIGITAL_OLV_PROFILE_ID,
            evaluation_date=VALID_EVAL_DATE,
            order_context=OrderContext(values={"video.duration_s": 0.5}),
        )
        assert verdict_720.verdict == VerdictStatus.PASS
        assert _checks_by_id(verdict_720)["video.resolution"].measured == "1280x720"
        assert (
            _checks_by_id(verdict_720)["audio.loudness.integrated"].status
            == CheckStatus.PASS
        )

        # Wrong resolution/aspect ratio fails digital.olv.16x9.
        wrong_aspect = create_video_file(
            tmp_path,
            "olv_wrong_1x1.mp4",
            container="mp4",
            width=1080,
            height=1080,
            fps="25/1",
            duration_s=0.5,
            audio_volume_db=SOCIAL_PASS_VOLUME_DB,
        )
        fail_verdict = qa_engine.evaluate_file(
            wrong_aspect,
            DIGITAL_OLV_PROFILE_ID,
            evaluation_date=VALID_EVAL_DATE,
            order_context=OrderContext(values={"video.duration_s": 0.5}),
        )
        assert fail_verdict.verdict == VerdictStatus.FAIL
        assert _checks_by_id(fail_verdict)["video.aspect_ratio"].status == CheckStatus.FAIL

    def test_social_square_1x1_pass_and_fail_e2e(
        self,
        tmp_path: Path,
        qa_engine: QAEngine,
    ) -> None:
        sq_1080 = create_video_file(
            tmp_path,
            "square_1080.mp4",
            container="mp4",
            width=1080,
            height=1080,
            fps="25/1",
            duration_s=0.5,
            audio_volume_db=SOCIAL_PASS_VOLUME_DB,
        )
        verdict_1080 = qa_engine.evaluate_file(
            sq_1080,
            SOCIAL_SQUARE_PROFILE_ID,
            evaluation_date=VALID_EVAL_DATE,
            order_context=OrderContext(values={"video.duration_s": 0.5}),
        )
        assert verdict_1080.verdict == VerdictStatus.PASS
        checks_1080 = _checks_by_id(verdict_1080)
        assert checks_1080["video.resolution"].measured == "1080x1080"
        assert checks_1080["video.aspect_ratio"].measured == "1:1"
        assert all(c.status == CheckStatus.PASS for c in checks_1080.values())

        sq_1440 = create_video_file(
            tmp_path,
            "square_1440.mp4",
            container="mp4",
            width=1440,
            height=1440,
            fps="30/1",
            duration_s=0.5,
            audio_volume_db=SOCIAL_PASS_VOLUME_DB,
        )
        verdict_1440 = qa_engine.evaluate_file(
            sq_1440,
            SOCIAL_SQUARE_PROFILE_ID,
            evaluation_date=VALID_EVAL_DATE,
            order_context=OrderContext(values={"video.duration_s": 0.5}),
        )
        assert verdict_1440.verdict == VerdictStatus.PASS
        assert _checks_by_id(verdict_1440)["video.resolution"].measured == "1440x1440"

        # Non-allowed 1:1 resolution (e.g. 720x720) fails resolution check even with 1:1 aspect ratio.
        sq_720 = create_video_file(
            tmp_path,
            "square_720.mp4",
            container="mp4",
            width=720,
            height=720,
            fps="25/1",
            duration_s=0.5,
            audio_volume_db=SOCIAL_PASS_VOLUME_DB,
        )
        fail_verdict = qa_engine.evaluate_file(
            sq_720,
            SOCIAL_SQUARE_PROFILE_ID,
            evaluation_date=VALID_EVAL_DATE,
            order_context=OrderContext(values={"video.duration_s": 0.5}),
        )
        assert fail_verdict.verdict == VerdictStatus.FAIL
        assert _checks_by_id(fail_verdict)["video.aspect_ratio"].status == CheckStatus.PASS
        assert _checks_by_id(fail_verdict)["video.resolution"].status == CheckStatus.FAIL

    def test_social_portrait_4x5_pass_not_specified_and_fail_e2e(
        self,
        tmp_path: Path,
        qa_engine: QAEngine,
    ) -> None:
        p_1080x1350 = create_video_file(
            tmp_path,
            "portrait_1080x1350.mp4",
            container="mp4",
            width=1080,
            height=1350,
            fps="25/1",
            duration_s=0.5,
            audio_volume_db=SOCIAL_PASS_VOLUME_DB,
        )
        verdict_1080 = qa_engine.evaluate_file(
            p_1080x1350,
            SOCIAL_PORTRAIT_PROFILE_ID,
            evaluation_date=VALID_EVAL_DATE,
            order_context=OrderContext(values={"video.duration_s": 0.5}),
        )
        assert verdict_1080.verdict == VerdictStatus.PASS
        checks_1080 = _checks_by_id(verdict_1080)
        assert checks_1080["video.resolution"].measured == "1080x1350"
        assert checks_1080["video.aspect_ratio"].measured == "4:5"
        assert all(c.status == CheckStatus.PASS for c in checks_1080.values())

        p_1440x1800 = create_video_file(
            tmp_path,
            "portrait_1440x1800.mp4",
            container="mp4",
            width=1440,
            height=1800,
            fps="30000/1001",
            duration_s=0.5,
            audio_volume_db=SOCIAL_PASS_VOLUME_DB,
        )
        verdict_no_order = qa_engine.evaluate_file(
            p_1440x1800,
            SOCIAL_PORTRAIT_PROFILE_ID,
            evaluation_date=VALID_EVAL_DATE,
            order_context=OrderContext(),
        )
        assert verdict_no_order.verdict == VerdictStatus.PASS
        checks_1440 = _checks_by_id(verdict_no_order)
        assert checks_1440["video.resolution"].measured == "1440x1800"
        assert checks_1440["video.duration_s"].status == CheckStatus.NOT_SPECIFIED

        # Vertical 9:16 asset evaluated against 4:5 profile yields FAIL.
        wrong_9x16 = create_video_file(
            tmp_path,
            "portrait_wrong_9x16.mp4",
            container="mp4",
            width=1080,
            height=1920,
            fps="25/1",
            duration_s=0.5,
            audio_volume_db=SOCIAL_PASS_VOLUME_DB,
        )
        fail_verdict = qa_engine.evaluate_file(
            wrong_9x16,
            SOCIAL_PORTRAIT_PROFILE_ID,
            evaluation_date=VALID_EVAL_DATE,
            order_context=OrderContext(values={"video.duration_s": 0.5}),
        )
        assert fail_verdict.verdict == VerdictStatus.FAIL
        assert _checks_by_id(fail_verdict)["video.aspect_ratio"].status == CheckStatus.FAIL
        assert _checks_by_id(fail_verdict)["video.resolution"].status == CheckStatus.FAIL


class TestE2EVideoReviewAndNotSpecified:
    def test_loudness_within_measurement_margin_yields_review_on_both_profiles(
        self,
        tmp_path: Path,
        qa_engine: QAEngine,
    ) -> None:
        social_margin_asset = create_video_file(
            tmp_path,
            "social_margin.mp4",
            container="mp4",
            width=1080,
            height=1920,
            fps="25/1",
            duration_s=1.0,
            audio_volume_db=SOCIAL_MARGIN_VOLUME_DB,
        )
        social_verdict = qa_engine.evaluate_file(
            social_margin_asset,
            SOCIAL_PROFILE_ID,
            evaluation_date=VALID_EVAL_DATE,
            order_context=OrderContext(values={"video.duration_s": 1.0}),
        )
        assert social_verdict.verdict == VerdictStatus.REVIEW
        social_loudness = _checks_by_id(social_verdict)["audio.loudness.integrated"]
        assert social_loudness.status == CheckStatus.REVIEW
        assert social_loudness.source == CheckSource.MEASUREMENT_MARGIN

        bcast_margin_asset = create_video_file(
            tmp_path,
            "bcast_margin.mp4",
            container="mp4",
            width=1920,
            height=1080,
            fps="25/1",
            duration_s=1.0,
            audio_volume_db=BROADCAST_MARGIN_VOLUME_DB,
        )
        bcast_verdict = qa_engine.evaluate_file(
            bcast_margin_asset,
            BROADCAST_PROFILE_ID,
            evaluation_date=VALID_EVAL_DATE,
            order_context=OrderContext(values={"video.duration_s": 1.0}),
        )
        assert bcast_verdict.verdict == VerdictStatus.REVIEW
        bcast_loudness = _checks_by_id(bcast_verdict)["audio.loudness.integrated"]
        assert bcast_loudness.status == CheckStatus.REVIEW
        assert bcast_loudness.source == CheckSource.MEASUREMENT_MARGIN

    def test_unparseable_order_dimensions_and_expired_profile_yield_review(
        self,
        tmp_path: Path,
        qa_engine: QAEngine,
    ) -> None:
        asset = create_video_file(
            tmp_path,
            "social_valid.mp4",
            container="mp4",
            width=1080,
            height=1920,
            fps="25/1",
            duration_s=1.0,
            audio_volume_db=SOCIAL_PASS_VOLUME_DB,
        )

        unparseable_verdict = qa_engine.evaluate_file(
            asset,
            SOCIAL_PROFILE_ID,
            evaluation_date=VALID_EVAL_DATE,
            order_context=OrderContext(dimensions_unparseable=True),
        )
        assert unparseable_verdict.verdict == VerdictStatus.REVIEW
        assert Flag.ORDER_DIMENSIONS_UNPARSEABLE in unparseable_verdict.flags
        dur_check = _checks_by_id(unparseable_verdict)["video.duration_s"]
        assert dur_check.status == CheckStatus.REVIEW
        assert dur_check.source == CheckSource.ORDER

        expired_verdict = qa_engine.evaluate_file(
            asset,
            SOCIAL_PROFILE_ID,
            evaluation_date=EXPIRED_EVAL_DATE,
            order_context=OrderContext(values={"video.duration_s": 1.0}),
        )
        assert expired_verdict.verdict == VerdictStatus.REVIEW
        assert Flag.PROFILE_EXPIRED in expired_verdict.flags

        stale_verdict = qa_engine.evaluate_file(
            asset,
            SOCIAL_PROFILE_ID,
            evaluation_date=VALID_EVAL_DATE,
            order_context=OrderContext(values={"video.duration_s": 1.0}),
            runtime_spec_context=RuntimeSpecContext(
                observed_url="https://example.com/specs/video/mismatch-v0"
            ),
        )
        assert stale_verdict.verdict == VerdictStatus.REVIEW
        assert Flag.PROFILE_STALE in stale_verdict.flags

    def test_empty_order_context_emits_not_specified_without_blocking_pass(
        self,
        tmp_path: Path,
        qa_engine: QAEngine,
    ) -> None:
        asset = create_video_file(
            tmp_path,
            "broadcast_no_order_duration.mp4",
            container="mp4",
            width=1920,
            height=1080,
            fps="25/1",
            duration_s=1.0,
            audio_volume_db=BROADCAST_PASS_VOLUME_DB,
        )
        verdict = qa_engine.evaluate_file(
            asset,
            BROADCAST_PROFILE_ID,
            evaluation_date=VALID_EVAL_DATE,
            order_context=OrderContext(),
        )
        assert verdict.verdict == VerdictStatus.PASS
        assert Flag.SPEC_HASH_UNVERIFIED in verdict.flags
        dur_check = _checks_by_id(verdict)["video.duration_s"]
        assert dur_check.status == CheckStatus.NOT_SPECIFIED
        assert dur_check.source == CheckSource.ORDER


class TestE2EVideoFailScenarios:
    def test_wrong_resolution_and_wrong_fps_yield_fail(
        self,
        tmp_path: Path,
        qa_engine: QAEngine,
    ) -> None:
        wrong_res = create_video_file(
            tmp_path,
            "wrong_res.mp4",
            container="mp4",
            width=1920,
            height=1080,
            fps="25/1",
            duration_s=1.0,
            audio_volume_db=SOCIAL_PASS_VOLUME_DB,
        )
        res_verdict = qa_engine.evaluate_file(
            wrong_res,
            SOCIAL_PROFILE_ID,
            evaluation_date=VALID_EVAL_DATE,
            order_context=OrderContext(values={"video.duration_s": 1.0}),
        )
        assert res_verdict.verdict == VerdictStatus.FAIL
        res_checks = _checks_by_id(res_verdict)
        assert res_checks["video.resolution"].status == CheckStatus.FAIL
        assert res_checks["video.aspect_ratio"].status == CheckStatus.FAIL

        wrong_fps = create_video_file(
            tmp_path,
            "wrong_fps.mp4",
            container="mp4",
            width=1920,
            height=1080,
            fps="30/1",
            duration_s=1.0,
            audio_volume_db=BROADCAST_PASS_VOLUME_DB,
        )
        fps_verdict = qa_engine.evaluate_file(
            wrong_fps,
            BROADCAST_PROFILE_ID,
            evaluation_date=VALID_EVAL_DATE,
            order_context=OrderContext(values={"video.duration_s": 1.0}),
        )
        assert fps_verdict.verdict == VerdictStatus.FAIL
        assert _checks_by_id(fps_verdict)["video.fps"].status == CheckStatus.FAIL

    def test_loudness_outside_margin_and_missing_audio_stream_yield_fail(
        self,
        tmp_path: Path,
        qa_engine: QAEngine,
    ) -> None:
        quiet_social = create_video_file(
            tmp_path,
            "quiet_social.mp4",
            container="mp4",
            width=1080,
            height=1920,
            fps="25/1",
            duration_s=1.0,
            audio_volume_db=QUIET_FAIL_VOLUME_DB,
        )
        quiet_verdict = qa_engine.evaluate_file(
            quiet_social,
            SOCIAL_PROFILE_ID,
            evaluation_date=VALID_EVAL_DATE,
            order_context=OrderContext(values={"video.duration_s": 1.0}),
        )
        assert quiet_verdict.verdict == VerdictStatus.FAIL
        loudness_check = _checks_by_id(quiet_verdict)["audio.loudness.integrated"]
        assert loudness_check.status == CheckStatus.FAIL
        assert loudness_check.source == CheckSource.SPEC

        silent_social = create_video_file(
            tmp_path,
            "no_audio_social.mp4",
            container="mp4",
            width=1080,
            height=1920,
            fps="25/1",
            duration_s=1.0,
            include_audio=False,
        )
        silent_social_verdict = qa_engine.evaluate_file(
            silent_social,
            SOCIAL_PROFILE_ID,
            evaluation_date=VALID_EVAL_DATE,
            order_context=OrderContext(values={"video.duration_s": 1.0}),
        )
        assert silent_social_verdict.verdict == VerdictStatus.FAIL
        assert (
            _checks_by_id(silent_social_verdict)["audio.present"].status
            == CheckStatus.FAIL
        )

        silent_bcast = create_video_file(
            tmp_path,
            "no_audio_bcast.mp4",
            container="mp4",
            width=1920,
            height=1080,
            fps="25/1",
            duration_s=1.0,
            include_audio=False,
        )
        silent_bcast_verdict = qa_engine.evaluate_file(
            silent_bcast,
            BROADCAST_PROFILE_ID,
            evaluation_date=VALID_EVAL_DATE,
            order_context=OrderContext(values={"video.duration_s": 1.0}),
        )
        assert silent_bcast_verdict.verdict == VerdictStatus.FAIL
        bcast_checks = _checks_by_id(silent_bcast_verdict)
        assert bcast_checks["audio.present"].status == CheckStatus.FAIL
        assert bcast_checks["audio.loudness.integrated"].status == CheckStatus.FAIL
        assert bcast_checks["audio.true_peak_db"].status == CheckStatus.FAIL


class TestE2EErrorAndZeroDataLeakage:
    @pytest.mark.parametrize("corrupt_mode", ["random_bytes", "truncated_mp4", "empty"])
    def test_corrupt_video_files_produce_error_verdict_with_zero_path_leakage(
        self,
        tmp_path: Path,
        qa_engine: QAEngine,
        corrupt_mode: str,
    ) -> None:
        secret_dir = tmp_path / "ConfidentialClientVault_2026"
        corrupt_path = create_corrupt_video_file(
            secret_dir,
            mode=corrupt_mode,
            filename=f"top_secret_master_{corrupt_mode}.mp4",
        )
        verdict = qa_engine.evaluate_file(
            corrupt_path,
            BROADCAST_PROFILE_ID,
            evaluation_date=VALID_EVAL_DATE,
            order_context=OrderContext(values={"video.duration_s": 1.0}),
        )
        assert verdict.verdict == VerdictStatus.ERROR
        assert verdict.checks == []
        assert verdict.profile_id == BROADCAST_PROFILE_ID
        assert verdict.profile_sha256 is not None

        _assert_no_tokens_in_json(
            verdict.model_dump(mode="json"),
            forbidden_tokens=(
                str(tmp_path),
                tmp_path.name,
                str(secret_dir),
                "ConfidentialClientVault_2026",
                corrupt_path.name,
                corrupt_path.stem,
                "top_secret_master",
            ),
        )

    def test_sensitive_container_metadata_and_paths_never_leak_into_factset_or_verdict(
        self,
        tmp_path: Path,
        qa_engine: QAEngine,
    ) -> None:
        secret_dir = tmp_path / "AgencyPrivateExports_Q4"
        custom_tags = {
            "author": "John Doe (Private Studio)",
            "project_file": "/Volumes/RAID_Secret/ClientX/spot_final_v12.aep",
        }
        sensitive_asset = create_video_with_sensitive_metadata(
            secret_dir,
            filename="unreleased_campaign_hero_cut.mov",
            container="mov",
            width=1920,
            height=1080,
            fps="25/1",
            duration_s=1.0,
            audio_volume_db=BROADCAST_PASS_VOLUME_DB,
            metadata=custom_tags,
        )

        extractor = VideoExtractor()
        fact_set = extractor.extract(sensitive_asset)
        verdict = qa_engine.evaluate_file(
            sensitive_asset,
            BROADCAST_PROFILE_ID,
            evaluation_date=VALID_EVAL_DATE,
            order_context=OrderContext(values={"video.duration_s": 1.0}),
        )
        assert verdict.verdict == VerdictStatus.PASS

        forbidden = [
            str(tmp_path),
            tmp_path.name,
            str(secret_dir),
            "AgencyPrivateExports_Q4",
            sensitive_asset.name,
            sensitive_asset.stem,
            "unreleased_campaign_hero_cut",
            "SecretClient",
            "Jane Editor",
            "John Doe",
            "RAID_Secret",
            "spot_final_v12",
            *DEFAULT_SENSITIVE_METADATA.values(),
            *custom_tags.values(),
        ]
        _assert_no_tokens_in_json(fact_set.model_dump(mode="json"), forbidden)
        _assert_no_tokens_in_json(verdict.model_dump(mode="json"), forbidden)
