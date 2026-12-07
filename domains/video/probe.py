"""Offline stdlib-only media inspection wrapper around local ffprobe and ffmpeg.

Invariants:
- Python 3.9+ standard library only (no pydantic, yaml, engine, or network modules).
- Subprocess execution strictly without a shell, with finite positive timeouts.
- Zero path, filename, binary location, or raw stderr leakage in raised exceptions
  or exception cause/context chains.
"""

from __future__ import annotations

import json
import math
import os
import re
import stat
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, NoReturn, Optional, Union

DEFAULT_PROBE_TIMEOUT_S: float = 15.0
DEFAULT_LOUDNESS_TIMEOUT_S: float = 30.0

_EBUR128_HEADER_RE = re.compile(r"\[Parsed_ebur128[^\]]*\]\s*Summary:")
_FLOAT_TOKEN = r"([+-]?(?:\d+(?:\.\d+)?|\.\d+|inf|infinity|nan))"
_INTEGRATED_RE = re.compile(
    r"(?:^|\s)I:\s*" + _FLOAT_TOKEN + r"\s*LUFS\b",
    re.IGNORECASE,
)
_LRA_RE = re.compile(
    r"(?:^|\s)LRA:\s*" + _FLOAT_TOKEN + r"\s*LU\b",
    re.IGNORECASE,
)
_TRUE_PEAK_RE = re.compile(
    r"(?:^|\s)Peak:\s*" + _FLOAT_TOKEN + r"\s*dB(?:FS|TP)?\b",
    re.IGNORECASE,
)


class VideoProbeError(Exception):
    """Redacted base error raised when media probing or loudness inspection fails."""


class VideoProbeTimeoutError(VideoProbeError):
    """Redacted error raised when an ffprobe or ffmpeg subprocess exceeds its timeout."""


class LoudnessProbeError(VideoProbeError):
    """Redacted error raised when ffmpeg EBU R128 loudness measurement fails."""


class LoudnessProbeTimeoutError(LoudnessProbeError, VideoProbeTimeoutError):
    """Redacted error raised when ffmpeg EBU R128 loudness measurement times out."""


def _raise_clean(err: VideoProbeError) -> NoReturn:
    """Raise a redacted VideoProbeError with cleared __cause__ and __context__."""
    err.__cause__ = None
    err.__context__ = None
    raise err


def _validate_finite_optional_float(
    value: Optional[float],
    field_name: str,
) -> Optional[float]:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        _raise_clean(
            LoudnessProbeError(f"{field_name} must be a finite float or None.")
        )
    as_float = float(value)
    if not math.isfinite(as_float):
        _raise_clean(
            LoudnessProbeError(f"{field_name} must be finite when not None.")
        )
    return as_float


@dataclass(frozen=True)
class LoudnessResult:
    """Finite-only EBU R128 loudness metrics; non-finite measurements are None."""

    integrated_lufs: Optional[float]
    lra_lu: Optional[float]
    true_peak_dbtp: Optional[float]

    def __post_init__(self) -> None:
        clean_i = _validate_finite_optional_float(
            self.integrated_lufs, "integrated_lufs"
        )
        clean_lra = _validate_finite_optional_float(self.lra_lu, "lra_lu")
        clean_peak = _validate_finite_optional_float(
            self.true_peak_dbtp, "true_peak_dbtp"
        )
        object.__setattr__(self, "integrated_lufs", clean_i)
        object.__setattr__(self, "lra_lu", clean_lra)
        object.__setattr__(self, "true_peak_dbtp", clean_peak)


def _validate_timeout(
    timeout_s: object,
    param_name: str,
    *,
    error_cls: type = VideoProbeError,
) -> float:
    if isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float)):
        _raise_clean(
            error_cls(f"{param_name} must be a finite positive real number.")
        )
    as_float = float(timeout_s)
    if not math.isfinite(as_float) or as_float <= 0.0:
        _raise_clean(
            error_cls(f"{param_name} must be strictly greater than zero and finite.")
        )
    return as_float


def _resolve_local_binary(
    binary_override: Optional[Union[Path, str]],
    default_name: str,
    *,
    error_cls: type = VideoProbeError,
) -> Path:
    if binary_override is None:
        candidate = Path(sys.executable).parent / default_name
    else:
        if isinstance(binary_override, bool) or not isinstance(
            binary_override, (str, Path)
        ):
            _raise_clean(
                error_cls(f"Configured {default_name} binary path has an invalid type.")
            )
        raw_str = str(binary_override)
        if not raw_str.strip() or "\x00" in raw_str:
            _raise_clean(
                error_cls(f"Configured {default_name} binary path is empty or invalid.")
            )
        candidate = Path(binary_override)

    err_msg: Optional[str] = None
    is_exec = False
    try:
        st = candidate.stat()
        is_reg = stat.S_ISREG(st.st_mode)
        is_exec = is_reg and os.access(candidate, os.X_OK)
    except OSError:
        err_msg = f"Configured {default_name} binary could not be accessed."

    if err_msg is not None:
        _raise_clean(error_cls(err_msg))
    if not is_exec:
        _raise_clean(
            error_cls(
                f"Configured {default_name} binary does not exist or is not executable."
            )
        )
    return candidate


def resolve_ffprobe_binary(
    ffprobe_bin: Optional[Union[Path, str]] = None,
) -> Path:
    """Locate and validate the local ffprobe binary (fail-closed)."""
    return _resolve_local_binary(ffprobe_bin, "ffprobe", error_cls=VideoProbeError)


def resolve_ffmpeg_binary(
    ffmpeg_bin: Optional[Union[Path, str]] = None,
) -> Path:
    """Locate and validate the local ffmpeg binary (fail-closed)."""
    return _resolve_local_binary(ffmpeg_bin, "ffmpeg", error_cls=LoudnessProbeError)


def _validate_target_file(
    file_path: object,
    *,
    error_cls: type = VideoProbeError,
) -> str:
    if isinstance(file_path, bool) or not isinstance(file_path, (str, Path)):
        _raise_clean(error_cls("Input media path must be a str or Path."))

    raw_str = str(file_path)
    if not raw_str or not raw_str.strip() or "\x00" in raw_str:
        _raise_clean(error_cls("Input media path is empty or contains NUL bytes."))

    err_msg: Optional[str] = None
    safe_abs_path: Optional[str] = None
    st_mode = 0
    st_size = 0
    try:
        st = os.stat(raw_str)
        st_mode = st.st_mode
        st_size = st.st_size
        safe_abs_path = os.path.abspath(raw_str)
    except OSError:
        err_msg = "Input media file does not exist or cannot be accessed."

    if err_msg is not None:
        _raise_clean(error_cls(err_msg))
    if not stat.S_ISREG(st_mode):
        _raise_clean(error_cls("Input target is not a regular file."))
    if st_size <= 0:
        _raise_clean(error_cls("Input media file is empty."))
    assert safe_abs_path is not None
    return safe_abs_path


def _reject_json_constant(constant: str) -> NoReturn:
    raise ValueError("Non-finite JSON constant rejected.")


def probe_media(
    file_path: Union[Path, str],
    *,
    ffprobe_bin: Optional[Union[Path, str]] = None,
    timeout_s: float = DEFAULT_PROBE_TIMEOUT_S,
) -> Dict[str, Any]:
    """Inspect container and stream technical metadata offline using local ffprobe."""
    validated_timeout = _validate_timeout(
        timeout_s, "timeout_s", error_cls=VideoProbeError
    )
    ffprobe_path = resolve_ffprobe_binary(ffprobe_bin)
    safe_target = _validate_target_file(file_path, error_cls=VideoProbeError)

    cmd: List[str] = [
        str(ffprobe_path),
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        safe_target,
    ]

    proc: Optional[subprocess.CompletedProcess[bytes]] = None
    subproc_err: Optional[VideoProbeError] = None
    try:
        proc = subprocess.run(
            cmd,
            shell=False,
            timeout=validated_timeout,
            capture_output=True,
            check=False,
        )
    except subprocess.TimeoutExpired:
        subproc_err = VideoProbeTimeoutError("ffprobe execution timed out.")
    except OSError:
        subproc_err = VideoProbeError("Failed to execute ffprobe subprocess.")

    if subproc_err is not None:
        _raise_clean(subproc_err)

    assert proc is not None
    if proc.returncode != 0:
        _raise_clean(VideoProbeError("ffprobe exited with a non-zero status."))

    stdout_text: Optional[str] = None
    decode_failed = False
    try:
        stdout_text = proc.stdout.decode("utf-8")
    except UnicodeDecodeError:
        decode_failed = True

    if decode_failed or stdout_text is None:
        _raise_clean(VideoProbeError("ffprobe stdout was not valid UTF-8."))

    parsed: Any = None
    json_failed = False
    try:
        parsed = json.loads(stdout_text, parse_constant=_reject_json_constant)
    except (ValueError, TypeError):
        json_failed = True

    if json_failed or not isinstance(parsed, dict):
        _raise_clean(
            VideoProbeError("ffprobe returned malformed or non-finite JSON output.")
        )

    raw_format = parsed.get("format", {})
    raw_streams = parsed.get("streams", [])
    if not isinstance(raw_format, dict) or not isinstance(raw_streams, list):
        _raise_clean(
            VideoProbeError("ffprobe JSON output has invalid format or streams schema.")
        )
    if any(not isinstance(item, dict) for item in raw_streams):
        _raise_clean(
            VideoProbeError("ffprobe JSON streams array contains non-object entries.")
        )

    return {
        "format": raw_format,
        "streams": raw_streams,
    }


def _parse_optional_finite_metric(token: str) -> Optional[float]:
    val: Optional[float] = None
    parse_failed = False
    try:
        val = float(token)
    except ValueError:
        parse_failed = True

    if parse_failed or val is None:
        return None
    if not math.isfinite(val):
        return None
    return val


def _is_no_audio_stream_stderr(stderr_text: str) -> bool:
    has_opened_input = "Input #0," in stderr_text
    has_no_stream_match = (
        "matches no streams" in stderr_text
        or "Output file does not contain any stream" in stderr_text
    )
    return has_opened_input and has_no_stream_match


def _parse_ebur128_summary(stderr_text: str) -> Optional[LoudnessResult]:
    header_matches = list(_EBUR128_HEADER_RE.finditer(stderr_text))
    if not header_matches:
        return None
    summary_block = stderr_text[header_matches[-1].start() :]

    i_match = _INTEGRATED_RE.search(summary_block)
    lra_match = _LRA_RE.search(summary_block)
    peak_match = _TRUE_PEAK_RE.search(summary_block)

    if i_match is None:
        return None
    if "Loudness range" in summary_block and lra_match is None:
        return None
    if "True peak" in summary_block and peak_match is None:
        return None

    integrated_val = _parse_optional_finite_metric(i_match.group(1))
    lra_val = (
        _parse_optional_finite_metric(lra_match.group(1))
        if lra_match is not None
        else None
    )
    peak_val = (
        _parse_optional_finite_metric(peak_match.group(1))
        if peak_match is not None
        else None
    )

    return LoudnessResult(
        integrated_lufs=integrated_val,
        lra_lu=lra_val,
        true_peak_dbtp=peak_val,
    )


def measure_loudness(
    file_path: Union[Path, str],
    *,
    ffmpeg_bin: Optional[Union[Path, str]] = None,
    timeout_s: float = DEFAULT_LOUDNESS_TIMEOUT_S,
) -> Optional[LoudnessResult]:
    """Measure EBU R128 integrated loudness, LRA, and true peak offline via ffmpeg.

    Returns None when the opened media container has no audio stream.
    Any non-finite EBU R128 values (such as -inf or nan on digital silence)
    are converted to None inside LoudnessResult.
    """
    validated_timeout = _validate_timeout(
        timeout_s, "timeout_s", error_cls=LoudnessProbeError
    )
    ffmpeg_path = resolve_ffmpeg_binary(ffmpeg_bin)
    safe_target = _validate_target_file(file_path, error_cls=LoudnessProbeError)

    cmd: List[str] = [
        str(ffmpeg_path),
        "-nostdin",
        "-hide_banner",
        "-nostats",
        "-i",
        safe_target,
        "-vn",
        "-sn",
        "-dn",
        "-filter_complex",
        "[0:a:0]ebur128=peak=true[out]",
        "-map",
        "[out]",
        "-map_metadata",
        "-1",
        "-f",
        "null",
        "-",
    ]

    proc: Optional[subprocess.CompletedProcess[bytes]] = None
    subproc_err: Optional[VideoProbeError] = None
    try:
        proc = subprocess.run(
            cmd,
            shell=False,
            timeout=validated_timeout,
            capture_output=True,
            check=False,
        )
    except subprocess.TimeoutExpired:
        subproc_err = LoudnessProbeTimeoutError("ffmpeg loudness analysis timed out.")
    except OSError:
        subproc_err = LoudnessProbeError("Failed to execute ffmpeg subprocess.")

    if subproc_err is not None:
        _raise_clean(subproc_err)

    assert proc is not None
    stderr_text = proc.stderr.decode("utf-8", errors="replace")

    if proc.returncode != 0:
        if _is_no_audio_stream_stderr(stderr_text):
            return None
        _raise_clean(
            LoudnessProbeError("ffmpeg loudness analysis exited with a non-zero status.")
        )

    parsed_summary = _parse_ebur128_summary(stderr_text)
    if parsed_summary is None:
        _raise_clean(
            LoudnessProbeError("ebur128 summary block missing from ffmpeg output.")
        )

    return parsed_summary


__all__ = [
    "DEFAULT_LOUDNESS_TIMEOUT_S",
    "DEFAULT_PROBE_TIMEOUT_S",
    "LoudnessProbeError",
    "LoudnessProbeTimeoutError",
    "LoudnessResult",
    "VideoProbeError",
    "VideoProbeTimeoutError",
    "measure_loudness",
    "probe_media",
    "resolve_ffmpeg_binary",
    "resolve_ffprobe_binary",
]
