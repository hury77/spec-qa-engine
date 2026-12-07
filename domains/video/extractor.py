"""Offline video domain extractor producing flat, redacted FactSet contracts."""

from __future__ import annotations

import math
import os
import re
import stat
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Any, Dict, FrozenSet, List, Optional, Tuple, Union

from domains.video import probe as _video_probe
from domains.video.probe import (
    DEFAULT_LOUDNESS_TIMEOUT_S,
    DEFAULT_PROBE_TIMEOUT_S,
    LoudnessResult,
    VideoProbeError,
    VideoProbeTimeoutError,
    measure_loudness,
    probe_media,
)
from engine.schema import Domain, FactSet, FactValue

SCHEMA_VERSION: str = "1.0"

_SAFE_FILE_EXT_RE = re.compile(r"^\.[a-z0-9][a-z0-9_-]*$")
_POSITIVE_INT_STR_RE = re.compile(r"^[1-9][0-9]*$")
_RATIONAL_FPS_RE = re.compile(r"^([0-9]+)/([0-9]+)$")
_DECIMAL_FPS_RE = re.compile(r"^(?:[1-9][0-9]*|0)(?:\.[0-9]+)?$")

_FORMAT_ALLOWLIST_ORDER: Tuple[str, ...] = (
    "format_name",
    "duration",
    "size",
    "bit_rate",
    "nb_streams",
)
FORMAT_ALLOWLIST: FrozenSet[str] = frozenset(_FORMAT_ALLOWLIST_ORDER)

_STREAM_ALLOWLIST_ORDER: Tuple[str, ...] = (
    "index",
    "codec_type",
    "codec_name",
    "profile",
    "pix_fmt",
    "width",
    "height",
    "r_frame_rate",
    "avg_frame_rate",
    "duration",
    "bit_rate",
    "field_order",
    "color_space",
    "color_primaries",
    "color_transfer",
    "sample_rate",
    "channels",
    "channel_layout",
)
STREAM_ALLOWLIST: FrozenSet[str] = frozenset(_STREAM_ALLOWLIST_ORDER)

_OPTIONAL_VIDEO_STR_FIELDS: Tuple[str, ...] = (
    "field_order",
    "color_space",
    "color_primaries",
    "color_transfer",
)

_ORIG_PROBE_MEDIA = probe_media
_ORIG_MEASURE_LOUDNESS = measure_loudness


def _validate_config_timeout(value: object, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(
            f"{field_name} must be a finite positive real number (bool is forbidden)."
        )
    as_float = float(value)
    if not math.isfinite(as_float) or as_float <= 0.0:
        raise ValueError(f"{field_name} must be finite and strictly greater than 0.")
    return as_float


def _validate_optional_binary_path(
    value: Optional[Union[Path, str]],
    field_name: str,
) -> Optional[Union[Path, str]]:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (str, Path)):
        raise ValueError(f"{field_name} must be a str, Path, or None.")
    raw = str(value)
    if not raw or not raw.strip() or "\x00" in raw:
        raise ValueError(f"{field_name} must not be empty or contain NUL bytes.")
    return value


@dataclass(frozen=True)
class VideoExtractorConfig:
    """Immutable configuration for VideoExtractor."""

    measure_loudness: bool = True
    ffprobe_bin: Optional[Union[Path, str]] = None
    ffmpeg_bin: Optional[Union[Path, str]] = None
    probe_timeout_s: float = DEFAULT_PROBE_TIMEOUT_S
    loudness_timeout_s: float = DEFAULT_LOUDNESS_TIMEOUT_S

    def __post_init__(self) -> None:
        if not isinstance(self.measure_loudness, bool):
            raise ValueError("measure_loudness must be a boolean.")
        _validate_optional_binary_path(self.ffprobe_bin, "ffprobe_bin")
        _validate_optional_binary_path(self.ffmpeg_bin, "ffmpeg_bin")
        clean_probe_timeout = _validate_config_timeout(
            self.probe_timeout_s, "probe_timeout_s"
        )
        clean_loudness_timeout = _validate_config_timeout(
            self.loudness_timeout_s, "loudness_timeout_s"
        )
        object.__setattr__(self, "probe_timeout_s", clean_probe_timeout)
        object.__setattr__(self, "loudness_timeout_s", clean_loudness_timeout)


def _extract_safe_extension(raw_path: str) -> str:
    """Extract normalized lowercase leading-dot extension without basename/path leakage."""
    normalized = raw_path.replace("\\", "/")
    basename = normalized.rsplit("/", 1)[-1]
    if not basename or basename in {".", ".."}:
        return ""
    ext = Path(basename).suffix.lower()
    if not ext or not _SAFE_FILE_EXT_RE.fullmatch(ext):
        return ""
    return ext


def _is_finite_json_scalar(value: Any) -> bool:
    if isinstance(value, bool):
        return True
    if isinstance(value, (int, str)):
        return True
    if isinstance(value, float):
        return math.isfinite(value)
    return False


def _build_allowlisted_raw_probe(probe_data: Dict[str, Any]) -> Dict[str, Any]:
    """Construct redacted raw_probe from scratch using strict technical allowlists."""
    raw_format = probe_data.get("format")
    sanitized_format: Dict[str, Any] = {}
    if isinstance(raw_format, dict):
        for key in _FORMAT_ALLOWLIST_ORDER:
            if key in raw_format:
                val = raw_format[key]
                if _is_finite_json_scalar(val):
                    sanitized_format[key] = val

    raw_streams = probe_data.get("streams")
    sanitized_streams: List[Dict[str, Any]] = []
    if isinstance(raw_streams, list):
        for stream in raw_streams:
            if not isinstance(stream, dict):
                continue
            clean_stream: Dict[str, Any] = {}
            for key in _STREAM_ALLOWLIST_ORDER:
                if key in stream:
                    val = stream[key]
                    if _is_finite_json_scalar(val):
                        clean_stream[key] = val
            sanitized_streams.append(clean_stream)

    return {
        "format": sanitized_format,
        "streams": sanitized_streams,
    }


def _clean_non_empty_str(value: Any) -> Optional[str]:
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    if not stripped or stripped.lower() == "n/a":
        return None
    return stripped


def _parse_positive_int(value: Any) -> Optional[int]:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, str):
        stripped = value.strip()
        if _POSITIVE_INT_STR_RE.fullmatch(stripped):
            parsed = int(stripped)
            return parsed if parsed > 0 else None
    return None


def _parse_positive_finite_float(value: Any) -> Optional[float]:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        as_float = float(value)
        return as_float if math.isfinite(as_float) and as_float > 0.0 else None
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped or stripped.lower() in {
            "n/a",
            "nan",
            "+nan",
            "-nan",
            "inf",
            "+inf",
            "-inf",
            "infinity",
            "+infinity",
            "-infinity",
        }:
            return None
        parsed: Optional[float] = None
        try:
            parsed = float(stripped)
        except ValueError:
            parsed = None
        if parsed is not None and math.isfinite(parsed) and parsed > 0.0:
            return parsed
    return None


def _parse_canonical_fps(value: Any) -> Optional[str]:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return f"{value}/1" if value > 0 else None
    if isinstance(value, float):
        if not math.isfinite(value) or value <= 0.0:
            return None
        frac_float: Optional[Fraction] = None
        try:
            frac_float = Fraction(str(value))
        except (ValueError, ZeroDivisionError):
            frac_float = None
        if frac_float is not None and frac_float > 0:
            return f"{frac_float.numerator}/{frac_float.denominator}"
        return None
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return None
        rat_match = _RATIONAL_FPS_RE.fullmatch(stripped)
        if rat_match is not None:
            num = int(rat_match.group(1))
            den = int(rat_match.group(2))
            if num <= 0 or den <= 0:
                return None
            frac = Fraction(num, den)
            return f"{frac.numerator}/{frac.denominator}"
        if _DECIMAL_FPS_RE.fullmatch(stripped):
            frac_dec = Fraction(stripped)
            if frac_dec > 0:
                return f"{frac_dec.numerator}/{frac_dec.denominator}"
    return None


def _build_fail_closed_fact_set(
    *,
    file_extension: str,
    file_size_bytes: int,
    error_message: str,
) -> FactSet:
    return FactSet(
        schema_version=SCHEMA_VERSION,
        domain=Domain.VIDEO,
        file_extension=file_extension,
        file_size_bytes=file_size_bytes,
        facts={},
        raw_probe={},
        extraction_errors=[error_message],
    )


class VideoExtractor:
    """Offline DomainExtractor implementation for video assets."""

    def __init__(self, config: Optional[VideoExtractorConfig] = None) -> None:
        if config is not None and not isinstance(config, VideoExtractorConfig):
            raise TypeError("config must be an instance of VideoExtractorConfig or None.")
        self._config = config if config is not None else VideoExtractorConfig()

    @property
    def config(self) -> VideoExtractorConfig:
        """Active immutable extractor configuration."""
        return self._config

    @property
    def domain(self) -> Domain:
        """Target domain supported by this extractor."""
        return Domain.VIDEO

    def extract(self, file_path: Union[Path, str]) -> FactSet:
        """Inspect a local video file offline and return a flat, redacted FactSet."""
        if isinstance(file_path, bool) or not isinstance(file_path, (str, Path)):
            return _build_fail_closed_fact_set(
                file_extension="",
                file_size_bytes=0,
                error_message="INVALID_INPUT: Input path must be a str or Path.",
            )

        raw_str = str(file_path)
        if not raw_str or not raw_str.strip() or "\x00" in raw_str:
            return _build_fail_closed_fact_set(
                file_extension="",
                file_size_bytes=0,
                error_message="INVALID_PATH: Input path is empty or contains invalid characters.",
            )

        candidate_ext = _extract_safe_extension(raw_str)

        stat_failed = False
        st_mode = 0
        st_size = 0
        try:
            st = os.stat(raw_str)
            st_mode = st.st_mode
            st_size = st.st_size
        except OSError:
            stat_failed = True

        if stat_failed:
            return _build_fail_closed_fact_set(
                file_extension=candidate_ext,
                file_size_bytes=0,
                error_message="FILE_NOT_FOUND: Input media file does not exist or cannot be accessed.",
            )

        if not stat.S_ISREG(st_mode):
            return _build_fail_closed_fact_set(
                file_extension="",
                file_size_bytes=0,
                error_message="NOT_A_FILE: Input target is not a regular file.",
            )

        file_size_bytes = st_size if st_size >= 0 else 0
        if file_size_bytes == 0:
            return _build_fail_closed_fact_set(
                file_extension=candidate_ext,
                file_size_bytes=0,
                error_message="EMPTY_FILE: Input media file is empty (0 bytes).",
            )

        active_probe_fn = (
            probe_media
            if probe_media is not _ORIG_PROBE_MEDIA
            else _video_probe.probe_media
        )
        probe_data: Optional[Dict[str, Any]] = None
        probe_error_msg: Optional[str] = None
        try:
            probe_data = active_probe_fn(
                file_path,
                ffprobe_bin=self._config.ffprobe_bin,
                timeout_s=self._config.probe_timeout_s,
            )
        except VideoProbeTimeoutError:
            probe_error_msg = "PROBE_TIMEOUT: Media probe timed out."
        except VideoProbeError:
            probe_error_msg = "PROBE_ERROR: Media probe failed."
        except Exception:
            probe_error_msg = "PROBE_UNEXPECTED_ERROR: Unexpected media probe failure."

        if probe_error_msg is not None or not isinstance(probe_data, dict):
            return _build_fail_closed_fact_set(
                file_extension=candidate_ext,
                file_size_bytes=file_size_bytes,
                error_message=probe_error_msg
                or "PROBE_ERROR: Media probe returned an invalid structure.",
            )

        raw_format = probe_data.get("format")
        format_dict: Dict[str, Any] = raw_format if isinstance(raw_format, dict) else {}
        raw_streams = probe_data.get("streams")
        streams_list: List[Dict[str, Any]] = (
            [s for s in raw_streams if isinstance(s, dict)]
            if isinstance(raw_streams, list)
            else []
        )

        video_stream: Optional[Dict[str, Any]] = None
        audio_stream: Optional[Dict[str, Any]] = None
        for stream in streams_list:
            codec_type = stream.get("codec_type")
            if codec_type == "video" and video_stream is None:
                video_stream = stream
            elif codec_type == "audio" and audio_stream is None:
                audio_stream = stream

        if video_stream is None and audio_stream is None:
            return _build_fail_closed_fact_set(
                file_extension=candidate_ext,
                file_size_bytes=file_size_bytes,
                error_message="NO_MEDIA_STREAMS: Container contains no video or audio streams.",
            )

        facts: Dict[str, FactValue] = {}
        extraction_errors: List[str] = []

        container_fmt = _clean_non_empty_str(format_dict.get("format_name"))
        if container_fmt is not None:
            facts["container.format"] = container_fmt

        if video_stream is not None:
            v_codec = _clean_non_empty_str(video_stream.get("codec_name"))
            if v_codec is not None:
                facts["video.codec"] = v_codec

            v_profile = _clean_non_empty_str(video_stream.get("profile"))
            if v_profile is not None:
                facts["video.profile"] = v_profile

            v_pix_fmt = _clean_non_empty_str(video_stream.get("pix_fmt"))
            if v_pix_fmt is not None:
                facts["video.pix_fmt"] = v_pix_fmt

            width = _parse_positive_int(video_stream.get("width"))
            height = _parse_positive_int(video_stream.get("height"))
            if width is not None:
                facts["video.width"] = width
            if height is not None:
                facts["video.height"] = height
            if width is not None and height is not None:
                facts["video.resolution"] = f"{width}x{height}"
                divisor = math.gcd(width, height)
                facts["video.aspect_ratio"] = f"{width // divisor}:{height // divisor}"

            fps_str = _parse_canonical_fps(video_stream.get("avg_frame_rate"))
            if fps_str is None:
                fps_str = _parse_canonical_fps(video_stream.get("r_frame_rate"))
            if fps_str is not None:
                facts["video.fps"] = fps_str

            duration_s = _parse_positive_finite_float(video_stream.get("duration"))
            if duration_s is None:
                duration_s = _parse_positive_finite_float(format_dict.get("duration"))
            if duration_s is not None:
                facts["video.duration_s"] = duration_s

            v_bps = _parse_positive_finite_float(video_stream.get("bit_rate"))
            if v_bps is not None:
                v_kbps = v_bps / 1000.0
                if math.isfinite(v_kbps) and v_kbps > 0.0:
                    facts["video.bitrate_kbps"] = v_kbps

            for opt_key in _OPTIONAL_VIDEO_STR_FIELDS:
                opt_val = _clean_non_empty_str(video_stream.get(opt_key))
                if opt_val is not None:
                    facts[f"video.{opt_key}"] = opt_val

        audio_present = audio_stream is not None
        facts["audio.present"] = audio_present

        if audio_stream is not None:
            a_codec = _clean_non_empty_str(audio_stream.get("codec_name"))
            if a_codec is not None:
                facts["audio.codec"] = a_codec

            sample_rate = _parse_positive_int(audio_stream.get("sample_rate"))
            if sample_rate is not None:
                facts["audio.sample_rate_hz"] = sample_rate

            channels = _parse_positive_int(audio_stream.get("channels"))
            if channels is not None:
                facts["audio.channels"] = channels

            a_bps = _parse_positive_finite_float(audio_stream.get("bit_rate"))
            if a_bps is not None:
                a_kbps = a_bps / 1000.0
                if math.isfinite(a_kbps) and a_kbps > 0.0:
                    facts["audio.bitrate_kbps"] = a_kbps

            if self._config.measure_loudness:
                active_loudness_fn = (
                    measure_loudness
                    if measure_loudness is not _ORIG_MEASURE_LOUDNESS
                    else _video_probe.measure_loudness
                )
                loudness: Optional[LoudnessResult] = None
                loudness_err: Optional[str] = None
                try:
                    loudness = active_loudness_fn(
                        file_path,
                        ffmpeg_bin=self._config.ffmpeg_bin,
                        timeout_s=self._config.loudness_timeout_s,
                    )
                except VideoProbeTimeoutError:
                    loudness_err = "LOUDNESS_TIMEOUT: Loudness measurement timed out."
                except VideoProbeError:
                    loudness_err = "LOUDNESS_ERROR: Loudness measurement failed."
                except Exception:
                    loudness_err = (
                        "LOUDNESS_UNEXPECTED_ERROR: Unexpected loudness measurement failure."
                    )

                if loudness_err is not None:
                    extraction_errors.append(loudness_err)
                elif isinstance(loudness, LoudnessResult):
                    if (
                        loudness.integrated_lufs is not None
                        and not isinstance(loudness.integrated_lufs, bool)
                        and math.isfinite(loudness.integrated_lufs)
                    ):
                        facts["audio.loudness.integrated"] = float(
                            loudness.integrated_lufs
                        )
                    if (
                        loudness.lra_lu is not None
                        and not isinstance(loudness.lra_lu, bool)
                        and math.isfinite(loudness.lra_lu)
                    ):
                        facts["audio.loudness.lra"] = float(loudness.lra_lu)
                    if (
                        loudness.true_peak_dbtp is not None
                        and not isinstance(loudness.true_peak_dbtp, bool)
                        and math.isfinite(loudness.true_peak_dbtp)
                    ):
                        facts["audio.true_peak_db"] = float(loudness.true_peak_dbtp)

        raw_probe = _build_allowlisted_raw_probe(probe_data)

        return FactSet(
            schema_version=SCHEMA_VERSION,
            domain=Domain.VIDEO,
            file_extension=candidate_ext,
            file_size_bytes=file_size_bytes,
            facts=facts,
            raw_probe=raw_probe,
            extraction_errors=extraction_errors,
        )


__all__ = [
    "FORMAT_ALLOWLIST",
    "SCHEMA_VERSION",
    "STREAM_ALLOWLIST",
    "VideoExtractor",
    "VideoExtractorConfig",
]
