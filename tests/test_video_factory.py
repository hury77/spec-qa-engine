"""Unit and integration tests for offline synthetic video fixture factory (TASK-004)."""

from __future__ import annotations

import ast
import json
import re
import socket
import subprocess
import sys
from fractions import Fraction
from pathlib import Path
from typing import Any, Dict, Tuple

import pytest

import tests.fixtures as fixtures_pkg
from tests.fixtures import (
    CORRUPT_MODES,
    DEFAULT_SENSITIVE_METADATA,
    DEFAULT_TIMEOUT_S,
    SUPPORTED_CONTAINERS,
    VideoFactoryError,
    VideoSpec,
    create_corrupt_video_file,
    create_video_file,
    create_video_with_sensitive_metadata,
    format_fps_fraction,
    parse_fps,
    resolve_ffmpeg_binary,
    resolve_ffprobe_binary,
)
from tests.fixtures import video_factory


def _run_ffprobe(path: Path, timeout: float = 15.0) -> subprocess.CompletedProcess[str]:
    ffprobe_bin = resolve_ffprobe_binary()
    return subprocess.run(
        [
            str(ffprobe_bin),
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(path),
        ],
        shell=False,
        timeout=timeout,
        capture_output=True,
        text=True,
        check=False,
    )


def _probe_json(path: Path) -> Dict[str, Any]:
    proc = _run_ffprobe(path)
    assert proc.returncode == 0, f"ffprobe failed with rc={proc.returncode}"
    payload: Dict[str, Any] = json.loads(proc.stdout)
    return payload


def _measure_volume_db(path: Path, timeout: float = 15.0) -> Tuple[float, float]:
    ffmpeg_bin = resolve_ffmpeg_binary()
    proc = subprocess.run(
        [
            str(ffmpeg_bin),
            "-nostdin",
            "-hide_banner",
            "-i",
            str(path),
            "-af",
            "volumedetect",
            "-f",
            "null",
            "-",
        ],
        shell=False,
        timeout=timeout,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0
    mean_match = re.search(r"mean_volume:\s*([-\d.]+)\s*dB", proc.stderr)
    max_match = re.search(r"max_volume:\s*([-\d.]+)\s*dB", proc.stderr)
    assert mean_match is not None and max_match is not None
    return float(mean_match.group(1)), float(max_match.group(1))


class TestPublicExportsAndArchitecture:
    """Verify package exports, stdlib-only imports, and subprocess safety."""

    def test_public_api_reexported_from_tests_fixtures(self) -> None:
        assert set(fixtures_pkg.__all__) == set(video_factory.__all__)
        for symbol in video_factory.__all__:
            assert getattr(fixtures_pkg, symbol) is getattr(video_factory, symbol)
        assert SUPPORTED_CONTAINERS == ("mp4", "mov")
        assert CORRUPT_MODES == ("random_bytes", "truncated_mp4", "empty")
        assert DEFAULT_TIMEOUT_S == 30.0

    def test_video_factory_uses_stdlib_only_and_no_shell_true(self) -> None:
        factory_path = Path(video_factory.__file__).resolve()
        source = factory_path.read_text(encoding="utf-8")
        tree = ast.parse(source)

        has_future_annotations = False
        stdlib_names = set(sys.stdlib_module_names)

        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                if node.module == "__future__" and any(
                    alias.name == "annotations" for alias in node.names
                ):
                    has_future_annotations = True
                elif node.level == 0 and node.module is not None:
                    top_pkg = node.module.split(".")[0]
                    assert top_pkg in stdlib_names, f"Non-stdlib import: {top_pkg}"
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    top_pkg = alias.name.split(".")[0]
                    assert top_pkg in stdlib_names, f"Non-stdlib import: {top_pkg}"
            elif isinstance(node, ast.keyword) and node.arg == "shell":
                assert isinstance(node.value, ast.Constant)
                assert node.value.value is False

        assert has_future_annotations is True

    def test_local_venv_binaries_resolved_relative_to_sys_executable(self) -> None:
        expected_dir = Path(sys.executable).parent
        ffmpeg_path = resolve_ffmpeg_binary()
        ffprobe_path = resolve_ffprobe_binary()
        assert ffmpeg_path == expected_dir / "ffmpeg"
        assert ffprobe_path == expected_dir / "ffprobe"
        assert ffmpeg_path.is_file()
        assert ffprobe_path.is_file()


class TestContainersAndGeometry:
    """Acceptance criterion 1: MP4/MOV containers, 9:16 & 16:9 geometry, exact Fraction fps."""

    @pytest.mark.parametrize(
        ("container", "width", "height", "fps", "duration_s"),
        [
            ("mp4", 1080, 1920, "25/1", 0.5),
            ("mov", 1920, 1080, "30000/1001", 0.5),
            ("mp4", 1920, 1080, "30000/1001", 0.6),
            ("mov", 1080, 1920, "25/1", 0.6),
        ],
    )
    def test_mp4_and_mov_geometry_and_exact_fps(
        self,
        tmp_path: Path,
        container: str,
        width: int,
        height: int,
        fps: str,
        duration_s: float,
    ) -> None:
        out = create_video_file(
            tmp_path,
            filename=f"spot_{width}x{height}.{container}",
            container=container,
            width=width,
            height=height,
            fps=fps,
            duration_s=duration_s,
            include_audio=False,
        )
        assert out.exists()
        assert out.parent == tmp_path.resolve()
        assert out.suffix == f".{container}"

        data = _probe_json(out)
        video_streams = [s for s in data["streams"] if s["codec_type"] == "video"]
        assert len(video_streams) == 1
        vs = video_streams[0]

        assert vs["codec_name"] == "h264"
        assert vs["pix_fmt"] == "yuv420p"
        assert vs["width"] == width
        assert vs["height"] == height

        expected_fps = Fraction(fps)
        assert Fraction(vs["r_frame_rate"]) == expected_fps
        assert Fraction(vs["avg_frame_rate"]) == expected_fps

        measured_duration = float(data["format"]["duration"])
        assert abs(measured_duration - duration_s) <= 0.1

    def test_videospec_positional_and_keyword_usage(self, tmp_path: Path) -> None:
        spec = VideoSpec(
            container="mov",
            width=320,
            height=240,
            fps=Fraction(30000, 1001),
            duration_s=0.5,
            include_audio=False,
        )
        assert spec.fps_ffmpeg == "30000/1001"
        assert format_fps_fraction("30000/1001") == "30000/1001"

        out_pos = create_video_file(tmp_path, spec)
        assert out_pos.name == "fixture.mov"
        data = _probe_json(out_pos)
        vs = [s for s in data["streams"] if s["codec_type"] == "video"][0]
        assert Fraction(vs["r_frame_rate"]) == Fraction(30000, 1001)
        assert Fraction(vs["avg_frame_rate"]) == Fraction(30000, 1001)

        out_kw = create_video_file(tmp_path, filename="named_without_ext", spec=spec)
        assert out_kw.name == "named_without_ext.mov"
        assert _run_ffprobe(out_kw).returncode == 0


class TestAudioVariants:
    """Acceptance criterion 2: AAC 48kHz stereo, adjustable dB level, and silent (-an)."""

    def test_audio_stream_properties_and_silent_variant(self, tmp_path: Path) -> None:
        with_audio = create_video_file(
            tmp_path,
            filename="with_audio.mp4",
            width=320,
            height=240,
            duration_s=0.5,
            include_audio=True,
            audio_volume_db=-23.0,
        )
        probe_audio = _probe_json(with_audio)
        audio_streams = [s for s in probe_audio["streams"] if s["codec_type"] == "audio"]
        assert len(audio_streams) == 1
        a_stream = audio_streams[0]
        assert a_stream["codec_name"] == "aac"
        assert a_stream["sample_rate"] == "48000"
        assert a_stream["channels"] == 2

        without_audio = create_video_file(
            tmp_path,
            filename="no_audio.mp4",
            width=320,
            height=240,
            duration_s=0.5,
            include_audio=False,
        )
        probe_silent = _probe_json(without_audio)
        assert [s for s in probe_silent["streams"] if s["codec_type"] == "audio"] == []
        assert len([s for s in probe_silent["streams"] if s["codec_type"] == "video"]) == 1

    def test_audio_volume_db_produces_measurable_level_difference(self, tmp_path: Path) -> None:
        quiet = create_video_file(
            tmp_path,
            filename="quiet.mp4",
            width=160,
            height=120,
            duration_s=0.5,
            include_audio=True,
            audio_volume_db=-40.0,
        )
        loud = create_video_file(
            tmp_path,
            filename="loud.mp4",
            width=160,
            height=120,
            duration_s=0.5,
            include_audio=True,
            audio_volume_db=-6.0,
        )
        quiet_mean, quiet_max = _measure_volume_db(quiet)
        loud_mean, loud_max = _measure_volume_db(loud)

        assert loud_mean - quiet_mean >= 25.0
        assert loud_max - quiet_max >= 25.0


class TestSensitiveMetadata:
    """Acceptance criterion 3: sensitive container tags survive -bitexact in format.tags."""

    @pytest.mark.parametrize("container", ["mp4", "mov"])
    def test_default_and_custom_sensitive_metadata_visible_in_ffprobe(
        self,
        tmp_path: Path,
        container: str,
    ) -> None:
        out = create_video_with_sensitive_metadata(
            tmp_path,
            filename=f"sensitive.{container}",
            container=container,
            width=160,
            height=120,
            duration_s=0.5,
            include_audio=False,
            metadata={
                "export_host": "/Users/editor/Desktop/ClientConfidential_v9.prproj",
            },
        )
        data = _probe_json(out)
        tags = data["format"].get("tags", {})

        assert tags.get("comment") == DEFAULT_SENSITIVE_METADATA["comment"]
        assert "/Users/editor/Projects/SecretClient_2026/master.prproj" in tags["comment"]
        assert tags.get("title") == DEFAULT_SENSITIVE_METADATA["title"]
        assert "SecretClient_2026" in tags["title"]
        assert tags.get("artist") == DEFAULT_SENSITIVE_METADATA["artist"]
        assert tags.get("nle_project_path") == DEFAULT_SENSITIVE_METADATA["nle_project_path"]
        assert tags.get("export_host") == "/Users/editor/Desktop/ClientConfidential_v9.prproj"


class TestCorruptFilesAndFailClosedValidation:
    """Acceptance criterion 4: corrupt fixtures fail ffprobe; bad inputs fail closed."""

    @pytest.mark.parametrize("mode", ["random_bytes", "truncated_mp4", "empty"])
    def test_corrupt_modes_fail_ffprobe_and_are_deterministic(
        self,
        tmp_path: Path,
        mode: str,
    ) -> None:
        dir_a = tmp_path / "a"
        dir_b = tmp_path / "b"
        file_a = create_corrupt_video_file(dir_a, mode=mode)
        file_b = create_corrupt_video_file(dir_b, mode=mode)

        assert file_a.suffix == ".mp4"
        assert file_a.exists()
        raw_a = file_a.read_bytes()
        raw_b = file_b.read_bytes()
        assert raw_a == raw_b

        if mode == "empty":
            assert len(raw_a) == 0
        elif mode == "random_bytes":
            assert len(raw_a) == 256
            other_seed = create_corrupt_video_file(tmp_path / "c", mode="random_bytes", seed=99)
            assert other_seed.read_bytes() != raw_a
        elif mode == "truncated_mp4":
            assert len(raw_a) > 0
            assert b"ftyp" in raw_a[:32]
            assert b"moov" not in raw_a

        probe_proc = _run_ffprobe(file_a)
        assert probe_proc.returncode != 0

    @pytest.mark.parametrize("bad_bool", [True, False])
    def test_boolean_explicitly_rejected_for_all_numeric_parameters(
        self,
        tmp_path: Path,
        bad_bool: bool,
    ) -> None:
        with pytest.raises(VideoFactoryError):
            VideoSpec(width=bad_bool)  # type: ignore[arg-type]
        with pytest.raises(VideoFactoryError):
            VideoSpec(height=bad_bool)  # type: ignore[arg-type]
        with pytest.raises(VideoFactoryError):
            VideoSpec(duration_s=bad_bool)  # type: ignore[arg-type]
        with pytest.raises(VideoFactoryError):
            VideoSpec(audio_volume_db=bad_bool)  # type: ignore[arg-type]
        with pytest.raises(VideoFactoryError):
            VideoSpec(fps=bad_bool)  # type: ignore[arg-type]
        with pytest.raises(VideoFactoryError):
            parse_fps(bad_bool)  # type: ignore[arg-type]
        with pytest.raises(VideoFactoryError):
            VideoSpec(audio_sample_rate=bad_bool)  # type: ignore[arg-type]
        with pytest.raises(VideoFactoryError):
            VideoSpec(audio_channels=bad_bool)  # type: ignore[arg-type]
        with pytest.raises(VideoFactoryError):
            create_video_file(tmp_path, timeout=bad_bool)  # type: ignore[arg-type]
        with pytest.raises(VideoFactoryError):
            create_corrupt_video_file(tmp_path, seed=bad_bool)  # type: ignore[arg-type]
        with pytest.raises(VideoFactoryError):
            create_corrupt_video_file(tmp_path, size_bytes=bad_bool)  # type: ignore[arg-type]
        with pytest.raises(VideoFactoryError):
            create_corrupt_video_file(
                tmp_path, mode="truncated_mp4", truncate_bytes=bad_bool  # type: ignore[arg-type]
            )
        assert list(tmp_path.iterdir()) == []

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"width": 0},
            {"width": -10},
            {"width": 321},
            {"height": 0},
            {"height": -10},
            {"height": 241},
            {"duration_s": 0},
            {"duration_s": -0.5},
            {"duration_s": float("nan")},
            {"duration_s": float("inf")},
            {"duration_s": float("-inf")},
            {"audio_volume_db": float("nan")},
            {"audio_volume_db": float("inf")},
            {"audio_volume_db": float("-inf")},
            {"fps": "0/1"},
            {"fps": "-25/1"},
            {"fps": "25/0"},
            {"fps": "abc"},
            {"fps": ""},
            {"fps": "   "},
            {"fps": "25 / 1"},
            {"fps": " 25/1"},
            {"fps": "25/1 "},
            {"fps": "\t25/1"},
            {"fps": "25/1\n"},
            {"fps": 0},
            {"fps": -24},
            {"fps": float("nan")},
            {"fps": float("inf")},
            {"container": "avi"},
            {"container": "mkv"},
            {"container": ""},
            {"include_audio": 1},
            {"timeout": 0},
            {"timeout": -1.0},
            {"timeout": float("nan")},
            {"timeout": float("inf")},
        ],
    )
    def test_invalid_spec_parameters_fail_closed_without_creating_files(
        self,
        tmp_path: Path,
        kwargs: Dict[str, Any],
    ) -> None:
        with pytest.raises(VideoFactoryError):
            create_video_file(tmp_path, **kwargs)
        assert list(tmp_path.iterdir()) == []

    @pytest.mark.parametrize(
        "unsafe_filename",
        [
            "",
            "   ",
            ".",
            "..",
            "../evil.mp4",
            "..\\evil.mp4",
            "nested/evil.mp4",
            "nested\\evil.mp4",
            "evil\x00.mp4",
            "double..dot.mp4",
            "trailing.",
            "wrong_ext.avi",
            "mismatched.mov",
        ],
    )
    def test_unsafe_or_mismatched_filenames_rejected_and_redacted(
        self,
        tmp_path: Path,
        unsafe_filename: str,
    ) -> None:
        with pytest.raises(VideoFactoryError) as exc_info:
            create_video_file(tmp_path, filename=unsafe_filename, container="mp4")
        assert str(tmp_path) not in str(exc_info.value)
        assert "evil" not in str(exc_info.value)
        assert list(tmp_path.iterdir()) == []

    def test_symlink_escape_and_repo_root_write_rejected(self, tmp_path: Path) -> None:
        outside_dir = tmp_path / "outside"
        outside_dir.mkdir()
        work_dir = tmp_path / "work"
        work_dir.mkdir()

        outside_target = outside_dir / "escaped.mp4"
        symlink_in_work = work_dir / "link.mp4"
        symlink_in_work.symlink_to(outside_target)

        with pytest.raises(VideoFactoryError):
            create_video_file(work_dir, filename="link.mp4")
        assert not outside_target.exists()

        repo_root = Path(video_factory.__file__).resolve().parents[2]
        with pytest.raises(VideoFactoryError):
            create_video_file(repo_root, filename="forbidden_root_write.mp4")
        assert not (repo_root / "forbidden_root_write.mp4").exists()

    def test_missing_or_non_executable_ffmpeg_binary_fails_closed(self, tmp_path: Path) -> None:
        missing_bin = tmp_path / "does_not_exist_ffmpeg"
        with pytest.raises(VideoFactoryError) as exc_missing:
            create_video_file(tmp_path, filename="x.mp4", ffmpeg_bin=missing_bin)
        assert str(missing_bin) not in str(exc_missing.value)
        assert not (tmp_path / "x.mp4").exists()

        non_exec = tmp_path / "fake_ffmpeg"
        non_exec.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        non_exec.chmod(0o600)
        with pytest.raises(VideoFactoryError) as exc_non_exec:
            resolve_ffmpeg_binary(non_exec)
        assert str(non_exec) not in str(exc_non_exec.value)

        failing_exec = tmp_path / "failing_ffmpeg"
        failing_exec.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        failing_exec.chmod(0o700)
        with pytest.raises(VideoFactoryError) as exc_fail:
            create_video_file(tmp_path, filename="fail.mp4", ffmpeg_bin=failing_exec)
        assert str(failing_exec) not in str(exc_fail.value)
        assert "fail.mp4" not in str(exc_fail.value)
        assert not (tmp_path / "fail.mp4").exists()

    def test_timeout_and_oserror_do_not_leak_paths_in_exception_chain(
        self,
        tmp_path: Path,
    ) -> None:
        out_dir = tmp_path / "secret_dir_marker"
        out_dir.mkdir()

        slow_bin = tmp_path / "slow_ffmpeg.sh"
        slow_bin.write_text("#!/bin/sh\nsleep 5\n", encoding="utf-8")
        slow_bin.chmod(0o700)
        with pytest.raises(VideoFactoryError) as exc_timeout:
            create_video_file(
                out_dir,
                filename="secret_timeout.mp4",
                ffmpeg_bin=slow_bin,
                timeout=0.1,
            )
        assert exc_timeout.value.__cause__ is None
        assert exc_timeout.value.__context__ is None
        assert "secret" not in str(exc_timeout.value)
        assert str(tmp_path) not in str(exc_timeout.value)
        assert list(out_dir.iterdir()) == []

        enoexec_bin = tmp_path / "invalid_exec_ffmpeg"
        enoexec_bin.write_bytes(b"not-a-valid-binary\x00\x01")
        enoexec_bin.chmod(0o755)
        with pytest.raises(VideoFactoryError) as exc_oserr:
            create_video_file(
                out_dir,
                filename="secret_oserr.mp4",
                ffmpeg_bin=enoexec_bin,
            )
        assert exc_oserr.value.__cause__ is None
        assert exc_oserr.value.__context__ is None
        assert "secret" not in str(exc_oserr.value)
        assert str(tmp_path) not in str(exc_oserr.value)
        assert list(out_dir.iterdir()) == []

        with pytest.raises(VideoFactoryError) as exc_fps:
            parse_fps("not_a_fraction_secret")
        assert exc_fps.value.__cause__ is None
        assert exc_fps.value.__context__ is None
        assert "secret" not in str(exc_fps.value)


class TestOfflineAndDeterminism:
    """Acceptance criterion 5: 100% offline with blocked sockets and byte-level determinism."""

    def test_generation_succeeds_with_socket_completely_blocked(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        def _blocked(*args: object, **kwargs: object) -> object:
            raise RuntimeError("Network access is strictly forbidden in offline mode.")

        monkeypatch.setattr(socket, "socket", _blocked)
        monkeypatch.setattr(socket, "create_connection", _blocked)
        monkeypatch.setattr(socket, "getaddrinfo", _blocked)

        valid_mp4 = create_video_file(
            tmp_path,
            filename="offline_ok.mp4",
            width=160,
            height=120,
            fps="30000/1001",
            duration_s=0.5,
            include_audio=True,
        )
        sensitive_mov = create_video_with_sensitive_metadata(
            tmp_path,
            filename="offline_meta.mov",
            container="mov",
            width=160,
            height=120,
            duration_s=0.5,
            include_audio=False,
        )
        corrupt_trunc = create_corrupt_video_file(
            tmp_path,
            mode="truncated_mp4",
            filename="offline_trunc.mp4",
        )

        assert _run_ffprobe(valid_mp4).returncode == 0
        assert _run_ffprobe(sensitive_mov).returncode == 0
        assert _run_ffprobe(corrupt_trunc).returncode != 0

    def test_bitexact_byte_determinism_across_repeated_runs(self, tmp_path: Path) -> None:
        spec = VideoSpec(
            container="mp4",
            width=160,
            height=120,
            fps="25/1",
            duration_s=0.5,
            include_audio=True,
            audio_volume_db=-23.0,
        )
        first = create_video_file(tmp_path, filename="det_1.mp4", spec=spec)
        second = create_video_file(tmp_path, filename="det_2.mp4", spec=spec)
        assert first.read_bytes() == second.read_bytes()
