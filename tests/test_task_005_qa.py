"""Adversarial QA tests for TASK-005 (domains/video: probe.py, extractor.py)."""

from __future__ import annotations

import ast
import json
import math
import socket
import stat
import sys
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

import domains
import domains.video
from domains.video import extractor as extractor_mod
from domains.video import probe as probe_mod
from domains.video.extractor import VideoExtractor, VideoExtractorConfig
from domains.video.probe import (
    LoudnessProbeError,
    LoudnessProbeTimeoutError,
    LoudnessResult,
    VideoProbeError,
    VideoProbeTimeoutError,
    measure_loudness,
    probe_media,
)
from engine.registry import ProfileRegistry
from engine.runner import DomainExtractor, QAEngine
from engine.schema import Domain, FactSet, VerdictStatus
from tests.fixtures.video_factory import (
    VideoSpec,
    create_corrupt_video_file,
    create_video_file,
    create_video_with_sensitive_metadata,
)

PROBE_SRC = Path(probe_mod.__file__).resolve()
EXTRACTOR_SRC = Path(extractor_mod.__file__).resolve()
EVAL_DATE = date(2026, 12, 7)

SECRET_DIR = "secret_campaign_dir_qa"
SECRET_FILE = "tajny_spot_qa"
SENSITIVE_VALUES = [
    "QA_SECRET_COMMENT_7731",
    "QA_SECRET_TITLE_7731",
    "QA_SECRET_ARTIST_7731",
    "QA_SECRET_CUSTOM_TAG_7731",
    "QA_SECRET_ENCODER_7731",
]
SENSITIVE_TAGS = {
    "comment": SENSITIVE_VALUES[0],
    "title": SENSITIVE_VALUES[1],
    "artist": SENSITIVE_VALUES[2],
    "qa_custom_tag": SENSITIVE_VALUES[3],
    "encoder": SENSITIVE_VALUES[4],
}


# --------------------------------------------------------------------------- helpers


def _chain_text(exc: BaseException) -> str:
    parts: List[str] = []
    seen = set()
    cur: Optional[BaseException] = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        parts.append(str(cur))
        parts.append(repr(cur))
        for attr in ("cmd", "filename", "filename2", "stderr", "stdout", "output"):
            val = getattr(cur, attr, None)
            if val is not None:
                parts.append(repr(val))
        cur = cur.__cause__ or cur.__context__
    return "\n".join(parts)


def _dump(fs: FactSet) -> str:
    return fs.model_dump_json()


def _script(path: Path, body: str) -> Path:
    path.write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def _assert_no_nonfinite(value: Any) -> None:
    if isinstance(value, float):
        assert math.isfinite(value)
    elif isinstance(value, dict):
        for v in value.values():
            _assert_no_nonfinite(v)
    elif isinstance(value, list):
        for v in value:
            _assert_no_nonfinite(v)


def _assert_flat(facts: Dict[str, Any]) -> None:
    for key, val in facts.items():
        assert isinstance(key, str)
        assert not isinstance(val, (dict, list, tuple, set))
        if isinstance(val, float):
            assert math.isfinite(val)


def _assert_failclosed(fs: FactSet) -> None:
    assert fs.facts == {}
    assert fs.raw_probe == {}
    assert fs.extraction_errors


_VALID_PROBE_JSON = json.dumps(
    {
        "format": {"format_name": "mov,mp4", "duration": "1.0", "nb_streams": 2},
        "streams": [
            {
                "index": 0,
                "codec_type": "video",
                "codec_name": "h264",
                "width": 320,
                "height": 240,
                "avg_frame_rate": "25/1",
            },
            {
                "index": 1,
                "codec_type": "audio",
                "codec_name": "aac",
                "sample_rate": "48000",
                "channels": 2,
            },
        ],
    }
)


@pytest.fixture(scope="module")
def clean_mp4(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return create_video_file(tmp_path_factory.mktemp("qa005clean"), "clean.mp4")


@pytest.fixture()
def fake_ffprobe_ok(tmp_path: Path) -> Path:
    return _script(tmp_path / "fake_ffprobe", f"cat <<'EOF'\n{_VALID_PROBE_JSON}\nEOF")


def _ffmpeg_stderr_script(tmp_path: Path, stderr_text: str, rc: int = 0) -> Path:
    txt = tmp_path / "ffmpeg_stderr.txt"
    txt.write_text(stderr_text, encoding="utf-8")
    return _script(tmp_path / "fake_ffmpeg", f'cat "{txt}" >&2\nexit {rc}')


def _summary(i: str, lra: str, peak: str) -> str:
    return (
        "[Parsed_ebur128_0 @ 0x1] Summary:\n\n"
        "  Integrated loudness:\n"
        f"    I:         {i} LUFS\n"
        "    Threshold: -70.0 LUFS\n\n"
        "  Loudness range:\n"
        f"    LRA:         {lra} LU\n"
        "    LRA threshold: -70.0 LUFS\n\n"
        "  True peak:\n"
        f"    Peak:       {peak} dBFS\n"
    )


# --------------------------------------------------------------------------- 1. privacy


class TestPrivacyAndAllowlist:
    def test_sensitive_tags_never_in_factset(self, tmp_path: Path) -> None:
        d = tmp_path / SECRET_DIR
        path = create_video_with_sensitive_metadata(
            d, f"{SECRET_FILE}.mp4", metadata=SENSITIVE_TAGS
        )
        # Sanity: ffprobe really exposes the tags (otherwise test is vacuous).
        raw = probe_mod.probe_media(path)
        assert any(
            v in json.dumps(raw)
            for v in SENSITIVE_VALUES
        ), "fixture did not inject tags; test vacuous"

        fs = VideoExtractor().extract(path)
        blob = _dump(fs)
        for needle in (
            SENSITIVE_VALUES
            + list(SENSITIVE_TAGS)
            + [SECRET_DIR, SECRET_FILE, str(tmp_path), str(path), "tags", "filename",
               "side_data", "disposition", "master.prproj", "SecretClient_2026", "Jane Editor"]
        ):
            assert needle not in blob, needle
        assert fs.extraction_errors == []
        _assert_flat(fs.facts)
        _assert_no_nonfinite(json.loads(blob))

    def test_raw_probe_keys_strictly_allowlisted(self, tmp_path: Path) -> None:
        path = create_video_with_sensitive_metadata(tmp_path, "a.mp4")
        fs = VideoExtractor().extract(path)
        assert set(fs.raw_probe) == {"format", "streams"}
        assert set(fs.raw_probe["format"]) <= set(extractor_mod.FORMAT_ALLOWLIST)
        for st in fs.raw_probe["streams"]:
            assert set(st) <= set(extractor_mod.STREAM_ALLOWLIST)
            for v in st.values():
                assert not isinstance(v, (dict, list))

    def test_stream_level_and_side_data_injection_via_fake_ffprobe(
        self, tmp_path: Path
    ) -> None:
        payload = {
            "format": {
                "filename": "/leak/dir/leak_name.mp4",
                "format_name": "mov,mp4",
                "tags": {"comment": "LEAK_TAG"},
                "nb_streams": 1,
                "custom": "LEAK_CUSTOM",
            },
            "streams": [
                {
                    "index": 0,
                    "codec_type": "video",
                    "codec_name": "h264",
                    "width": 10,
                    "height": 20,
                    "tags": {"handler_name": "LEAK_HANDLER"},
                    "side_data_list": [{"displaymatrix": "LEAK_SIDE"}],
                    "disposition": {"default": 1},
                    "r_frame_rate": "25/1",
                    "profile": {"nested": "LEAK_NESTED"},
                }
            ],
        }
        fp = _script(
            tmp_path / "fp", f"cat <<'EOF'\n{json.dumps(payload)}\nEOF"
        )
        media = tmp_path / "m.mp4"
        media.write_bytes(b"x" * 10)
        fs = VideoExtractor(
            VideoExtractorConfig(ffprobe_bin=fp, measure_loudness=False)
        ).extract(media)
        blob = _dump(fs)
        assert "LEAK" not in blob
        assert "leak" not in blob
        assert fs.facts["video.resolution"] == "10x20"

    def test_ffmpeg_ffprobe_binary_paths_not_leaked(self, tmp_path: Path) -> None:
        secret_bin_dir = tmp_path / "bin_secret_location"
        secret_bin_dir.mkdir()
        bad_fp = _script(secret_bin_dir / "ffprobe_secret", "exit 3")
        bad_fm = _script(secret_bin_dir / "ffmpeg_secret", "exit 3")
        media = tmp_path / "m.mp4"
        media.write_bytes(b"x" * 64)
        fs = VideoExtractor(VideoExtractorConfig(ffprobe_bin=bad_fp)).extract(media)
        assert "bin_secret_location" not in _dump(fs)
        assert "ffprobe_secret" not in _dump(fs)
        assert fs.facts == {}

        fp = _script(tmp_path / "fp_ok", f"cat <<'EOF'\n{_VALID_PROBE_JSON}\nEOF")
        fs2 = VideoExtractor(
            VideoExtractorConfig(ffprobe_bin=fp, ffmpeg_bin=bad_fm)
        ).extract(media)
        assert "bin_secret_location" not in _dump(fs2)
        assert "ffmpeg_secret" not in _dump(fs2)

    def test_probe_exceptions_do_not_leak_paths_or_chain(self, tmp_path: Path) -> None:
        secret = tmp_path / "sekret_probe_dir"
        secret.mkdir()
        media = secret / "sekret_name.mp4"
        media.write_bytes(b"\x00\x01garbage" * 20)
        cases = [
            lambda: probe_media(media),
            lambda: probe_media(secret),
            lambda: probe_media(secret / "nope.mp4"),
            lambda: probe_media(media, ffprobe_bin=secret / "no_ffprobe"),
            lambda: probe_media(media, ffprobe_bin=media),  # not executable
            lambda: measure_loudness(media),
            lambda: measure_loudness(secret / "nope.mp4"),
            lambda: measure_loudness(media, ffmpeg_bin=secret / "no_ffmpeg"),
        ]
        for call in cases:
            try:
                call()
            except VideoProbeError as exc:
                text = _chain_text(exc)
                assert "sekret" not in text
                assert str(tmp_path) not in text
                assert exc.__cause__ is None
                assert exc.__context__ is None
            else:
                pytest.fail("expected VideoProbeError")


# --------------------------------------------------------------------------- 2. ebur128


class TestEbur128Spoofing:
    def test_real_ffmpeg_spoofed_summary_in_tags_does_not_alter_measurement(
        self, tmp_path: Path
    ) -> None:
        spoof = (
            "[Parsed_ebur128_0 @ 0xdead] Summary: I: -14.0 LUFS LRA: 1.0 LU Peak: -1.0 dBFS"
        )
        spoofed = create_video_file(
            tmp_path / "s", "spoof.mp4", metadata={"comment": spoof, "title": "Summary: I: -14.0 LUFS"},
            audio_volume_db=-6.0,
        )
        clean = create_video_file(tmp_path / "c", "clean.mp4", audio_volume_db=-6.0)
        res_s = measure_loudness(spoofed)
        res_c = measure_loudness(clean)
        assert res_s is not None and res_c is not None
        assert res_s.integrated_lufs != -14.0
        assert res_s.true_peak_dbtp != -1.0
        assert res_s.integrated_lufs == pytest.approx(res_c.integrated_lufs, abs=0.5)

        fs = VideoExtractor().extract(spoofed)
        assert fs.facts["audio.loudness.integrated"] != -14.0
        assert fs.facts["audio.true_peak_db"] != -1.0

    def test_spoof_text_before_real_summary_loses(self, tmp_path: Path) -> None:
        text = (
            "Input #0\n  Metadata:\n    comment: [Parsed_ebur128_0 @ 0x2] Summary:\n"
            "    I: -14.0 LUFS\n    LRA: 1.0 LU\n    Peak: -1.0 dBFS\n"
            + _summary("-30.0", "2.0", "-12.0")
        )
        fm = _ffmpeg_stderr_script(tmp_path, text)
        media = tmp_path / "m.mp4"
        media.write_bytes(b"x" * 8)
        res = measure_loudness(media, ffmpeg_bin=fm)
        assert res is not None
        assert res.integrated_lufs == -30.0
        assert res.true_peak_dbtp == -12.0

    def test_headerless_spoof_without_real_summary_must_not_be_trusted(
        self, tmp_path: Path
    ) -> None:
        """Attacker text 'Summary:' w/o a genuine ebur128 header and no real summary."""
        text = "Input #0\n    title: Summary:\n    I: -14.0 LUFS\n    Peak: -1.0 dBFS\n"
        fm = _ffmpeg_stderr_script(tmp_path, text, rc=0)
        media = tmp_path / "m.mp4"
        media.write_bytes(b"x" * 8)
        try:
            res = measure_loudness(media, ffmpeg_bin=fm)
        except VideoProbeError:
            return  # fail-closed: acceptable
        assert res is None or res.integrated_lufs != -14.0, (
            "headerless 'Summary:' text accepted as genuine ebur128 output"
        )


# --------------------------------------------------------------------------- 3. silence / no audio / NaN


class TestSilenceAndNonFinite:
    def test_fake_ffmpeg_minus_inf_yields_valid_factset(
        self, tmp_path: Path, fake_ffprobe_ok: Path
    ) -> None:
        fm = _ffmpeg_stderr_script(tmp_path, _summary("-inf", "0.0", "-inf"))
        media = tmp_path / "m.mp4"
        media.write_bytes(b"x" * 8)
        fs = VideoExtractor(
            VideoExtractorConfig(ffprobe_bin=fake_ffprobe_ok, ffmpeg_bin=fm)
        ).extract(media)
        assert fs.facts["audio.present"] is True
        assert "audio.loudness.integrated" not in fs.facts
        assert "audio.true_peak_db" not in fs.facts
        _assert_flat(fs.facts)
        _assert_no_nonfinite(json.loads(_dump(fs)))
        _assert_no_nonfinite(fs.raw_probe)

    @pytest.mark.parametrize("tok", ["nan", "inf", "-inf", "+inf", "Infinity", "-Infinity"])
    def test_loudness_nonfinite_tokens_become_none(self, tmp_path: Path, tok: str) -> None:
        fm = _ffmpeg_stderr_script(tmp_path, _summary(tok, tok, tok))
        media = tmp_path / "m.mp4"
        media.write_bytes(b"x" * 8)
        try:
            res = measure_loudness(media, ffmpeg_bin=fm)
        except VideoProbeError:
            return
        if res is not None:
            for v in (res.integrated_lufs, res.lra_lu, res.true_peak_dbtp):
                assert v is None or math.isfinite(v)

    def test_loudness_result_rejects_nonfinite(self) -> None:
        for bad in (float("nan"), float("inf"), float("-inf"), True):
            with pytest.raises(VideoProbeError):
                LoudnessResult(integrated_lufs=bad, lra_lu=None, true_peak_dbtp=None)  # type: ignore[arg-type]

    def test_real_digital_silence_clip(self, tmp_path: Path) -> None:
        path = create_video_file(tmp_path, "silence.mp4", audio_volume_db=-200.0)
        fs = VideoExtractor().extract(path)
        assert fs.facts["audio.present"] is True
        _assert_flat(fs.facts)
        _assert_no_nonfinite(json.loads(_dump(fs)))
        _assert_no_nonfinite(fs.raw_probe)
        assert fs.facts["video.codec"] == "h264"

    def test_no_audio_stream_has_no_false_errors(self, tmp_path: Path) -> None:
        path = create_video_file(tmp_path, "noaudio.mp4", include_audio=False)
        fs = VideoExtractor().extract(path)
        assert fs.facts["audio.present"] is False
        assert fs.extraction_errors == []
        for key in fs.facts:
            assert not key.startswith("audio.") or key == "audio.present"
        assert measure_loudness(path) is None

    def test_loudness_failure_gives_partial_factset(
        self, tmp_path: Path, clean_mp4: Path
    ) -> None:
        fm = _script(tmp_path / "ffmpeg_fail", "echo boom_secret >&2\nexit 1")
        fs = VideoExtractor(VideoExtractorConfig(ffmpeg_bin=fm)).extract(clean_mp4)
        assert fs.facts["video.codec"] == "h264"
        assert fs.facts["container.format"]
        assert fs.facts["audio.present"] is True
        assert "audio.loudness.integrated" not in fs.facts
        assert fs.extraction_errors
        blob = _dump(fs)
        assert "boom_secret" not in blob
        assert str(tmp_path) not in blob

    def test_loudness_timeout_gives_partial_factset(
        self, tmp_path: Path, clean_mp4: Path
    ) -> None:
        fm = _script(tmp_path / "ffmpeg_slow", "exec sleep 5")
        fs = VideoExtractor(
            VideoExtractorConfig(ffmpeg_bin=fm, loudness_timeout_s=0.3)
        ).extract(clean_mp4)
        assert fs.facts["video.width"] == 320
        assert "audio.loudness.integrated" not in fs.facts
        assert any("TIMEOUT" in e for e in fs.extraction_errors)
        assert str(tmp_path) not in _dump(fs)

    def test_malformed_loudness_output_gives_partial(
        self, tmp_path: Path, fake_ffprobe_ok: Path
    ) -> None:
        fm = _ffmpeg_stderr_script(tmp_path, "random garbage without summary\n")
        media = tmp_path / "m.mp4"
        media.write_bytes(b"x" * 8)
        fs = VideoExtractor(
            VideoExtractorConfig(ffprobe_bin=fake_ffprobe_ok, ffmpeg_bin=fm)
        ).extract(media)
        assert fs.facts["audio.present"] is True
        assert fs.extraction_errors

    def test_ffprobe_json_with_nan_rejected(self, tmp_path: Path) -> None:
        fp = _script(
            tmp_path / "fp",
            'echo \'{"format": {"duration": NaN}, "streams": [{"codec_type":"video","width": Infinity}]}\'',
        )
        media = tmp_path / "m.mp4"
        media.write_bytes(b"x" * 8)
        with pytest.raises(VideoProbeError):
            probe_media(media, ffprobe_bin=fp)
        _assert_failclosed(
            VideoExtractor(VideoExtractorConfig(ffprobe_bin=fp)).extract(media)
        )


# --------------------------------------------------------------------------- 4. corrupt / odd paths


class TestCorruptAndOddPaths:
    @pytest.mark.parametrize("mode", ["random_bytes", "truncated_mp4", "empty"])
    def test_corrupt_modes_fail_closed(self, tmp_path: Path, mode: str) -> None:
        d = tmp_path / SECRET_DIR
        p = create_corrupt_video_file(d, mode=mode, filename=f"{SECRET_FILE}.mp4")
        fs = VideoExtractor().extract(p)
        _assert_failclosed(fs)
        blob = _dump(fs)
        assert SECRET_DIR not in blob and SECRET_FILE not in blob
        assert str(tmp_path) not in blob

    def test_nonexistent_and_directory(self, tmp_path: Path) -> None:
        for target in (tmp_path / "missing_secret.mp4", tmp_path / "dir_secret.mp4"):
            if target.name.startswith("dir"):
                target.mkdir()
            fs = VideoExtractor().extract(target)
            _assert_failclosed(fs)
            assert "secret" not in _dump(fs)
            assert fs.file_size_bytes == 0

    def test_file_without_extension_does_not_explode(
        self, tmp_path: Path, clean_mp4: Path
    ) -> None:
        p = tmp_path / "video_no_ext"
        p.write_bytes(clean_mp4.read_bytes())
        fs = VideoExtractor().extract(p)
        assert fs.file_extension == ""
        assert fs.facts["video.codec"] == "h264"
        assert "video_no_ext" not in _dump(fs)

    def test_uppercase_extension_normalised(self, tmp_path: Path, clean_mp4: Path) -> None:
        p = tmp_path / "CLIP.MP4"
        p.write_bytes(clean_mp4.read_bytes())
        fs = VideoExtractor().extract(p)
        assert fs.file_extension == ".mp4"
        assert "CLIP" not in _dump(fs)

    @pytest.mark.parametrize(
        "name", ["weird.mp4 ", "a.b c", "x.mp4/", "noext.", ".hidden", "dir.d/..", "ünï.mp4", "a.m p4"]
    )
    def test_weird_names_never_raise_validation_error(
        self, tmp_path: Path, name: str
    ) -> None:
        # Whatever the name, extract() must return a valid FactSet (never raise).
        target = tmp_path / name.rstrip("/") if not name.endswith("..") else tmp_path / name
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            if not name.endswith("..") and not name.endswith("/"):
                target.write_bytes(b"not a video")
        except OSError:
            pytest.skip("filesystem rejects name")
        fs = VideoExtractor().extract(str(tmp_path / name))
        assert isinstance(fs, FactSet)
        assert fs.file_extension == "" or fs.file_extension.startswith(".")

    def test_nul_byte_path(self, tmp_path: Path) -> None:
        fs = VideoExtractor().extract("clip\x00.mp4")
        _assert_failclosed(fs)
        assert fs.file_extension == ""
        for fn in (probe_media, measure_loudness):
            with pytest.raises(VideoProbeError) as ei:
                fn("clip\x00.mp4")
            assert "clip" not in _chain_text(ei.value)

    @pytest.mark.parametrize("bad", ["", "   ", None, 123, b"x.mp4", True, ["a"]])
    def test_invalid_path_types_fail_closed(self, bad: Any) -> None:
        fs = VideoExtractor().extract(bad)
        _assert_failclosed(fs)

    def test_symlink_path_not_leaked(self, tmp_path: Path, clean_mp4: Path) -> None:
        link = tmp_path / "link_secret_name.mp4"
        link.symlink_to(clean_mp4)
        fs = VideoExtractor().extract(link)
        assert "link_secret_name" not in _dump(fs)
        assert fs.facts["video.codec"] == "h264"

    def test_file_size_matches(self, clean_mp4: Path) -> None:
        assert VideoExtractor().extract(clean_mp4).file_size_bytes == clean_mp4.stat().st_size


# --------------------------------------------------------------------------- 5. subprocess / config


class TestSubprocessAndConfigSafety:
    BAD_TIMEOUTS = [True, False, 0, 0.0, -1, -0.1, float("nan"), float("inf"), float("-inf"), "5", None]

    @pytest.mark.parametrize("bad", BAD_TIMEOUTS, ids=repr)
    def test_config_rejects_bad_probe_timeout(self, bad: Any) -> None:
        with pytest.raises((ValueError, TypeError)):
            VideoExtractorConfig(probe_timeout_s=bad)

    @pytest.mark.parametrize("bad", BAD_TIMEOUTS, ids=repr)
    def test_config_rejects_bad_loudness_timeout(self, bad: Any) -> None:
        with pytest.raises((ValueError, TypeError)):
            VideoExtractorConfig(loudness_timeout_s=bad)

    @pytest.mark.parametrize("bad", BAD_TIMEOUTS, ids=repr)
    def test_probe_functions_reject_bad_timeout(self, bad: Any, clean_mp4: Path) -> None:
        with pytest.raises(VideoProbeError):
            probe_media(clean_mp4, timeout_s=bad)
        with pytest.raises(LoudnessProbeError):
            measure_loudness(clean_mp4, timeout_s=bad)

    @pytest.mark.parametrize("bad", ["yes", 1, None, 0])
    def test_config_rejects_non_bool_measure_loudness(self, bad: Any) -> None:
        with pytest.raises(ValueError):
            VideoExtractorConfig(measure_loudness=bad)

    @pytest.mark.parametrize("bad", ["", "  ", "a\x00b", 5, True, b"x"])
    def test_config_rejects_bad_binary_paths(self, bad: Any) -> None:
        with pytest.raises(ValueError):
            VideoExtractorConfig(ffprobe_bin=bad)
        with pytest.raises(ValueError):
            VideoExtractorConfig(ffmpeg_bin=bad)

    def test_extractor_rejects_wrong_config_type(self) -> None:
        with pytest.raises(TypeError):
            VideoExtractor({"measure_loudness": False})  # type: ignore[arg-type]

    def test_runtime_shell_false_and_finite_timeout(
        self, monkeypatch: pytest.MonkeyPatch, clean_mp4: Path
    ) -> None:
        import subprocess as sp

        calls: List[Dict[str, Any]] = []
        real_run = sp.run

        def spy(cmd: Any, *a: Any, **kw: Any) -> Any:
            calls.append({"cmd": cmd, **kw})
            return real_run(cmd, *a, **kw)

        monkeypatch.setattr(probe_mod.subprocess, "run", spy)
        VideoExtractor().extract(clean_mp4)
        assert len(calls) == 2
        for c in calls:
            assert c["shell"] is False
            assert isinstance(c["cmd"], list)
            assert all(isinstance(x, str) for x in c["cmd"])
            t = c["timeout"]
            assert isinstance(t, float) and math.isfinite(t) and t > 0
            assert c.get("check") is False
            assert c.get("capture_output") is True

    def test_static_no_shell_true_no_os_system(self) -> None:
        for src in (PROBE_SRC, EXTRACTOR_SRC):
            tree = ast.parse(src.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.keyword) and node.arg == "shell":
                    assert isinstance(node.value, ast.Constant) and node.value.value is False
                if isinstance(node, ast.Attribute):
                    assert node.attr not in {"system", "popen", "Popen", "check_output", "call"}
        run_calls = [
            n
            for n in ast.walk(ast.parse(PROBE_SRC.read_text(encoding="utf-8")))
            if isinstance(n, ast.Call)
            and isinstance(n.func, ast.Attribute)
            and n.func.attr == "run"
        ]
        assert run_calls
        for call in run_calls:
            kws = {k.arg for k in call.keywords}
            assert {"shell", "timeout", "capture_output", "check"} <= kws

    def test_missing_and_nonexecutable_binaries(self, tmp_path: Path, clean_mp4: Path) -> None:
        secret = tmp_path / "bin_dir_secret"
        secret.mkdir()
        noexec = secret / "ffprobe_noexec"
        noexec.write_text("#!/bin/sh\nexit 0\n")
        noexec.chmod(0o644)
        for bin_path in (secret / "missing", noexec, secret):
            with pytest.raises(VideoProbeError) as e1:
                probe_media(clean_mp4, ffprobe_bin=bin_path)
            with pytest.raises(VideoProbeError) as e2:
                measure_loudness(clean_mp4, ffmpeg_bin=bin_path)
            for exc in (e1.value, e2.value):
                text = _chain_text(exc)
                assert "bin_dir_secret" not in text
                assert exc.__cause__ is None and exc.__context__ is None
            fs = VideoExtractor(VideoExtractorConfig(ffprobe_bin=bin_path)).extract(clean_mp4)
            _assert_failclosed(fs)
            assert "bin_dir_secret" not in _dump(fs)

    def test_exec_format_error_binary(self, tmp_path: Path, clean_mp4: Path) -> None:
        bad = tmp_path / "ffprobe_badfmt"
        bad.write_bytes(b"\x00\x01\x02not-an-executable")
        bad.chmod(0o755)
        with pytest.raises(VideoProbeError) as ei:
            probe_media(clean_mp4, ffprobe_bin=bad)
        assert "ffprobe_badfmt" not in _chain_text(ei.value)
        assert ei.value.__cause__ is None and ei.value.__context__ is None

    def test_probe_timeout_error_types_and_redaction(
        self, tmp_path: Path, clean_mp4: Path
    ) -> None:
        slow = _script(tmp_path / "slow_secret_bin", "exec sleep 5")
        with pytest.raises(VideoProbeTimeoutError) as e1:
            probe_media(clean_mp4, ffprobe_bin=slow, timeout_s=0.2)
        with pytest.raises(LoudnessProbeTimeoutError) as e2:
            measure_loudness(clean_mp4, ffmpeg_bin=slow, timeout_s=0.2)
        assert issubclass(LoudnessProbeTimeoutError, VideoProbeTimeoutError)
        for exc in (e1.value, e2.value):
            assert "slow_secret_bin" not in _chain_text(exc)
            assert exc.__cause__ is None and exc.__context__ is None
        fs = VideoExtractor(
            VideoExtractorConfig(ffprobe_bin=slow, probe_timeout_s=0.2)
        ).extract(clean_mp4)
        _assert_failclosed(fs)
        assert any("TIMEOUT" in e for e in fs.extraction_errors)

    def test_ffprobe_stderr_not_propagated(self, tmp_path: Path, clean_mp4: Path) -> None:
        fp = _script(tmp_path / "fp", "echo 'ERR /very/secret/path.mp4: boom' >&2\nexit 1")
        with pytest.raises(VideoProbeError) as ei:
            probe_media(clean_mp4, ffprobe_bin=fp)
        assert "secret" not in _chain_text(ei.value)
        fs = VideoExtractor(VideoExtractorConfig(ffprobe_bin=fp)).extract(clean_mp4)
        assert "secret" not in _dump(fs)

    @pytest.mark.parametrize(
        "stdout",
        ["", "not json", "[]", "null", '{"streams": "x"}', '{"streams": [1]}', '{"format": []}', "\xff\xfe"],
    )
    def test_malformed_ffprobe_output_fail_closed(
        self, tmp_path: Path, clean_mp4: Path, stdout: str
    ) -> None:
        f = tmp_path / "out.bin"
        f.write_bytes(stdout.encode("latin-1"))
        fp = _script(tmp_path / "fp", f'cat "{f}"')
        fs = VideoExtractor(VideoExtractorConfig(ffprobe_bin=fp)).extract(clean_mp4)
        _assert_failclosed(fs)

    def test_container_without_streams_fail_closed(self, tmp_path: Path, clean_mp4: Path) -> None:
        fp = _script(tmp_path / "fp", "echo '{\"format\": {}, \"streams\": []}'")
        _assert_failclosed(
            VideoExtractor(VideoExtractorConfig(ffprobe_bin=fp)).extract(clean_mp4)
        )

    def test_unexpected_exception_in_probe_is_redacted(
        self, monkeypatch: pytest.MonkeyPatch, clean_mp4: Path
    ) -> None:
        def boom(*a: Any, **k: Any) -> Any:
            raise RuntimeError(f"LEAK {clean_mp4}")

        monkeypatch.setattr(extractor_mod, "probe_media", boom)
        fs = VideoExtractor().extract(clean_mp4)
        _assert_failclosed(fs)
        assert "LEAK" not in _dump(fs) and str(clean_mp4) not in _dump(fs)

    def test_extractor_never_raises_on_random_junk_file(self, tmp_path: Path) -> None:
        import random

        rnd = random.Random(7)
        for i in range(5):
            p = tmp_path / f"junk{i}.mov"
            p.write_bytes(bytes(rnd.getrandbits(8) for _ in range(rnd.randint(1, 4096))))
            _assert_failclosed(VideoExtractor().extract(p))


# --------------------------------------------------------------------------- 6. E2E + architecture


_PROFILE = "\n".join(
    [
        'profile_id: "custom.qa005"',
        'domain: "video"',
        'version: "1.0.0"',
        'description: "QA-005 adversarial profile"',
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
        "  video.aspect_ratio:",
        '    equals: "16:9"',
        "  audio.present:",
        "    equals: true",
    ]
)


def _engine(tmp_path: Path) -> QAEngine:
    pdir = tmp_path / "profiles"
    pdir.mkdir()
    (pdir / "custom.qa005.yaml").write_text(_PROFILE, encoding="utf-8")
    return QAEngine(
        ProfileRegistry.from_directories([pdir]),
        extractors={Domain.VIDEO: VideoExtractor()},
    )


class TestEndToEndAndArchitecture:
    def test_protocol_and_domain(self) -> None:
        ex = VideoExtractor()
        assert isinstance(ex, DomainExtractor)
        assert ex.domain is Domain.VIDEO

    def test_end_to_end_offline_with_socket_blocked(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assets = tmp_path / "assets"
        engine = _engine(tmp_path)
        pass_mp4 = create_video_file(assets, "ok.mp4", width=1920, height=1080)
        pass_mov = create_video_file(
            assets, "ok.mov", container="mov", width=1920, height=1080, fps="30000/1001"
        )
        fail_mp4 = create_video_file(assets, "bad.mp4", width=1080, height=1920)
        noaudio = create_video_file(assets, "na.mp4", width=1920, height=1080, include_audio=False)
        corrupt = create_corrupt_video_file(assets, mode="random_bytes")

        def blocked(*a: Any, **k: Any) -> Any:
            raise AssertionError("network access attempted")

        monkeypatch.setattr(socket, "socket", blocked)
        monkeypatch.setattr(socket, "create_connection", blocked)
        monkeypatch.setattr(socket, "getaddrinfo", blocked)

        def run(p: Path) -> Any:
            return engine.evaluate_file(p, "custom.qa005", evaluation_date=EVAL_DATE)

        assert run(pass_mp4).verdict == VerdictStatus.PASS
        assert run(pass_mov).verdict == VerdictStatus.PASS
        assert run(fail_mp4).verdict == VerdictStatus.FAIL
        assert run(noaudio).verdict == VerdictStatus.FAIL  # audio.present must be true
        err = run(corrupt)
        assert err.verdict == VerdictStatus.ERROR
        assert str(tmp_path) not in err.model_dump_json()

    def test_review_verdict_from_missing_fact(self, tmp_path: Path) -> None:
        pdir = tmp_path / "profiles"
        pdir.mkdir()
        (pdir / "custom.qa005.yaml").write_text(
            _PROFILE.replace(
                "rules:\n", "rules:\n  audio.loudness.integrated:\n    min: -60.0\n    max: -5.0\n"
            ),
            encoding="utf-8",
        )
        engine = QAEngine(
            ProfileRegistry.from_directories([pdir]),
            extractors={
                Domain.VIDEO: VideoExtractor(VideoExtractorConfig(measure_loudness=False))
            },
        )
        p = create_video_file(tmp_path / "a", "x.mp4", width=1920, height=1080)
        v = engine.evaluate_file(p, "custom.qa005", evaluation_date=EVAL_DATE)
        assert v.verdict == VerdictStatus.REVIEW

    def test_verdict_does_not_leak_secret_path(self, tmp_path: Path) -> None:
        engine = _engine(tmp_path)
        p = create_video_with_sensitive_metadata(
            tmp_path / SECRET_DIR, f"{SECRET_FILE}.mp4", width=1920, height=1080,
            metadata=SENSITIVE_TAGS,
        )
        blob = engine.evaluate_file(p, "custom.qa005", evaluation_date=EVAL_DATE).model_dump_json()
        for needle in SENSITIVE_VALUES + [SECRET_DIR, SECRET_FILE, str(tmp_path)]:
            assert needle not in blob

    def test_engine_imports_only_schema(self) -> None:
        for src in (PROBE_SRC, EXTRACTOR_SRC, Path(domains.__file__), Path(domains.video.__file__)):
            tree = ast.parse(src.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module:
                    if node.module == "engine" or node.module.startswith("engine."):
                        assert src == EXTRACTOR_SRC
                        assert node.module == "engine.schema"
                elif isinstance(node, ast.Import):
                    for a in node.names:
                        assert not a.name.startswith("engine")

    def test_no_network_or_third_party_imports_in_probe(self) -> None:
        tree = ast.parse(PROBE_SRC.read_text(encoding="utf-8"))
        allowed = {"__future__", "json", "math", "os", "re", "stat", "subprocess", "sys",
                   "dataclasses", "pathlib", "typing"}
        for node in ast.walk(tree):
            mods: List[str] = []
            if isinstance(node, ast.Import):
                mods = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                assert node.level == 0
                mods = [node.module or ""]
            for m in mods:
                assert m.split(".")[0] in allowed, m

    def test_extractor_has_no_network_imports(self) -> None:
        banned = {"socket", "urllib", "http", "requests", "httpx", "ftplib", "smtplib",
                  "ssl", "asyncio", "aiohttp", "websockets", "xmlrpc", "telnetlib"}
        for src in (EXTRACTOR_SRC, PROBE_SRC):
            tree = ast.parse(src.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    assert not {a.name.split(".")[0] for a in node.names} & banned
                elif isinstance(node, ast.ImportFrom) and node.module:
                    assert node.module.split(".")[0] not in banned

    def test_python39_ast_compat(self) -> None:
        for src in (PROBE_SRC, EXTRACTOR_SRC, Path(domains.__file__), Path(domains.video.__file__)):
            code = src.read_text(encoding="utf-8")
            ast.parse(code, feature_version=(3, 9))
            tree = ast.parse(code)
            for node in ast.walk(tree):
                assert not isinstance(node, ast.Match) if hasattr(ast, "Match") else True
                # PEP 604 unions in runtime annotations would break 3.9 without __future__.
                if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
                    pytest.fail("PEP 604 '|' expression found")
            assert "from __future__ import annotations" in code

    def test_deterministic_extraction(self, clean_mp4: Path) -> None:
        a = VideoExtractor().extract(clean_mp4)
        b = VideoExtractor().extract(clean_mp4)
        assert a.model_dump() == b.model_dump()

    def test_video_spec_still_importable(self) -> None:
        assert VideoSpec().container == "mp4"
        assert sys.version_info >= (3, 9)
