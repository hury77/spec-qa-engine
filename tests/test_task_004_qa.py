"""Adversarial QA tests for TASK-004 (synthetic video factory)."""

from __future__ import annotations

import ast
import json
import math
import os
import socket
import stat
import subprocess
import sys
from fractions import Fraction
from pathlib import Path
from typing import Any, Dict, List

import pytest

from tests.fixtures import video_factory as vf
from tests.fixtures.video_factory import (
    VideoFactoryError,
    VideoSpec,
    create_corrupt_video_file,
    create_video_file,
    create_video_with_sensitive_metadata,
    parse_fps,
)

FACTORY_PATH = Path(vf.__file__).resolve()
INIT_PATH = FACTORY_PATH.with_name("__init__.py")
FFPROBE = Path(sys.executable).parent / "ffprobe"
SECRET = "qa_secret_marker_xyz"

pytestmark = pytest.mark.skipif(
    not FFPROBE.exists(), reason="local ffprobe is required"
)


def _probe(path: Path) -> "subprocess.CompletedProcess[bytes]":
    return subprocess.run(
        [str(FFPROBE), "-v", "error", "-print_format", "json",
         "-show_format", "-show_streams", str(path)],
        shell=False, timeout=30, capture_output=True, check=False,
    )


def _probe_json(path: Path) -> Dict[str, Any]:
    proc = _probe(path)
    assert proc.returncode == 0
    return json.loads(proc.stdout.decode("utf-8"))


def _chain_text(exc: BaseException) -> str:
    """Collect every textual trace of an exception and its cause/context chain."""
    parts: List[str] = []
    seen = set()
    cur = exc  # type: Any
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        parts.append(str(cur))
        parts.append(repr(cur))
        parts.extend(repr(a) for a in getattr(cur, "args", ()))
        for attr in ("cmd", "filename", "filename2", "output", "stderr", "stdout"):
            val = getattr(cur, attr, None)
            if val is not None:
                parts.append(repr(val))
        nxt = cur.__cause__ or cur.__context__
        cur = nxt
    return "\n".join(parts)


def _fake_bin(directory: Path, body: str) -> Path:
    script = directory / "fake_ffmpeg.sh"
    script.write_text("#!/bin/sh\n" + body + "\n")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return script


def _listing(directory: Path) -> List[str]:
    return sorted(str(p.relative_to(directory)) for p in directory.rglob("*"))


# ---------------------------------------------------------------------------
# Path safety
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "name",
    ["../evil.mp4", "sub/a.mp4", "a\\b.mp4", "..", ".", "", "   ", "\t\n",
     "a\x00.mp4", "/abs.mp4", "..\\evil.mp4", "a..b.mp4", "name.", "a.avi"],
)
def test_unsafe_filenames_rejected_without_side_effects(tmp_path: Path, name: str) -> None:
    out = tmp_path / "out"
    out.mkdir()
    with pytest.raises(VideoFactoryError):
        create_video_file(out, name)
    assert _listing(tmp_path) == ["out"]
    assert not (tmp_path / "evil.mp4").exists()


@pytest.mark.parametrize("name", ["../evil.mp4", "", ".", "a\x00.mp4"])
def test_corrupt_unsafe_filenames_rejected(tmp_path: Path, name: str) -> None:
    out = tmp_path / "out"
    out.mkdir()
    for mode in ("empty", "random_bytes"):
        with pytest.raises(VideoFactoryError):
            create_corrupt_video_file(out, mode, name)
    assert _listing(tmp_path) == ["out"]


def test_symlink_target_inside_output_dir_not_followed(tmp_path: Path) -> None:
    out = tmp_path / "out"
    out.mkdir()
    outside = tmp_path / "outside.mp4"
    outside.write_bytes(b"ORIGINAL")
    (out / "link.mp4").symlink_to(outside)
    with pytest.raises(VideoFactoryError):
        create_video_file(out, "link.mp4")
    with pytest.raises(VideoFactoryError):
        create_corrupt_video_file(out, "empty", "link.mp4")
    assert outside.read_bytes() == b"ORIGINAL"


def test_dangling_symlink_target_rejected(tmp_path: Path) -> None:
    out = tmp_path / "out"
    out.mkdir()
    (out / "dangling.mp4").symlink_to(tmp_path / "does_not_exist.mp4")
    with pytest.raises(VideoFactoryError):
        create_corrupt_video_file(out, "random_bytes", "dangling.mp4")
    assert not (tmp_path / "does_not_exist.mp4").exists()


def test_symlinked_directory_component_in_filename_impossible(tmp_path: Path) -> None:
    out = tmp_path / "out"
    out.mkdir()
    (out / "d").symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(VideoFactoryError):
        create_video_file(out, "d/x.mp4")
    assert not (tmp_path / "x.mp4").exists()


def test_target_is_existing_directory_rejected(tmp_path: Path) -> None:
    (tmp_path / "dir.mp4").mkdir()
    with pytest.raises(VideoFactoryError):
        create_corrupt_video_file(tmp_path, "empty", "dir.mp4")


@pytest.mark.parametrize("bad", ["", "   ", "a\x00b", 123, None, True, b"x"])
def test_invalid_output_dir_values(bad: Any) -> None:
    with pytest.raises((VideoFactoryError, TypeError)):
        create_video_file(bad)


def test_output_dir_is_a_file_rejected(tmp_path: Path) -> None:
    f = tmp_path / "file.txt"
    f.write_text("x")
    with pytest.raises(VideoFactoryError):
        create_corrupt_video_file(f, "empty")
    assert f.read_text() == "x"


def test_nonexistent_output_dir_stays_within_it(tmp_path: Path) -> None:
    out = tmp_path / "new" / "nested"
    path = create_corrupt_video_file(out, "empty")
    assert path.parent == out.resolve()
    assert _listing(tmp_path) == ["new", "new/nested", "new/nested/corrupt_empty.mp4"]


def test_repo_root_forbidden() -> None:
    root = FACTORY_PATH.parents[2]
    with pytest.raises(VideoFactoryError):
        create_corrupt_video_file(root, "empty")
    assert not (root / "corrupt_empty.mp4").exists()


def test_symlink_to_repo_root_forbidden(tmp_path: Path) -> None:
    root = FACTORY_PATH.parents[2]
    link = tmp_path / "root_link"
    link.symlink_to(root, target_is_directory=True)
    with pytest.raises(VideoFactoryError):
        create_corrupt_video_file(link, "empty")
    assert not (root / "corrupt_empty.mp4").exists()


def test_extension_handling(tmp_path: Path) -> None:
    with pytest.raises(VideoFactoryError):
        create_video_file(tmp_path, "a.mov", container="mp4")
    with pytest.raises(VideoFactoryError):
        create_corrupt_video_file(tmp_path, "empty", "a.mov")
    p = create_corrupt_video_file(tmp_path, "empty", "noext")
    assert p.name == "noext.mp4"
    p = create_corrupt_video_file(tmp_path, "empty", "UP.MP4")
    assert p.name == "UP.MP4"


# ---------------------------------------------------------------------------
# subprocess safety and leakage
# ---------------------------------------------------------------------------

def test_static_subprocess_usage_is_safe() -> None:
    tree = ast.parse(FACTORY_PATH.read_text(encoding="utf-8"))
    calls = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            f = node.func
            if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) \
                    and f.value.id == "subprocess":
                calls.append(node)
    assert calls, "expected a subprocess call"
    for call in calls:
        assert call.func.attr == "run"  # type: ignore[attr-defined]
        kw = {k.arg: k.value for k in call.keywords}
        assert isinstance(kw.get("shell"), ast.Constant) and kw["shell"].value is False
        assert "timeout" in kw and kw["timeout"] is not None
    text = FACTORY_PATH.read_text(encoding="utf-8")
    for banned in ("shell=True", "os.system", "os.popen", "Popen"):
        assert banned not in text


def test_runtime_subprocess_kwargs(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    captured: Dict[str, Any] = {}
    real_run = subprocess.run

    def spy(cmd: Any, *a: Any, **kw: Any) -> Any:
        captured["cmd"] = cmd
        captured["kw"] = kw
        return real_run(cmd, *a, **kw)

    monkeypatch.setattr(vf.subprocess, "run", spy)
    create_video_file(tmp_path, "s.mp4", width=64, height=64, duration_s=0.2)
    assert isinstance(captured["cmd"], list)
    assert captured["kw"].get("shell") is False
    assert captured["kw"]["timeout"] > 0
    assert math.isfinite(captured["kw"]["timeout"])
    for flag in ("-y", "-nostdin", "-hide_banner", "-bitexact"):
        assert flag in captured["cmd"]


@pytest.mark.parametrize("bad", [0, -1, 0.0, -0.5, float("nan"), float("inf"),
                                 float("-inf"), True, False, "1", None])
def test_invalid_timeout_rejected(tmp_path: Path, bad: Any) -> None:
    with pytest.raises(VideoFactoryError):
        create_video_file(tmp_path, "t.mp4", timeout=bad)
    with pytest.raises(VideoFactoryError):
        create_corrupt_video_file(tmp_path, "empty", "t2.mp4", timeout=bad)
    assert _listing(tmp_path) == []


def test_missing_ffmpeg_no_leak(tmp_path: Path) -> None:
    out = tmp_path / "out"
    out.mkdir()
    missing = tmp_path / ("nope_" + SECRET) / "ffmpeg"
    with pytest.raises(VideoFactoryError) as ei:
        create_video_file(out, SECRET + ".mp4", ffmpeg_bin=missing)
    text = _chain_text(ei.value)
    assert SECRET not in text and str(tmp_path) not in text
    assert _listing(out) == []


def test_non_executable_and_directory_ffmpeg(tmp_path: Path) -> None:
    plain = tmp_path / "ffmpeg"
    plain.write_text("x")
    plain.chmod(0o644)
    for cand in (plain, tmp_path, "", "   ", "a\x00b", 5, True):
        with pytest.raises(VideoFactoryError):
            create_video_file(tmp_path / "o", ffmpeg_bin=cand)  # type: ignore[arg-type]
    assert not (tmp_path / "o").exists()


def test_ffmpeg_failure_no_leak_and_cleanup(tmp_path: Path) -> None:
    out = tmp_path / "out"
    out.mkdir()
    script = _fake_bin(tmp_path, 'echo "boom %s $@" >&2\n'
                       'for last; do :; done; echo junk > "$last"\nexit 3' % SECRET)
    with pytest.raises(VideoFactoryError) as ei:
        create_video_file(out, SECRET + ".mp4", ffmpeg_bin=script)
    text = _chain_text(ei.value)
    assert SECRET not in text and str(tmp_path) not in text
    assert _listing(out) == []


def test_ffmpeg_timeout_no_leak_and_cleanup(tmp_path: Path) -> None:
    out = tmp_path / "out"
    out.mkdir()
    script = _fake_bin(tmp_path, 'for last; do :; done; echo junk > "$last"\nsleep 5')
    with pytest.raises(VideoFactoryError) as ei:
        create_video_file(out, SECRET + ".mp4", ffmpeg_bin=script, timeout=0.3)
    text = _chain_text(ei.value)
    assert SECRET not in text, "path/file name leaks through __cause__/__context__"
    assert str(tmp_path) not in text, "path leaks through __cause__/__context__"
    assert _listing(out) == []


def test_ffmpeg_oserror_no_leak(tmp_path: Path) -> None:
    out = tmp_path / "out"
    out.mkdir()
    bad = tmp_path / "bad_ffmpeg"
    bad.write_text("not a script and no shebang \x00\x01")
    bad.chmod(0o755)
    with pytest.raises(VideoFactoryError) as ei:
        create_video_file(out, SECRET + ".mp4", ffmpeg_bin=bad)
    text = _chain_text(ei.value)
    assert SECRET not in text
    assert str(tmp_path) not in text, "path leaks through __cause__/__context__"
    assert _listing(out) == []


def test_ffmpeg_zero_exit_without_output_fails_closed(tmp_path: Path) -> None:
    out = tmp_path / "out"
    out.mkdir()
    script = _fake_bin(tmp_path, "exit 0")
    with pytest.raises(VideoFactoryError):
        create_video_file(out, "x.mp4", ffmpeg_bin=script)
    assert _listing(out) == []


def test_validation_errors_do_not_leak_path(tmp_path: Path) -> None:
    out = tmp_path / ("dir_" + SECRET)
    for kwargs in ({"width": 0}, {"fps": "abc"}, {"container": "avi"},
                   {"duration_s": 0}):
        with pytest.raises(VideoFactoryError) as ei:
            create_video_file(out, SECRET + ".mp4", **kwargs)
        text = _chain_text(ei.value)
        assert str(tmp_path) not in text and SECRET.replace("qa_", "qa_") not in text
    assert not out.exists()


# ---------------------------------------------------------------------------
# Parameter validation
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("field", ["width", "height", "audio_sample_rate", "audio_channels"])
@pytest.mark.parametrize("bad", [True, False, 0, -2, 2.0, float("nan"), "2", None])
def test_integer_fields_reject_bool_and_junk(field: str, bad: Any) -> None:
    with pytest.raises(VideoFactoryError):
        VideoSpec(**{field: bad})


@pytest.mark.parametrize("field", ["duration_s", "audio_volume_db"])
@pytest.mark.parametrize("bad", [True, False, float("nan"), float("inf"),
                                 float("-inf"), "1", None])
def test_float_fields_reject_bool_nan_inf(field: str, bad: Any) -> None:
    with pytest.raises(VideoFactoryError):
        VideoSpec(**{field: bad})


@pytest.mark.parametrize("bad", [0, -1, 0.0, -0.001])
def test_duration_non_positive(bad: Any) -> None:
    with pytest.raises(VideoFactoryError):
        VideoSpec(duration_s=bad)


@pytest.mark.parametrize("w,h", [(321, 240), (320, 241), (1, 1), (3, 5)])
def test_odd_dimensions_rejected_for_yuv420p(w: int, h: int) -> None:
    with pytest.raises(VideoFactoryError):
        VideoSpec(width=w, height=h)


@pytest.mark.parametrize("w,h", [(0, 2), (2, 0), (-2, 2), (2, -2)])
def test_non_positive_dimensions(w: int, h: int) -> None:
    with pytest.raises(VideoFactoryError):
        VideoSpec(width=w, height=h)


@pytest.mark.parametrize(
    "bad",
    ["0/1", "-25/1", "25/0", "nan", "inf", "-inf", "", " ", "abc", "25 /1", " 25/1",
     "25/1 ",
     "25\x00/1", "0", "-1", "1/-25", 0, -25, 0.0, -1.0,
     float("nan"), float("inf"), float("-inf"), True, False, None, [], b"25/1",
     Fraction(0), Fraction(-1, 2), "1/2/3", "0x19"],
)
def test_malicious_fps_rejected(bad: Any) -> None:
    with pytest.raises(VideoFactoryError):
        parse_fps(bad)
    with pytest.raises(VideoFactoryError):
        VideoSpec(fps=bad)


def test_fps_valid_forms() -> None:
    assert parse_fps("25/1") == 25
    assert parse_fps("30000/1001") == Fraction(30000, 1001)
    assert parse_fps(25) == 25
    assert parse_fps(29.97) == Fraction(2997, 100)
    assert vf.format_fps_fraction("50/2") == "25/1"


@pytest.mark.parametrize("c", ["avi", "mkv", "", " mp4", "mp4 ", "mp4\x00", "m p4",
                               None, 1, True, ["mp4"]])
def test_unsupported_container(c: Any) -> None:
    with pytest.raises(VideoFactoryError):
        VideoSpec(container=c)


@pytest.mark.parametrize(
    "meta",
    [{"a\x00b": "v"}, {"a=b": "v"}, {"": "v"}, {" a": "v"}, {"a\nb": "v"},
     {"a": "v\x00"}, {"a": 1}, {1: "v"}, {"a": None}, ["a=b"], "a=b", 5],
)
def test_malicious_metadata_rejected(meta: Any) -> None:
    with pytest.raises(VideoFactoryError):
        VideoSpec(metadata=meta)


@pytest.mark.parametrize("field", ["video_codec", "pix_fmt", "audio_codec"])
@pytest.mark.parametrize("bad", ["", " ", "-f", "x\x00", " libx264", 5, None, True])
def test_codec_tokens_reject_injection(field: str, bad: Any) -> None:
    with pytest.raises(VideoFactoryError):
        VideoSpec(**{field: bad})


def test_spec_is_frozen_and_metadata_immutable() -> None:
    src = {"comment": "a"}
    spec = VideoSpec(metadata=src)
    src["comment"] = "mutated"
    assert spec.metadata["comment"] == "a"  # type: ignore[index]
    with pytest.raises(Exception):
        spec.width = 2  # type: ignore[misc]
    with pytest.raises(TypeError):
        spec.metadata["x"] = "y"  # type: ignore[index]


def test_metadata_value_with_leading_dash_and_equals_is_one_argument(tmp_path: Path) -> None:
    p = create_video_file(tmp_path, "m.mp4", width=64, height=64, duration_s=0.2,
                          include_audio=False, metadata={"comment": "-f x=y -y"})
    tags = _probe_json(p)["format"]["tags"]
    assert tags["comment"] == "-f x=y -y"


def test_factory_param_errors_leave_nothing(tmp_path: Path) -> None:
    out = tmp_path / "out"
    for kwargs in ({"width": True}, {"height": False}, {"duration_s": float("nan")},
                   {"fps": "25/0"}, {"container": "avi"}, {"width": 3},
                   {"metadata": {"a=b": "c"}}):
        with pytest.raises(VideoFactoryError):
            create_video_file(out, "x.mp4", **kwargs)
    assert not out.exists()


def test_sensitive_metadata_helper_rejects_empty_and_bad(tmp_path: Path) -> None:
    with pytest.raises(VideoFactoryError):
        create_video_with_sensitive_metadata(tmp_path, metadata={})
    with pytest.raises(VideoFactoryError):
        create_video_with_sensitive_metadata(tmp_path, metadata={"a\x00": "b"})
    assert _listing(tmp_path) == []


def test_corrupt_param_validation(tmp_path: Path) -> None:
    for kwargs in ({"mode": "nope"}, {"mode": None}, {"mode": ""},
                   {"seed": True}, {"seed": 1.5}, {"size_bytes": 0},
                   {"size_bytes": True}, {"truncate_bytes": 0},
                   {"truncate_bytes": True}):
        kw = dict(kwargs)
        mode = kw.pop("mode", "random_bytes")
        with pytest.raises(VideoFactoryError):
            create_corrupt_video_file(tmp_path, mode, **kw)  # type: ignore[arg-type]
    assert _listing(tmp_path) == []


# ---------------------------------------------------------------------------
# Real ffprobe verification
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("container", ["mp4", "mov"])
@pytest.mark.parametrize("fps", ["25/1", "30000/1001"])
def test_ffprobe_frame_rate_and_geometry(tmp_path: Path, container: str, fps: str) -> None:
    p = create_video_file(tmp_path, "v." + container, container=container,
                          width=64, height=96, fps=fps, duration_s=1.0,
                          include_audio=False)
    data = _probe_json(p)
    vids = [s for s in data["streams"] if s["codec_type"] == "video"]
    assert len(vids) == 1 and not [s for s in data["streams"] if s["codec_type"] == "audio"]
    v = vids[0]
    assert (v["width"], v["height"], v["codec_name"]) == (64, 96, "h264")
    assert Fraction(v["r_frame_rate"]) == Fraction(fps)
    assert Fraction(v["avg_frame_rate"]) == Fraction(fps)


@pytest.mark.parametrize("container", ["mp4", "mov"])
def test_ffprobe_sensitive_tags_present(tmp_path: Path, container: str) -> None:
    p = create_video_with_sensitive_metadata(
        tmp_path, "s." + container, container=container, width=64, height=64,
        duration_s=0.2)
    tags = _probe_json(p)["format"]["tags"]
    for key, val in vf.DEFAULT_SENSITIVE_METADATA.items():
        assert tags.get(key) == val
    assert tags["comment"].startswith("/Users/")


@pytest.mark.parametrize("container", ["mp4", "mov"])
def test_bitwise_determinism(tmp_path: Path, container: str) -> None:
    kw = dict(container=container, width=64, height=64, duration_s=0.3,
              metadata={"comment": "c", "title": "t"})
    a = create_video_file(tmp_path / "a", "x." + container, **kw)  # type: ignore[arg-type]
    b = create_video_file(tmp_path / "b", "x." + container, **kw)  # type: ignore[arg-type]
    assert a.read_bytes() == b.read_bytes()


def test_bitwise_determinism_corrupt_modes(tmp_path: Path) -> None:
    for mode in vf.CORRUPT_MODES:
        a = create_corrupt_video_file(tmp_path / "a", mode)
        b = create_corrupt_video_file(tmp_path / "b", mode)
        assert a.read_bytes() == b.read_bytes()
    r1 = create_corrupt_video_file(tmp_path / "s1", "random_bytes", seed=1)
    r2 = create_corrupt_video_file(tmp_path / "s2", "random_bytes", seed=2)
    assert r1.read_bytes() != r2.read_bytes()


def test_audio_stream_properties(tmp_path: Path) -> None:
    p = create_video_file(tmp_path, "au.mp4", width=64, height=64, duration_s=0.5)
    aud = [s for s in _probe_json(p)["streams"] if s["codec_type"] == "audio"]
    assert len(aud) == 1
    assert (aud[0]["codec_name"], aud[0]["sample_rate"], aud[0]["channels"]) == (
        "aac", "48000", 2)


@pytest.mark.parametrize("mode", ["random_bytes", "truncated_mp4", "empty"])
def test_corrupt_files_fail_ffprobe(tmp_path: Path, mode: str) -> None:
    p = create_corrupt_video_file(tmp_path, mode)
    assert p.suffix == ".mp4" and p.parent == tmp_path.resolve()
    assert _probe(p).returncode != 0
    if mode == "empty":
        assert p.stat().st_size == 0
    else:
        assert p.stat().st_size > 0
    if mode == "truncated_mp4":
        assert b"moov" not in p.read_bytes()


@pytest.mark.parametrize("size", [1, 4, 8, 4096])
def test_random_bytes_sizes_never_valid(tmp_path: Path, size: int) -> None:
    p = create_corrupt_video_file(tmp_path, "random_bytes", size_bytes=size, seed=7)
    assert p.stat().st_size == size
    assert _probe(p).returncode != 0


@pytest.mark.parametrize("trunc", [1, 8, 10**9])
def test_truncated_extreme_truncate_bytes(tmp_path: Path, trunc: int) -> None:
    p = create_corrupt_video_file(tmp_path, "truncated_mp4", truncate_bytes=trunc)
    assert b"moov" not in p.read_bytes()
    assert _probe(p).returncode != 0


# ---------------------------------------------------------------------------
# Isolation and compatibility
# ---------------------------------------------------------------------------

_STDLIB = set(sys.stdlib_module_names) if hasattr(sys, "stdlib_module_names") else {
    "__future__", "math", "os", "random", "subprocess", "sys", "types",
    "dataclasses", "fractions", "pathlib", "typing"}
_FORBIDDEN = {"socket", "urllib", "http", "requests", "ftplib", "smtplib",
              "ssl", "asyncio", "telnetlib", "xmlrpc", "socketserver"}


@pytest.mark.parametrize("path", [FACTORY_PATH, INIT_PATH])
def test_imports_stdlib_only_and_no_network(path: Path) -> None:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        mods: List[str] = []
        if isinstance(node, ast.Import):
            mods = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                continue
            mods = [node.module or ""]
        for m in mods:
            top = m.split(".")[0]
            assert top not in _FORBIDDEN, m
            assert top in _STDLIB or top == "tests", m


@pytest.mark.parametrize("path", [FACTORY_PATH, INIT_PATH])
def test_ast_python39_compatible(path: Path) -> None:
    src = path.read_text(encoding="utf-8")
    tree = ast.parse(src, feature_version=(3, 9))
    assert src.splitlines()[next(
        i for i, ln in enumerate(src.splitlines())
        if ln.startswith("from __future__"))] == "from __future__ import annotations"
    for node in ast.walk(tree):
        assert not isinstance(node, ast.Match) if hasattr(ast, "Match") else True
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
            # runtime-evaluated X | Y unions are forbidden (annotations are lazy)
            pytest.fail("bitwise-or expression found; check for runtime union")


def test_public_api_reexported() -> None:
    import tests.fixtures as pkg

    for name in vf.__all__:
        assert getattr(pkg, name) is getattr(vf, name)
    assert sorted(pkg.__all__) == sorted(vf.__all__)


def test_works_offline_with_blocked_sockets(monkeypatch: pytest.MonkeyPatch,
                                            tmp_path: Path) -> None:
    def blocked(*a: Any, **k: Any) -> Any:
        raise AssertionError("network access attempted")

    monkeypatch.setattr(socket, "socket", blocked)
    monkeypatch.setattr(socket, "create_connection", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)
    create_video_file(tmp_path / "v", "v.mp4", width=64, height=64, duration_s=0.2)
    create_video_with_sensitive_metadata(tmp_path / "m", "m.mov", container="mov",
                                         width=64, height=64, duration_s=0.2)
    for mode in vf.CORRUPT_MODES:
        create_corrupt_video_file(tmp_path / "c", mode, "c_%s.mp4" % mode)


def test_no_stray_files_outside_output_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sandbox = tmp_path / "cwd"
    sandbox.mkdir()
    monkeypatch.chdir(sandbox)
    out = tmp_path / "out"
    create_video_file(out, "a.mp4", width=64, height=64, duration_s=0.2)
    create_corrupt_video_file(out, "truncated_mp4", "t.mp4")
    assert os.listdir(str(sandbox)) == []
    assert sorted(os.listdir(str(out))) == ["a.mp4", "t.mp4"]


def test_overwrites_only_target_file(tmp_path: Path) -> None:
    out = tmp_path / "out"
    out.mkdir()
    keep = out / "keep.txt"
    keep.write_text("keep")
    create_video_file(out, "a.mp4", width=64, height=64, duration_s=0.2)
    create_video_file(out, "a.mp4", width=64, height=64, duration_s=0.2)
    assert keep.read_text() == "keep"
    assert sorted(os.listdir(str(out))) == ["a.mp4", "keep.txt"]
