"""Deterministic, 100% offline synthetic video fixture generator (TASK-004).

Uses Python 3.9+ stdlib only and local ``.venv/bin/ffmpeg`` without shell
execution or network access.
"""

from __future__ import annotations

import math
import os
import random
import subprocess
import sys
import types
from dataclasses import dataclass, replace
from fractions import Fraction
from pathlib import Path
from typing import Dict, List, Mapping, Optional, Tuple, Union

SUPPORTED_CONTAINERS: Tuple[str, ...] = ("mp4", "mov")
CORRUPT_MODES: Tuple[str, ...] = ("random_bytes", "truncated_mp4", "empty")
DEFAULT_TIMEOUT_S: float = 30.0

DEFAULT_SENSITIVE_METADATA: Mapping[str, str] = types.MappingProxyType(
    {
        "comment": "/Users/editor/Projects/SecretClient_2026/master.prproj",
        "title": "SecretClient_2026_Campaign_Master",
        "artist": "Jane Editor (SecretClient Post-Production)",
        "nle_project_path": "/Users/editor/Projects/SecretClient_2026/Exports/final_cut.mov",
    }
)

_REPO_ROOT: Path = Path(__file__).resolve().parents[2]


class VideoFactoryError(ValueError):
    """Raised when video fixture parameters, paths, or ffmpeg execution fail."""


def _validate_positive_int(value: object, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise VideoFactoryError(
            f"{field_name} must be an integer (boolean is not allowed)."
        )
    if value <= 0:
        raise VideoFactoryError(f"{field_name} must be strictly positive (> 0).")
    return value


def _validate_int(value: object, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise VideoFactoryError(
            f"{field_name} must be an integer (boolean is not allowed)."
        )
    return value


def _validate_positive_float(value: object, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise VideoFactoryError(
            f"{field_name} must be a real number (boolean is not allowed)."
        )
    as_float = float(value)
    if not math.isfinite(as_float) or as_float <= 0.0:
        raise VideoFactoryError(
            f"{field_name} must be a finite number strictly greater than 0."
        )
    return as_float


def _validate_finite_float(value: object, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise VideoFactoryError(
            f"{field_name} must be a real number (boolean is not allowed)."
        )
    as_float = float(value)
    if not math.isfinite(as_float):
        raise VideoFactoryError(f"{field_name} must be a finite number.")
    return as_float


def _validate_token_str(value: object, field_name: str) -> str:
    if not isinstance(value, str):
        raise VideoFactoryError(f"{field_name} must be a string.")
    stripped = value.strip()
    if not stripped or stripped != value or "\x00" in value or value.startswith("-"):
        raise VideoFactoryError(f"{field_name} contains an invalid token value.")
    return value


def parse_fps(fps: Union[str, int, float, Fraction]) -> Fraction:
    """Validate and convert ``fps`` into an exact positive ``Fraction``."""
    if isinstance(fps, bool):
        raise VideoFactoryError("fps must not be a boolean.")

    frac: Fraction
    if isinstance(fps, Fraction):
        frac = fps
    elif isinstance(fps, int):
        frac = Fraction(fps, 1)
    elif isinstance(fps, float):
        if not math.isfinite(fps):
            raise VideoFactoryError("fps float must be finite.")
        frac_float: Optional[Fraction] = None
        try:
            frac_float = Fraction(str(fps))
        except (ValueError, ZeroDivisionError):
            frac_float = None
        if frac_float is None:
            raise VideoFactoryError("fps float could not be converted to Fraction.") from None
        frac = frac_float
    elif isinstance(fps, str):
        if not fps or "\x00" in fps or any(ch.isspace() for ch in fps):
            raise VideoFactoryError("fps string must not be empty or contain whitespace.")
        frac_str: Optional[Fraction] = None
        try:
            frac_str = Fraction(fps)
        except (ValueError, ZeroDivisionError):
            frac_str = None
        if frac_str is None:
            raise VideoFactoryError("fps string is not a valid fraction or number.") from None
        frac = frac_str
    else:
        raise VideoFactoryError("fps must be a str, int, float, or Fraction.")

    if frac <= 0:
        raise VideoFactoryError("fps must be strictly positive (> 0).")
    return frac


def format_fps_fraction(fps: Union[str, int, float, Fraction]) -> str:
    """Return canonical ``N/D`` string representation for ``ffmpeg``."""
    frac = parse_fps(fps)
    return f"{frac.numerator}/{frac.denominator}"


def _validate_container(container: object) -> str:
    if not isinstance(container, str):
        raise VideoFactoryError("container must be a string.")
    if "\x00" in container or container != container.strip() or not container:
        raise VideoFactoryError("container must be 'mp4' or 'mov'.")
    normalized = container.lower()
    if normalized not in SUPPORTED_CONTAINERS:
        raise VideoFactoryError("Unsupported container; allowed values are 'mp4' and 'mov'.")
    return normalized


def _validate_metadata(metadata: Optional[Mapping[str, str]]) -> Optional[Mapping[str, str]]:
    if metadata is None:
        return None
    if not isinstance(metadata, Mapping):
        raise VideoFactoryError("metadata must be a mapping of string keys to string values.")
    cleaned: Dict[str, str] = {}
    for key, val in metadata.items():
        if not isinstance(key, str) or not isinstance(val, str):
            raise VideoFactoryError("metadata keys and values must be strings.")
        if (
            not key
            or key.strip() != key
            or "=" in key
            or "\x00" in key
            or "\n" in key
            or "\r" in key
        ):
            raise VideoFactoryError("metadata contains an invalid tag key.")
        if "\x00" in val:
            raise VideoFactoryError("metadata tag value must not contain NUL bytes.")
        cleaned[key] = val
    return types.MappingProxyType(cleaned)


def _resolve_local_binary(
    binary_override: Optional[Union[str, Path]],
    default_name: str,
) -> Path:
    if binary_override is None:
        # Use Path(sys.executable).parent without .resolve() so venv symlinks
        # keep pointing to .venv/bin/<default_name>.
        candidate = Path(sys.executable).parent / default_name
    else:
        if isinstance(binary_override, bool) or not isinstance(binary_override, (str, Path)):
            raise VideoFactoryError(f"{default_name} binary path must be a str or Path.")
        raw_str = str(binary_override)
        if not raw_str.strip() or "\x00" in raw_str:
            raise VideoFactoryError(f"{default_name} binary path must not be empty.")
        candidate = Path(binary_override)

    access_failed = False
    is_exec = False
    try:
        exists_and_file = candidate.exists() and candidate.is_file()
        is_exec = exists_and_file and os.access(candidate, os.X_OK)
    except OSError:
        access_failed = True

    if access_failed:
        raise VideoFactoryError(
            f"Configured {default_name} binary could not be accessed."
        ) from None

    if not is_exec:
        raise VideoFactoryError(
            f"Configured {default_name} binary does not exist or is not executable."
        )
    return candidate


def resolve_ffmpeg_binary(ffmpeg_bin: Optional[Union[str, Path]] = None) -> Path:
    """Locate and validate the local ``ffmpeg`` executable (fail-closed)."""
    return _resolve_local_binary(ffmpeg_bin, "ffmpeg")


def resolve_ffprobe_binary(ffprobe_bin: Optional[Union[str, Path]] = None) -> Path:
    """Locate and validate the local ``ffprobe`` executable (fail-closed)."""
    return _resolve_local_binary(ffprobe_bin, "ffprobe")


def _validate_and_resolve_output_path(
    output_dir: object,
    filename: Optional[str],
    default_stem: str,
    expected_ext: str,
) -> Path:
    if isinstance(output_dir, bool) or not isinstance(output_dir, (str, Path)):
        raise VideoFactoryError("output_dir must be a str or Path.")
    raw_dir = str(output_dir)
    if not raw_dir.strip() or "\x00" in raw_dir:
        raise VideoFactoryError("output_dir must not be empty or contain NUL bytes.")

    dir_path = Path(output_dir)
    resolved_dir: Optional[Path] = None
    try:
        if dir_path.exists() and not dir_path.is_dir():
            raise VideoFactoryError("output_dir must point to a directory, not a file.")
        resolved_dir = dir_path.resolve()
    except VideoFactoryError:
        raise
    except OSError:
        resolved_dir = None

    if resolved_dir is None:
        raise VideoFactoryError("output_dir could not be resolved.") from None

    if resolved_dir == _REPO_ROOT:
        raise VideoFactoryError(
            "Writing generated video fixtures directly into repository root is forbidden."
        )

    if filename is None:
        final_name = f"{default_stem}.{expected_ext}"
    else:
        if not isinstance(filename, str):
            raise VideoFactoryError("filename must be a string.")
        if (
            not filename
            or not filename.strip()
            or "\x00" in filename
            or "/" in filename
            or "\\" in filename
            or ".." in filename
            or filename in {".", ".."}
            or filename.endswith(".")
        ):
            raise VideoFactoryError("filename contains unsafe or invalid characters.")
        parsed_name = Path(filename)
        if parsed_name.is_absolute() or parsed_name.name != filename:
            raise VideoFactoryError("filename must be a simple file basename.")

        suffix = parsed_name.suffix
        if suffix == "":
            final_name = f"{filename}.{expected_ext}"
        elif suffix.lower() == f".{expected_ext}":
            final_name = filename
        else:
            raise VideoFactoryError("filename extension does not match container format.")

    resolved_target: Optional[Path] = None
    try:
        resolved_dir.mkdir(parents=True, exist_ok=True)
        unlinked_candidate = resolved_dir / final_name
        if unlinked_candidate.is_symlink():
            raise VideoFactoryError("Target output path must not be a symbolic link.")
        resolved_target = unlinked_candidate.resolve()
    except VideoFactoryError:
        raise
    except OSError:
        resolved_target = None

    if resolved_target is None:
        raise VideoFactoryError("Failed to prepare output directory.") from None

    if resolved_target.parent != resolved_dir or resolved_dir not in resolved_target.parents:
        raise VideoFactoryError("Target output path escapes output_dir.")
    if resolved_target.exists() and resolved_target.is_dir():
        raise VideoFactoryError("Target output path points to an existing directory.")

    return resolved_target


@dataclass(frozen=True)
class VideoSpec:
    """Immutable specification for synthetic video generation."""

    container: str = "mp4"
    width: int = 320
    height: int = 240
    fps: Union[str, int, float, Fraction] = "25/1"
    duration_s: float = 0.5
    video_codec: str = "libx264"
    pix_fmt: str = "yuv420p"
    include_audio: bool = True
    audio_codec: str = "aac"
    audio_sample_rate: int = 48000
    audio_channels: int = 2
    audio_volume_db: float = -23.0
    metadata: Optional[Mapping[str, str]] = None

    def __post_init__(self) -> None:
        normalized_container = _validate_container(self.container)
        object.__setattr__(self, "container", normalized_container)

        width = _validate_positive_int(self.width, "width")
        height = _validate_positive_int(self.height, "height")

        video_codec = _validate_token_str(self.video_codec, "video_codec")
        pix_fmt = _validate_token_str(self.pix_fmt, "pix_fmt")

        requires_even_dims = (
            pix_fmt.startswith("yuv420")
            or pix_fmt.startswith("yuv422")
            or video_codec in {"libx264", "libx265", "h264"}
        )
        if requires_even_dims and (width % 2 != 0 or height % 2 != 0):
            raise VideoFactoryError(
                "width and height must be even positive integers for yuv420p / H.264."
            )

        parse_fps(self.fps)
        duration_s = _validate_positive_float(self.duration_s, "duration_s")
        object.__setattr__(self, "duration_s", duration_s)

        if not isinstance(self.include_audio, bool):
            raise VideoFactoryError("include_audio must be a boolean.")

        _validate_token_str(self.audio_codec, "audio_codec")
        _validate_positive_int(self.audio_sample_rate, "audio_sample_rate")
        _validate_positive_int(self.audio_channels, "audio_channels")
        audio_volume_db = _validate_finite_float(self.audio_volume_db, "audio_volume_db")
        object.__setattr__(self, "audio_volume_db", audio_volume_db)

        cleaned_meta = _validate_metadata(self.metadata)
        object.__setattr__(self, "metadata", cleaned_meta)

    @property
    def fps_fraction(self) -> Fraction:
        """Exact ``Fraction`` value of ``fps``."""
        return parse_fps(self.fps)

    @property
    def fps_ffmpeg(self) -> str:
        """Exact ``N/D`` string formatted for ``ffmpeg``."""
        frac = self.fps_fraction
        return f"{frac.numerator}/{frac.denominator}"


def _format_duration(duration_s: float) -> str:
    if duration_s >= 1e-6:
        return f"{duration_s:.6f}"
    return f"{duration_s:.12f}"


def _build_ffmpeg_command(
    ffmpeg_path: Path,
    spec: VideoSpec,
    target_path: Path,
) -> List[str]:
    fps_arg = spec.fps_ffmpeg
    duration_arg = _format_duration(spec.duration_s)

    cmd: List[str] = [
        str(ffmpeg_path),
        "-y",
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        f"color=c=black:s={spec.width}x{spec.height}:r={fps_arg}:d={duration_arg}",
    ]

    if spec.include_audio:
        cmd.extend(
            [
                "-f",
                "lavfi",
                "-i",
                (
                    f"sine=frequency=1000"
                    f":sample_rate={spec.audio_sample_rate}"
                    f":duration={duration_arg}"
                ),
                "-af",
                f"volume={spec.audio_volume_db:.4f}dB",
            ]
        )

    cmd.extend(
        [
            "-c:v",
            spec.video_codec,
        ]
    )
    if spec.video_codec in {"libx264", "libx265"}:
        cmd.extend(["-preset", "ultrafast"])
    cmd.extend(
        [
            "-pix_fmt",
            spec.pix_fmt,
            "-r",
            fps_arg,
            "-threads",
            "1",
        ]
    )

    if spec.include_audio:
        cmd.extend(
            [
                "-c:a",
                spec.audio_codec,
                "-ar",
                str(spec.audio_sample_rate),
                "-ac",
                str(spec.audio_channels),
            ]
        )
    else:
        cmd.append("-an")

    # Apply -bitexact as output flag so codec & muxer produce deterministic bytes.
    cmd.append("-bitexact")

    if spec.metadata:
        for key in sorted(spec.metadata.keys()):
            cmd.extend(["-metadata", f"{key}={spec.metadata[key]}"])
        cmd.extend(["-movflags", "use_metadata_tags"])

    cmd.extend(["-f", spec.container, str(target_path)])
    return cmd


def _cleanup_quietly(path: Path) -> None:
    try:
        if path.exists() and not path.is_dir():
            path.unlink()
    except OSError:
        pass


def _run_ffmpeg_generation(
    ffmpeg_path: Path,
    spec: VideoSpec,
    target_path: Path,
    timeout_s: float,
) -> None:
    cmd = _build_ffmpeg_command(ffmpeg_path, spec, target_path)
    proc: Optional[subprocess.CompletedProcess[bytes]] = None
    exec_error: Optional[str] = None
    try:
        proc = subprocess.run(
            cmd,
            shell=False,
            timeout=timeout_s,
            capture_output=True,
            check=False,
        )
    except subprocess.TimeoutExpired:
        _cleanup_quietly(target_path)
        exec_error = "ffmpeg execution timed out."
    except OSError:
        _cleanup_quietly(target_path)
        exec_error = "Failed to invoke ffmpeg subprocess."

    if exec_error is not None:
        raise VideoFactoryError(exec_error) from None

    assert proc is not None
    if proc.returncode != 0:
        _cleanup_quietly(target_path)
        raise VideoFactoryError(
            f"ffmpeg exited with non-zero status (returncode={proc.returncode})."
        )

    output_valid = False
    try:
        output_valid = (
            target_path.exists()
            and target_path.is_file()
            and target_path.stat().st_size > 0
        )
    except OSError:
        output_valid = False

    if not output_valid:
        _cleanup_quietly(target_path)
        raise VideoFactoryError(
            "ffmpeg completed without producing a non-empty output file."
        ) from None


def create_video_file(
    output_dir: Union[str, Path],
    filename: Optional[Union[str, VideoSpec]] = None,
    *,
    spec: Optional[VideoSpec] = None,
    container: Optional[str] = None,
    width: Optional[int] = None,
    height: Optional[int] = None,
    fps: Optional[Union[str, int, float, Fraction]] = None,
    duration_s: Optional[float] = None,
    video_codec: Optional[str] = None,
    pix_fmt: Optional[str] = None,
    include_audio: Optional[bool] = None,
    audio_codec: Optional[str] = None,
    audio_sample_rate: Optional[int] = None,
    audio_channels: Optional[int] = None,
    audio_volume_db: Optional[float] = None,
    metadata: Optional[Mapping[str, str]] = None,
    ffmpeg_bin: Optional[Union[str, Path]] = None,
    timeout: float = DEFAULT_TIMEOUT_S,
) -> Path:
    """Generate a deterministic synthetic MP4 or MOV video inside ``output_dir``."""
    resolved_filename: Optional[str]
    if isinstance(filename, VideoSpec):
        if spec is not None:
            raise VideoFactoryError("Cannot pass VideoSpec both positionally and via spec=.")
        spec = filename
        resolved_filename = None
    else:
        resolved_filename = filename

    if spec is None:
        base_spec = VideoSpec()
    elif isinstance(spec, VideoSpec):
        base_spec = spec
    else:
        raise VideoFactoryError("spec must be a VideoSpec instance.")

    overrides: Dict[str, object] = {}
    if container is not None:
        overrides["container"] = container
    if width is not None:
        overrides["width"] = width
    if height is not None:
        overrides["height"] = height
    if fps is not None:
        overrides["fps"] = fps
    if duration_s is not None:
        overrides["duration_s"] = duration_s
    if video_codec is not None:
        overrides["video_codec"] = video_codec
    if pix_fmt is not None:
        overrides["pix_fmt"] = pix_fmt
    if include_audio is not None:
        overrides["include_audio"] = include_audio
    if audio_codec is not None:
        overrides["audio_codec"] = audio_codec
    if audio_sample_rate is not None:
        overrides["audio_sample_rate"] = audio_sample_rate
    if audio_channels is not None:
        overrides["audio_channels"] = audio_channels
    if audio_volume_db is not None:
        overrides["audio_volume_db"] = audio_volume_db
    if metadata is not None:
        overrides["metadata"] = metadata

    effective_spec = replace(base_spec, **overrides) if overrides else base_spec
    validated_timeout = _validate_positive_float(timeout, "timeout")
    ffmpeg_path = resolve_ffmpeg_binary(ffmpeg_bin)
    target_path = _validate_and_resolve_output_path(
        output_dir=output_dir,
        filename=resolved_filename,
        default_stem="fixture",
        expected_ext=effective_spec.container,
    )

    _run_ffmpeg_generation(
        ffmpeg_path=ffmpeg_path,
        spec=effective_spec,
        target_path=target_path,
        timeout_s=validated_timeout,
    )
    return target_path


def create_video_with_sensitive_metadata(
    output_dir: Union[str, Path],
    filename: Optional[str] = None,
    *,
    metadata: Optional[Mapping[str, str]] = None,
    spec: Optional[VideoSpec] = None,
    container: Optional[str] = None,
    width: Optional[int] = None,
    height: Optional[int] = None,
    fps: Optional[Union[str, int, float, Fraction]] = None,
    duration_s: Optional[float] = None,
    include_audio: Optional[bool] = None,
    audio_volume_db: Optional[float] = None,
    ffmpeg_bin: Optional[Union[str, Path]] = None,
    timeout: float = DEFAULT_TIMEOUT_S,
) -> Path:
    """Generate a valid MP4/MOV containing sensitive container metadata tags.

    By default injects ``comment``, ``title``, ``artist``, and ``nle_project_path``
    with realistic NLE project paths and client identifiers so raw ``ffprobe``
    exposes them in ``format.tags`` for redaction tests.
    """
    merged_metadata: Dict[str, str] = dict(DEFAULT_SENSITIVE_METADATA)
    if spec is not None:
        if not isinstance(spec, VideoSpec):
            raise VideoFactoryError("spec must be a VideoSpec instance.")
        if spec.metadata:
            merged_metadata.update(spec.metadata)

    if metadata is not None:
        validated_custom = _validate_metadata(metadata)
        if not validated_custom:
            raise VideoFactoryError("metadata must not be empty.")
        merged_metadata.update(validated_custom)

    return create_video_file(
        output_dir=output_dir,
        filename=filename,
        spec=spec,
        container=container,
        width=width,
        height=height,
        fps=fps,
        duration_s=duration_s,
        include_audio=include_audio,
        audio_volume_db=audio_volume_db,
        metadata=merged_metadata,
        ffmpeg_bin=ffmpeg_bin,
        timeout=timeout,
    )


def create_corrupt_video_file(
    output_dir: Union[str, Path],
    mode: str = "random_bytes",
    filename: Optional[str] = None,
    *,
    seed: int = 42,
    size_bytes: int = 256,
    truncate_bytes: Optional[int] = None,
    ffmpeg_bin: Optional[Union[str, Path]] = None,
    timeout: float = DEFAULT_TIMEOUT_S,
) -> Path:
    """Generate a deterministic corrupt ``.mp4`` file for fail-closed tests.

    Supported modes:
    - ``"random_bytes"``: pseudo-random garbage bytes from ``random.Random(seed)``.
    - ``"truncated_mp4"``: prefix of a real MP4 cut before the ``moov`` atom.
    - ``"empty"``: 0-byte ``.mp4`` file.
    """
    if not isinstance(mode, str) or mode not in CORRUPT_MODES:
        raise VideoFactoryError(
            "Unsupported corrupt mode; expected 'random_bytes', 'truncated_mp4', or 'empty'."
        )

    validated_seed = _validate_int(seed, "seed")
    validated_size = _validate_positive_int(size_bytes, "size_bytes")
    validated_truncate: Optional[int] = None
    if truncate_bytes is not None:
        validated_truncate = _validate_positive_int(truncate_bytes, "truncate_bytes")
    validated_timeout = _validate_positive_float(timeout, "timeout")

    ffmpeg_path: Optional[Path] = None
    if mode == "truncated_mp4" or ffmpeg_bin is not None:
        ffmpeg_path = resolve_ffmpeg_binary(ffmpeg_bin)

    target_path = _validate_and_resolve_output_path(
        output_dir=output_dir,
        filename=filename,
        default_stem=f"corrupt_{mode}",
        expected_ext="mp4",
    )

    if mode == "empty":
        empty_write_ok = True
        try:
            target_path.write_bytes(b"")
        except OSError:
            _cleanup_quietly(target_path)
            empty_write_ok = False
        if not empty_write_ok:
            raise VideoFactoryError("Failed to write empty corrupt fixture.") from None
        return target_path

    if mode == "random_bytes":
        rng = random.Random(validated_seed)
        payload = bytes(rng.getrandbits(8) for _ in range(validated_size))
        # Ensure pseudo-random payload cannot accidentally contain valid MP4 atoms.
        if b"moov" in payload or b"ftyp" in payload:
            payload = payload.replace(b"moov", b"\x00\x01\x02\x03").replace(
                b"ftyp", b"\x04\x05\x06\x07"
            )
        random_write_ok = True
        try:
            target_path.write_bytes(payload)
        except OSError:
            _cleanup_quietly(target_path)
            random_write_ok = False
        if not random_write_ok:
            raise VideoFactoryError("Failed to write random_bytes corrupt fixture.") from None
        return target_path

    # mode == "truncated_mp4"
    assert ffmpeg_path is not None
    base_spec = VideoSpec(
        container="mp4",
        width=160,
        height=120,
        fps="25/1",
        duration_s=0.5,
        include_audio=False,
    )
    _run_ffmpeg_generation(
        ffmpeg_path=ffmpeg_path,
        spec=base_spec,
        target_path=target_path,
        timeout_s=validated_timeout,
    )

    try:
        full_bytes = target_path.read_bytes()
        moov_type_offset = full_bytes.find(b"moov")
        if moov_type_offset < 4:
            _cleanup_quietly(target_path)
            raise VideoFactoryError("Generated MP4 layout did not place moov after header.")

        # MP4 box starts 4 bytes before its 4-character box type ('moov').
        moov_box_start = moov_type_offset - 4
        if moov_box_start <= 0:
            _cleanup_quietly(target_path)
            raise VideoFactoryError("Generated MP4 moov offset does not allow safe truncation.")

        if validated_truncate is None:
            cut_len = min(max(64, len(full_bytes) // 4), moov_box_start)
        else:
            cut_len = min(validated_truncate, moov_box_start)

        truncated = full_bytes[:cut_len]
        if not truncated or b"moov" in truncated:
            _cleanup_quietly(target_path)
            raise VideoFactoryError("Failed to truncate MP4 without moov atom.")

        target_path.write_bytes(truncated)
    except VideoFactoryError:
        raise
    except OSError:
        _cleanup_quietly(target_path)
        truncate_io_failed = True
    else:
        truncate_io_failed = False

    if truncate_io_failed:
        raise VideoFactoryError("Failed to truncate generated MP4 fixture.") from None

    return target_path


__all__ = [
    "CORRUPT_MODES",
    "DEFAULT_SENSITIVE_METADATA",
    "DEFAULT_TIMEOUT_S",
    "SUPPORTED_CONTAINERS",
    "VideoFactoryError",
    "VideoSpec",
    "create_corrupt_video_file",
    "create_video_file",
    "create_video_with_sensitive_metadata",
    "format_fps_fraction",
    "parse_fps",
    "resolve_ffmpeg_binary",
    "resolve_ffprobe_binary",
]
