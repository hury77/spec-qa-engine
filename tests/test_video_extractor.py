"""Unit, contract, redaction, and offline tests for domains/video (TASK-005)."""

from __future__ import annotations

import ast
import json
import math
import socket
import stat
import sys
from datetime import date
from pathlib import Path
from typing import Any, Dict, List

import pytest

import domains
import domains.video
from domains.video import (
    FORMAT_ALLOWLIST,
    STREAM_ALLOWLIST,
    LoudnessProbeError,
    LoudnessProbeTimeoutError,
    LoudnessResult,
    VideoExtractor,
    VideoExtractorConfig,
    VideoProbeError,
    VideoProbeTimeoutError,
    measure_loudness,
    probe_media,
)
from domains.video import extractor as extractor_mod
from domains.video import probe as probe_mod
from engine.registry import ProfileRegistry
from engine.runner import DomainExtractor, QAEngine
from engine.schema import CheckStatus, Domain, FactSet, VerdictStatus
from tests.fixtures.video_factory import (
    create_corrupt_video_file,
    create_video_file,
    create_video_with_sensitive_metadata,
)

PROBE_PY_PATH = Path(probe_mod.__file__).resolve()
EXTRACTOR_PY_PATH = Path(extractor_mod.__file__).resolve()
SECRET_MARKER = "SecretCampaign_2026_Confidential_Marker"


def _collect_exception_chain_text(exc: BaseException) -> str:
    """Gather all textual representations and attributes across __cause__/__context__."""
    parts: List[str] = []
    visited = set()
    cur: Any = exc
    while cur is not None and id(cur) not in visited:
        visited.add(id(cur))
        parts.append(str(cur))
        parts.append(repr(cur))
        parts.extend(repr(arg) for arg in getattr(cur, "args", ()))
        for attr in ("cmd", "filename", "filename2", "output", "stderr", "stdout"):
            val = getattr(cur, attr, None)
            if val is not None:
                parts.append(repr(val))
        cur = cur.__cause__ or cur.__context__
    return "\n".join(parts)


def _write_executable_script(path: Path, body: str) -> Path:
    path.write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


# ---------------------------------------------------------------------------
# 1. Valid MP4 and MOV extraction
# ---------------------------------------------------------------------------


class TestValidVideoExtraction:
    def test_vertical_mp4_full_fact_extraction(self, tmp_path: Path) -> None:
        video_path = create_video_file(
            tmp_path,
            "vertical_story.mp4",
            container="mp4",
            width=1080,
            height=1920,
            fps="25/1",
            duration_s=0.6,
            include_audio=True,
            audio_codec="aac",
            audio_sample_rate=48000,
            audio_channels=2,
            audio_volume_db=-14.0,
        )

        extractor = VideoExtractor()
        fact_set = extractor.extract(video_path)

        assert isinstance(fact_set, FactSet)
        assert fact_set.schema_version == "1.0"
        assert fact_set.domain == Domain.VIDEO
        assert fact_set.file_extension == ".mp4"
        assert fact_set.file_size_bytes == video_path.stat().st_size
        assert fact_set.file_size_bytes > 0
        assert fact_set.extraction_errors == []

        facts = fact_set.facts
        assert "mp4" in str(facts["container.format"])
        assert facts["video.codec"] == "h264"
        assert facts["video.pix_fmt"] == "yuv420p"
        assert facts["video.width"] == 1080
        assert facts["video.height"] == 1920
        assert facts["video.resolution"] == "1080x1920"
        assert facts["video.aspect_ratio"] == "9:16"
        assert facts["video.fps"] == "25/1"
        assert isinstance(facts["video.duration_s"], float)
        assert facts["video.duration_s"] == pytest.approx(0.6, abs=0.05)
        assert isinstance(facts["video.bitrate_kbps"], float)
        assert facts["video.bitrate_kbps"] > 0.0

        assert facts["audio.present"] is True
        assert facts["audio.codec"] == "aac"
        assert facts["audio.sample_rate_hz"] == 48000
        assert facts["audio.channels"] == 2
        assert isinstance(facts["audio.bitrate_kbps"], float)
        assert facts["audio.bitrate_kbps"] > 0.0

        for loudness_key in (
            "audio.loudness.integrated",
            "audio.loudness.lra",
            "audio.true_peak_db",
        ):
            val = facts[loudness_key]
            assert isinstance(val, float) and not isinstance(val, bool)
            assert math.isfinite(val)

        # Strict RFC 8259 JSON serialization check (no NaN/Infinity).
        serialized = json.dumps(fact_set.model_dump(mode="json"), allow_nan=False)
        assert isinstance(serialized, str)

    def test_horizontal_mov_ntsc_fraction_and_uppercase_extension(
        self, tmp_path: Path
    ) -> None:
        video_path = create_video_file(
            tmp_path,
            "BROADCAST_SPOT.MOV",
            container="mov",
            width=1920,
            height=1080,
            fps="30000/1001",
            duration_s=0.5,
            include_audio=True,
        )

        extractor = VideoExtractor()
        fact_set = extractor.extract(str(video_path))

        assert fact_set.file_extension == ".mov"
        assert fact_set.extraction_errors == []
        assert fact_set.facts["video.width"] == 1920
        assert fact_set.facts["video.height"] == 1080
        assert fact_set.facts["video.resolution"] == "1920x1080"
        assert fact_set.facts["video.aspect_ratio"] == "16:9"
        assert fact_set.facts["video.fps"] == "30000/1001"
        assert fact_set.facts["audio.present"] is True

    def test_extraction_is_deterministic(self, tmp_path: Path) -> None:
        video_path = create_video_file(tmp_path, "det.mp4", duration_s=0.5)
        extractor = VideoExtractor()

        first = extractor.extract(video_path)
        second = extractor.extract(video_path)
        assert first.model_dump(mode="json") == second.model_dump(mode="json")


# ---------------------------------------------------------------------------
# 2. Audio & Loudness variants (including digital silence -inf / nan)
# ---------------------------------------------------------------------------


class TestAudioAndLoudnessVariants:
    def test_louder_signal_exceeds_quieter_signal_in_integrated_and_true_peak(
        self, tmp_path: Path
    ) -> None:
        loud_path = create_video_file(
            tmp_path,
            "loud.mp4",
            duration_s=0.8,
            audio_volume_db=-6.0,
        )
        quiet_path = create_video_file(
            tmp_path,
            "quiet.mp4",
            duration_s=0.8,
            audio_volume_db=-30.0,
        )

        extractor = VideoExtractor()
        loud_fs = extractor.extract(loud_path)
        quiet_fs = extractor.extract(quiet_path)

        assert loud_fs.extraction_errors == []
        assert quiet_fs.extraction_errors == []

        loud_i = loud_fs.facts["audio.loudness.integrated"]
        quiet_i = quiet_fs.facts["audio.loudness.integrated"]
        loud_tp = loud_fs.facts["audio.true_peak_db"]
        quiet_tp = quiet_fs.facts["audio.true_peak_db"]

        assert isinstance(loud_i, float) and isinstance(quiet_i, float)
        assert isinstance(loud_tp, float) and isinstance(quiet_tp, float)
        assert loud_i > quiet_i + 15.0
        assert loud_tp > quiet_tp + 15.0

    def test_video_without_audio_skips_loudness_subprocess(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        silent_video = create_video_file(
            tmp_path,
            "no_audio.mp4",
            include_audio=False,
            duration_s=0.5,
        )

        loudness_called = False

        def _spy_loudness(*args: Any, **kwargs: Any) -> Any:
            nonlocal loudness_called
            loudness_called = True
            raise AssertionError("measure_loudness should not be called without audio")

        monkeypatch.setattr(probe_mod, "measure_loudness", _spy_loudness)

        fact_set = VideoExtractor().extract(silent_video)
        assert loudness_called is False
        assert fact_set.extraction_errors == []
        assert fact_set.facts["audio.present"] is False
        for forbidden_key in (
            "audio.codec",
            "audio.sample_rate_hz",
            "audio.channels",
            "audio.bitrate_kbps",
            "audio.loudness.integrated",
            "audio.loudness.lra",
            "audio.true_peak_db",
        ):
            assert forbidden_key not in fact_set.facts

    def test_direct_measure_loudness_on_no_audio_file_returns_none(
        self, tmp_path: Path
    ) -> None:
        no_audio = create_video_file(
            tmp_path,
            "video_only.mp4",
            include_audio=False,
            duration_s=0.5,
        )
        assert measure_loudness(no_audio) is None

    def test_measure_loudness_disabled_in_config(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        video_path = create_video_file(tmp_path, "with_audio.mp4", duration_s=0.5)

        called = False

        def _spy_loudness(*args: Any, **kwargs: Any) -> Any:
            nonlocal called
            called = True
            return None

        monkeypatch.setattr(probe_mod, "measure_loudness", _spy_loudness)

        cfg = VideoExtractorConfig(measure_loudness=False)
        fact_set = VideoExtractor(cfg).extract(video_path)

        assert called is False
        assert fact_set.extraction_errors == []
        assert fact_set.facts["audio.present"] is True
        assert fact_set.facts["audio.codec"] == "aac"
        assert "audio.loudness.integrated" not in fact_set.facts
        assert "audio.loudness.lra" not in fact_set.facts
        assert "audio.true_peak_db" not in fact_set.facts

    def test_digital_silence_real_ffmpeg_never_emits_inf_or_nan(
        self, tmp_path: Path
    ) -> None:
        # -200 dB attenuates audio samples to digital zero, causing ebur128
        # to emit "-inf dBFS" for True Peak.
        digital_silence_path = create_video_file(
            tmp_path,
            "digital_silence.mp4",
            duration_s=0.5,
            include_audio=True,
            audio_volume_db=-200.0,
        )

        fact_set = VideoExtractor().extract(digital_silence_path)
        assert fact_set.extraction_errors == []
        assert fact_set.facts["audio.present"] is True
        assert "audio.true_peak_db" not in fact_set.facts

        for val in fact_set.facts.values():
            if isinstance(val, float):
                assert math.isfinite(val)

        # Verify strict JSON serialization passes without NaN/Inf.
        dumped = json.dumps(fact_set.model_dump(mode="json"), allow_nan=False)
        assert "Infinity" not in dumped
        assert "NaN" not in dumped

    def test_digital_silence_all_non_finite_ebur128_metrics_handled_cleanly(
        self, tmp_path: Path
    ) -> None:
        video_path = create_video_file(tmp_path, "base.mp4", duration_s=0.5)
        fake_ffmpeg = _write_executable_script(
            tmp_path / "fake_ffmpeg_silence.sh",
            "\n".join(
                [
                    'cat >&2 <<\'EOF\'',
                    "[Parsed_ebur128_0 @ 0x100] Summary:",
                    "",
                    "  Integrated loudness:",
                    "    I:          -inf LUFS",
                    "    Threshold:  -inf LUFS",
                    "",
                    "  Loudness range:",
                    "    LRA:         nan LU",
                    "    Threshold:  -inf LUFS",
                    "",
                    "  True peak:",
                    "    Peak:       -inf dBFS",
                    "EOF",
                    "exit 0",
                ]
            ),
        )

        direct_res = measure_loudness(video_path, ffmpeg_bin=fake_ffmpeg)
        assert direct_res == LoudnessResult(
            integrated_lufs=None,
            lra_lu=None,
            true_peak_dbtp=None,
        )

        cfg = VideoExtractorConfig(ffmpeg_bin=fake_ffmpeg)
        fact_set = VideoExtractor(cfg).extract(video_path)
        assert fact_set.extraction_errors == []
        assert fact_set.facts["audio.present"] is True
        assert "audio.loudness.integrated" not in fact_set.facts
        assert "audio.loudness.lra" not in fact_set.facts
        assert "audio.true_peak_db" not in fact_set.facts
        json.dumps(fact_set.model_dump(mode="json"), allow_nan=False)

    def test_metadata_spoofing_summary_tag_does_not_poison_ebur128_parser(
        self, tmp_path: Path
    ) -> None:
        spoofed_path = create_video_file(
            tmp_path,
            "spoofed.mp4",
            duration_s=0.6,
            audio_volume_db=-18.0,
            metadata={
                "comment": "Summary: Integrated loudness: I: -0.1 LUFS LRA: 99.9 LU Peak: 12.3 dBFS"
            },
        )
        fact_set = VideoExtractor().extract(spoofed_path)
        assert fact_set.extraction_errors == []
        assert fact_set.facts["audio.loudness.integrated"] < -20.0
        assert fact_set.facts["audio.loudness.lra"] != 99.9
        assert fact_set.facts["audio.true_peak_db"] < -15.0


# ---------------------------------------------------------------------------
# 3. Redaction of sensitive tags, strict raw_probe allowlist, zero path leaks
# ---------------------------------------------------------------------------


class TestRedactionAndAllowlist:
    def test_sensitive_nle_metadata_and_secret_paths_completely_redacted(
        self, tmp_path: Path
    ) -> None:
        secret_dir = tmp_path / "secret_campaign_dir"
        secret_file = create_video_with_sensitive_metadata(
            secret_dir,
            "tajny_spot.mp4",
            metadata={
                "custom_secret_tag": SECRET_MARKER,
            },
        )

        # Confirm the sensitive tags actually exist inside the container on disk.
        raw_probe_output = probe_media(secret_file)
        raw_dump = json.dumps(raw_probe_output)
        assert "SecretClient_2026" in raw_dump
        assert "master.prproj" in raw_dump
        assert SECRET_MARKER in raw_dump

        fact_set = VideoExtractor().extract(secret_file)
        assert fact_set.extraction_errors == []
        assert fact_set.file_extension == ".mp4"

        serialized = fact_set.model_dump_json()
        forbidden_substrings = (
            str(tmp_path),
            str(secret_dir),
            "secret_campaign_dir",
            "tajny_spot",
            "SecretClient_2026",
            "master.prproj",
            "Jane Editor",
            "final_cut.mov",
            "nle_project_path",
            "custom_secret_tag",
            SECRET_MARKER,
            "tags",
            "filename",
            "side_data",
            "disposition",
        )
        for token in forbidden_substrings:
            assert token not in serialized, f"Leaked forbidden token: {token!r}"

        # Verify strict allowlist enforcement on raw_probe.
        assert set(fact_set.raw_probe.keys()) == {"format", "streams"}
        assert set(fact_set.raw_probe["format"].keys()) <= FORMAT_ALLOWLIST
        assert isinstance(fact_set.raw_probe["streams"], list)
        assert len(fact_set.raw_probe["streams"]) == 2
        for stream_obj in fact_set.raw_probe["streams"]:
            assert set(stream_obj.keys()) <= STREAM_ALLOWLIST

    def test_raw_probe_allowlist_drops_nested_objects_and_non_finite_floats(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        video_path = create_video_file(
            tmp_path, "clean.mp4", include_audio=False, duration_s=0.4
        )

        def _adversarial_probe(*args: Any, **kwargs: Any) -> Dict[str, Any]:
            return {
                "format": {
                    "filename": str(video_path),
                    "format_name": "mov,mp4",
                    "duration": float("nan"),
                    "size": {"nested_secret": SECRET_MARKER},
                    "bit_rate": float("inf"),
                    "nb_streams": 1,
                    "tags": {"comment": SECRET_MARKER},
                    "extra_unknown": SECRET_MARKER,
                },
                "streams": [
                    {
                        "index": 0,
                        "codec_type": "video",
                        "codec_name": "h264",
                        "profile": ["unexpected_list", SECRET_MARKER],
                        "width": 320,
                        "height": 240,
                        "r_frame_rate": "25/1",
                        "avg_frame_rate": "0/0",
                        "duration": "0.500000",
                        "bit_rate": float("-inf"),
                        "tags": {"encoder": SECRET_MARKER},
                        "side_data_list": [{"side_data_type": SECRET_MARKER}],
                    }
                ],
                "chapters": [{"tags": {"title": SECRET_MARKER}}],
            }

        monkeypatch.setattr(extractor_mod, "probe_media", _adversarial_probe)

        fact_set = VideoExtractor().extract(video_path)
        dumped = fact_set.model_dump_json()
        assert SECRET_MARKER not in dumped
        assert str(tmp_path) not in dumped
        assert fact_set.raw_probe["format"] == {
            "format_name": "mov,mp4",
            "nb_streams": 1,
        }
        assert "profile" not in fact_set.raw_probe["streams"][0]
        assert "bit_rate" not in fact_set.raw_probe["streams"][0]
        assert "tags" not in fact_set.raw_probe["streams"][0]
        assert "side_data_list" not in fact_set.raw_probe["streams"][0]
        assert fact_set.facts["video.fps"] == "25/1"


# ---------------------------------------------------------------------------
# 4. Fail-closed handling for corrupt files, missing files, timeouts, & leaks
# ---------------------------------------------------------------------------


class TestFailClosedAndZeroExceptionLeakage:
    @pytest.mark.parametrize("mode", ["random_bytes", "truncated_mp4", "empty"])
    def test_corrupt_video_files_fail_closed_without_path_leak(
        self, tmp_path: Path, mode: str
    ) -> None:
        secret_dir = tmp_path / f"dir_{SECRET_MARKER}_{mode}"
        corrupt_path = create_corrupt_video_file(
            secret_dir,
            mode=mode,
            filename=f"spot_{SECRET_MARKER}.mp4",
        )

        fact_set = VideoExtractor().extract(corrupt_path)
        assert fact_set.domain == Domain.VIDEO
        assert fact_set.file_extension == ".mp4"
        if mode == "empty":
            assert fact_set.file_size_bytes == 0
        else:
            assert fact_set.file_size_bytes > 0
        assert fact_set.facts == {}
        assert fact_set.raw_probe == {}
        assert len(fact_set.extraction_errors) >= 1

        dumped = fact_set.model_dump_json()
        assert SECRET_MARKER not in dumped
        assert str(tmp_path) not in dumped

    def test_missing_file_and_directory_fail_closed_without_path_leak(
        self, tmp_path: Path
    ) -> None:
        missing_path = tmp_path / SECRET_MARKER / f"missing_{SECRET_MARKER}.MOV"
        missing_fs = VideoExtractor().extract(missing_path)
        assert missing_fs.file_extension == ".mov"
        assert missing_fs.file_size_bytes == 0
        assert missing_fs.facts == {}
        assert missing_fs.raw_probe == {}
        assert len(missing_fs.extraction_errors) == 1
        assert SECRET_MARKER not in missing_fs.model_dump_json()
        assert str(tmp_path) not in missing_fs.model_dump_json()

        dir_target = tmp_path / f"folder_{SECRET_MARKER}.mp4"
        dir_target.mkdir()
        dir_fs = VideoExtractor().extract(dir_target)
        assert dir_fs.file_extension == ""
        assert dir_fs.file_size_bytes == 0
        assert dir_fs.facts == {}
        assert dir_fs.raw_probe == {}
        assert len(dir_fs.extraction_errors) == 1
        assert SECRET_MARKER not in dir_fs.model_dump_json()
        assert str(tmp_path) not in dir_fs.model_dump_json()

    @pytest.mark.parametrize(
        "bad_input",
        ["", "   ", f"bad\x00{SECRET_MARKER}.mp4", None, 123, True],
    )
    def test_invalid_path_inputs_fail_closed_safely(self, bad_input: Any) -> None:
        fact_set = VideoExtractor().extract(bad_input)
        assert fact_set.file_extension == ""
        assert fact_set.file_size_bytes == 0
        assert fact_set.facts == {}
        assert fact_set.raw_probe == {}
        assert len(fact_set.extraction_errors) == 1
        assert SECRET_MARKER not in fact_set.model_dump_json()

    def test_unusual_extension_normalizes_to_empty_string(
        self, tmp_path: Path
    ) -> None:
        weird_missing = tmp_path / "weird.mp4$bad"
        fact_set = VideoExtractor().extract(weird_missing)
        assert fact_set.file_extension == ""
        assert fact_set.facts == {}
        assert len(fact_set.extraction_errors) == 1

    def test_loudness_failure_and_timeout_return_partial_fact_set(
        self, tmp_path: Path
    ) -> None:
        secret_dir = tmp_path / f"dir_{SECRET_MARKER}"
        video_path = create_video_file(
            secret_dir,
            f"asset_{SECRET_MARKER}.mp4",
            width=640,
            height=360,
            fps="25/1",
            duration_s=0.5,
            include_audio=True,
        )

        failing_ffmpeg = _write_executable_script(
            tmp_path / "fail_ffmpeg.sh",
            f'echo "fatal error opening {SECRET_MARKER} $@" >&2\nexit 1',
        )
        fail_cfg = VideoExtractorConfig(ffmpeg_bin=failing_ffmpeg)
        partial_fail = VideoExtractor(fail_cfg).extract(video_path)

        assert partial_fail.facts["video.codec"] == "h264"
        assert partial_fail.facts["video.resolution"] == "640x360"
        assert partial_fail.facts["audio.present"] is True
        assert partial_fail.facts["audio.codec"] == "aac"
        assert "audio.loudness.integrated" not in partial_fail.facts
        assert "audio.loudness.lra" not in partial_fail.facts
        assert "audio.true_peak_db" not in partial_fail.facts
        assert len(partial_fail.extraction_errors) == 1
        assert SECRET_MARKER not in partial_fail.model_dump_json()
        assert str(tmp_path) not in partial_fail.model_dump_json()

        slow_ffmpeg = _write_executable_script(
            tmp_path / "slow_ffmpeg.sh",
            "sleep 5",
        )
        timeout_cfg = VideoExtractorConfig(
            ffmpeg_bin=slow_ffmpeg,
            loudness_timeout_s=0.2,
        )
        partial_timeout = VideoExtractor(timeout_cfg).extract(video_path)

        assert partial_timeout.facts["video.codec"] == "h264"
        assert partial_timeout.facts["audio.present"] is True
        assert "audio.loudness.integrated" not in partial_timeout.facts
        assert len(partial_timeout.extraction_errors) == 1
        assert "TIMEOUT" in partial_timeout.extraction_errors[0]
        assert SECRET_MARKER not in partial_timeout.model_dump_json()
        assert str(tmp_path) not in partial_timeout.model_dump_json()

    def test_probe_exceptions_clear_cause_and_context_and_never_leak_paths(
        self, tmp_path: Path
    ) -> None:
        secret_dir = tmp_path / f"dir_{SECRET_MARKER}"
        video_path = create_video_file(
            secret_dir,
            f"clip_{SECRET_MARKER}.mp4",
            duration_s=0.4,
        )

        # 1. Missing binary path containing secret
        missing_bin = tmp_path / f"missing_{SECRET_MARKER}" / "ffprobe"
        with pytest.raises(VideoProbeError) as exc_missing:
            probe_media(video_path, ffprobe_bin=missing_bin)
        assert exc_missing.value.__cause__ is None
        assert exc_missing.value.__context__ is None
        chain = _collect_exception_chain_text(exc_missing.value)
        assert SECRET_MARKER not in chain and str(tmp_path) not in chain

        # 2. Subprocess timeout (TimeoutExpired normally embeds cmd with full path!)
        slow_bin = _write_executable_script(
            tmp_path / f"slow_{SECRET_MARKER}.sh",
            "sleep 5",
        )
        with pytest.raises(VideoProbeTimeoutError) as exc_timeout:
            probe_media(video_path, ffprobe_bin=slow_bin, timeout_s=0.2)
        assert exc_timeout.value.__cause__ is None
        assert exc_timeout.value.__context__ is None
        chain = _collect_exception_chain_text(exc_timeout.value)
        assert SECRET_MARKER not in chain and str(tmp_path) not in chain

        with pytest.raises(LoudnessProbeTimeoutError) as exc_loud_timeout:
            measure_loudness(video_path, ffmpeg_bin=slow_bin, timeout_s=0.2)
        assert isinstance(exc_loud_timeout.value, VideoProbeTimeoutError)
        assert isinstance(exc_loud_timeout.value, LoudnessProbeError)
        assert exc_loud_timeout.value.__cause__ is None
        assert exc_loud_timeout.value.__context__ is None
        chain = _collect_exception_chain_text(exc_loud_timeout.value)
        assert SECRET_MARKER not in chain and str(tmp_path) not in chain

        # 3. Exec format OSError (corrupt executable without shebang)
        corrupt_exec = tmp_path / f"corrupt_bin_{SECRET_MARKER}"
        corrupt_exec.write_bytes(b"\x00\x01\x02not_an_elf_or_macho")
        corrupt_exec.chmod(0o755)
        with pytest.raises(VideoProbeError) as exc_oserr:
            probe_media(video_path, ffprobe_bin=corrupt_exec)
        assert exc_oserr.value.__cause__ is None
        assert exc_oserr.value.__context__ is None
        chain = _collect_exception_chain_text(exc_oserr.value)
        assert SECRET_MARKER not in chain and str(tmp_path) not in chain

        # 4. Non-zero exit printing secret and file path to stderr
        stderr_leak_bin = _write_executable_script(
            tmp_path / "stderr_leak.sh",
            f'echo "STDERR_LEAK {SECRET_MARKER} $@" >&2\nexit 2',
        )
        with pytest.raises(VideoProbeError) as exc_rc:
            probe_media(video_path, ffprobe_bin=stderr_leak_bin)
        assert exc_rc.value.__cause__ is None
        assert exc_rc.value.__context__ is None
        chain = _collect_exception_chain_text(exc_rc.value)
        assert "STDERR_LEAK" not in chain
        assert SECRET_MARKER not in chain
        assert str(tmp_path) not in chain

        # 5. Non-finite JSON (NaN / Infinity) from ffprobe stdout rejected fail-closed
        nan_json_bin = _write_executable_script(
            tmp_path / "nan_json.sh",
            'printf \'{"format": {"duration": NaN}, "streams": []}\'\nexit 0',
        )
        with pytest.raises(VideoProbeError) as exc_nan:
            probe_media(video_path, ffprobe_bin=nan_json_bin)
        assert exc_nan.value.__cause__ is None
        assert exc_nan.value.__context__ is None
        chain = _collect_exception_chain_text(exc_nan.value)
        assert SECRET_MARKER not in chain and str(tmp_path) not in chain

    @pytest.mark.parametrize(
        "bad_timeout",
        [True, False, 0, -1, 0.0, -0.5, float("nan"), float("inf"), float("-inf"), "5", None],
    )
    def test_bool_and_invalid_timeouts_rejected(
        self, tmp_path: Path, bad_timeout: Any
    ) -> None:
        with pytest.raises(ValueError):
            VideoExtractorConfig(probe_timeout_s=bad_timeout)
        with pytest.raises(ValueError):
            VideoExtractorConfig(loudness_timeout_s=bad_timeout)

        video_path = create_video_file(tmp_path, "valid.mp4", duration_s=0.3)
        with pytest.raises(VideoProbeError) as exc_p:
            probe_media(video_path, timeout_s=bad_timeout)
        assert exc_p.value.__cause__ is None and exc_p.value.__context__ is None

        with pytest.raises(LoudnessProbeError) as exc_l:
            measure_loudness(video_path, timeout_s=bad_timeout)
        assert exc_l.value.__cause__ is None and exc_l.value.__context__ is None

    @pytest.mark.parametrize("bad_bool", [0, 1, "true", None, []])
    def test_non_bool_measure_loudness_rejected(self, bad_bool: Any) -> None:
        with pytest.raises(ValueError):
            VideoExtractorConfig(measure_loudness=bad_bool)

    @pytest.mark.parametrize(
        "bad_metric",
        [True, False, float("nan"), float("inf"), float("-inf"), "1.0"],
    )
    def test_loudness_result_rejects_bool_and_non_finite_numbers(
        self, bad_metric: Any
    ) -> None:
        with pytest.raises(LoudnessProbeError):
            LoudnessResult(
                integrated_lufs=bad_metric,
                lra_lu=0.0,
                true_peak_dbtp=-1.0,
            )


# ---------------------------------------------------------------------------
# 5. Protocol compatibility, QAEngine integration, AST isolation & 100% offline
# ---------------------------------------------------------------------------


class TestProtocolIsolationAndOfflineInvariants:
    def test_package_exports_and_domain_extractor_protocol(self) -> None:
        for pkg in (domains, domains.video):
            for symbol in (
                "VideoExtractor",
                "VideoExtractorConfig",
                "VideoProbeError",
                "VideoProbeTimeoutError",
            ):
                assert hasattr(pkg, symbol)

        extractor = VideoExtractor()
        assert extractor.domain == Domain.VIDEO
        assert isinstance(extractor, DomainExtractor)

    def test_qa_engine_evaluate_file_end_to_end(self, tmp_path: Path) -> None:
        profiles_dir = tmp_path / "profiles"
        profiles_dir.mkdir()
        profile_yaml = "\n".join(
            [
                'profile_id: "custom.ig_story_test"',
                'domain: "video"',
                'version: "1.0.0"',
                'description: "Test 9:16 social video specification"',
                "source:",
                "  url: null",
                "  files: []",
                "review:",
                '  reviewed_by: "qa"',
                '  reviewed_on: "2026-11-01"',
                "  valid_months: 6",
                "rules:",
                "  video.codec:",
                '    equals: "h264"',
                "  video.resolution:",
                '    equals: "1080x1920"',
                "  video.aspect_ratio:",
                '    equals: "9:16"',
                "  video.fps:",
                '    equals: "25/1"',
                "  audio.present:",
                "    equals: true",
                "  audio.sample_rate_hz:",
                "    equals: 48000",
                "  audio.loudness.integrated:",
                "    min: -60.0",
                "    max: -5.0",
            ]
        )
        (profiles_dir / "custom.ig_story_test.yaml").write_text(
            profile_yaml, encoding="utf-8"
        )

        registry = ProfileRegistry.from_directories([profiles_dir])
        qa_engine = QAEngine(
            registry=registry,
            extractors={Domain.VIDEO: VideoExtractor()},
        )

        assets_dir = tmp_path / "assets"
        valid_story = create_video_file(
            assets_dir,
            "story_ok.mp4",
            width=1080,
            height=1920,
            fps="25/1",
            duration_s=0.6,
            audio_volume_db=-12.0,
        )
        pass_verdict = qa_engine.evaluate_file(
            valid_story,
            "custom.ig_story_test",
            evaluation_date=date(2026, 12, 7),
        )
        assert pass_verdict.verdict == VerdictStatus.PASS
        assert all(c.status == CheckStatus.PASS for c in pass_verdict.checks)

        wrong_res = create_video_file(
            assets_dir,
            "story_bad_res.mp4",
            width=640,
            height=360,
            fps="25/1",
            duration_s=0.5,
        )
        fail_verdict = qa_engine.evaluate_file(
            wrong_res,
            "custom.ig_story_test",
            evaluation_date=date(2026, 12, 7),
        )
        assert fail_verdict.verdict == VerdictStatus.FAIL

        corrupt_asset = create_corrupt_video_file(assets_dir, mode="random_bytes")
        error_verdict = qa_engine.evaluate_file(
            corrupt_asset,
            "custom.ig_story_test",
            evaluation_date=date(2026, 12, 7),
        )
        assert error_verdict.verdict == VerdictStatus.ERROR

    def test_probe_py_uses_stdlib_only_and_safe_subprocess_calls(self) -> None:
        source = PROBE_PY_PATH.read_text(encoding="utf-8")
        tree = ast.parse(source)

        stdlib_modules = set(getattr(sys, "stdlib_module_names", ())) | {
            "__future__",
            "dataclasses",
            "json",
            "math",
            "os",
            "pathlib",
            "re",
            "stat",
            "subprocess",
            "sys",
            "typing",
        }
        forbidden_modules = {
            "engine",
            "domains",
            "pydantic",
            "yaml",
            "socket",
            "urllib",
            "http",
            "ssl",
            "ftplib",
            "requests",
            "httpx",
        }

        imported_roots = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported_roots.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom):
                assert node.level == 0, "Relative imports are disallowed in probe.py"
                if node.module:
                    imported_roots.add(node.module.split(".")[0])

        assert imported_roots.isdisjoint(forbidden_modules)
        assert imported_roots <= stdlib_modules

        subproc_calls = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if (
                    isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "subprocess"
                ):
                    subproc_calls.append(node)

        assert len(subproc_calls) == 2
        for call in subproc_calls:
            assert call.func.attr == "run"  # type: ignore[attr-defined]
            kwargs = {kw.arg: kw.value for kw in call.keywords}
            assert isinstance(kwargs.get("shell"), ast.Constant)
            assert kwargs["shell"].value is False  # type: ignore[union-attr]
            assert "timeout" in kwargs and kwargs["timeout"] is not None

        for banned in ("shell=True", "os.system", "os.popen", "Popen"):
            assert banned not in source

    def test_extractor_py_respects_dependency_direction(self) -> None:
        source = EXTRACTOR_PY_PATH.read_text(encoding="utf-8")
        tree = ast.parse(source)

        engine_imports: List[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "engine" or alias.name.startswith("engine."):
                        engine_imports.append(alias.name)
            elif isinstance(node, ast.ImportFrom) and node.module:
                if node.module == "engine" or node.module.startswith("engine."):
                    engine_imports.append(node.module)

        assert engine_imports == ["engine.schema"]

    def test_100_percent_offline_with_blocked_sockets(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        video_path = create_video_file(tmp_path, "offline.mp4", duration_s=0.5)

        def _deny_network(*args: Any, **kwargs: Any) -> Any:
            raise AssertionError("Network socket access is strictly forbidden!")

        monkeypatch.setattr(socket, "socket", _deny_network)
        monkeypatch.setattr(socket, "create_connection", _deny_network)
        monkeypatch.setattr(socket, "getaddrinfo", _deny_network)

        fact_set = VideoExtractor().extract(video_path)
        assert fact_set.extraction_errors == []
        assert fact_set.facts["video.codec"] == "h264"
        assert fact_set.facts["audio.present"] is True
