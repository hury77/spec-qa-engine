"""Independent adversarial QA tests for TASK-003 (verdict aggregation, flags, QAEngine)."""

from __future__ import annotations

import ast
import itertools
import socket
import subprocess
import sys
import textwrap
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Union

import pytest

import engine
from engine import (
    BLOCKING_FLAGS,
    CheckResult,
    CheckSource,
    CheckStatus,
    Domain,
    DomainExtractor,
    FactSet,
    Flag,
    OrderContext,
    Profile,
    ProfileRegistry,
    QAEngine,
    RuleStrength,
    RuntimeSpecContext,
    VerdictStatus,
    add_calendar_months,
    aggregate_verdict,
    build_error_verdict,
    build_no_profile_verdict,
    build_not_applicable_verdict,
    collect_profile_flags,
    load_profile_from_bytes,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
SHA_A = "a" * 64
SHA_B = "b" * 64
SHA_HEX_MIXED = "AbCdEf0123456789" * 4
SECRET = "/Users/alice/secret_campaign/spot_final.mov"
URL = "https://publisher.example/spec"


# --------------------------------------------------------------------------- helpers


def _yaml(
    *,
    profile_id: str = "qa.video.p",
    domain: str = "video",
    url: Optional[str] = URL,
    files: Sequence[Any] = (),
    reviewed_on: str = "2026-01-15",
    valid_months: int = 6,
    extra_rules: str = "",
) -> bytes:
    url_literal = "null" if url is None else '"%s"' % url
    if files:
        files_block = "\n".join(
            '    - name: "%s"\n      sha256: "%s"' % (n, s) for n, s in files
        )
        files_block = "  files:\n" + files_block
    else:
        files_block = "  files: []"
    return textwrap.dedent(
        """\
        profile_id: "{pid}"
        domain: "{domain}"
        version: "1.0.0"
        description: "qa profile"
        source:
          url: {url}
        {files}
        review:
          reviewed_by: "qa"
          reviewed_on: "{ro}"
          valid_months: {vm}
        rules:
          video.codec:
            equals: "h264"
            on_missing: "fail"
        {extra}
        """
    ).format(
        pid=profile_id,
        domain=domain,
        url=url_literal,
        files=files_block.replace("\n", "\n"),
        ro=reviewed_on,
        vm=valid_months,
        extra=extra_rules,
    ).encode("utf-8")


def _profile(**kwargs: Any) -> Profile:
    return load_profile_from_bytes(_yaml(**kwargs)).profile


def _registry(tmp_path: Path, *blobs: bytes) -> ProfileRegistry:
    directory = tmp_path / "profiles"
    directory.mkdir(parents=True, exist_ok=True)
    for index, blob in enumerate(blobs):
        (directory / ("p%d.yaml" % index)).write_bytes(blob)
    return ProfileRegistry.from_directories([directory])


def _fact_set(
    *,
    domain: Domain = Domain.VIDEO,
    facts: Optional[Dict[str, Any]] = None,
    errors: Optional[List[str]] = None,
) -> FactSet:
    return FactSet(
        schema_version="1.0",
        domain=domain,
        file_extension=".mp4",
        file_size_bytes=1,
        facts={"video.codec": "h264"} if facts is None else facts,
        raw_probe={},
        extraction_errors=errors or [],
    )


def _check(rule_id: str, status: CheckStatus) -> CheckResult:
    return CheckResult(
        rule_id=rule_id,
        status=status,
        strength=RuleStrength.REQUIRED,
        source=CheckSource.SPEC,
        measured=None,
        required=None,
        message="m",
    )


class _Extractor:
    domain = Domain.VIDEO

    def __init__(self, handler: Any) -> None:
        self.handler = handler
        self.calls = 0

    def extract(self, file_path: Union[Path, str]) -> Any:
        self.calls += 1
        return self.handler(file_path)


# --------------------------------------------------------------------------- add_calendar_months


class TestAddCalendarMonths:
    @pytest.mark.parametrize(
        "start,months,expected",
        [
            (date(2024, 1, 31), 1, date(2024, 2, 29)),
            (date(2023, 1, 31), 1, date(2023, 2, 28)),
            (date(2024, 2, 29), 12, date(2025, 2, 28)),
            (date(2024, 2, 29), 48, date(2028, 2, 29)),
            (date(2024, 2, 29), 1, date(2024, 3, 29)),
            (date(2025, 11, 15), 3, date(2026, 2, 15)),
            (date(2025, 12, 31), 1, date(2026, 1, 31)),
            (date(2025, 12, 31), 2, date(2026, 2, 28)),
            (date(2025, 1, 1), 12, date(2026, 1, 1)),
            (date(2025, 1, 31), 13, date(2026, 2, 28)),
            (date(2026, 5, 31), 1, date(2026, 6, 30)),
            (date(1900, 1, 31), 1, date(1900, 2, 28)),  # 1900 is not a leap year
            (date(2000, 1, 31), 1, date(2000, 2, 29)),  # 2000 is a leap year
            (date(2025, 3, 31), 12000, date(3025, 3, 31)),
        ],
    )
    def test_clamping_and_rollover(self, start: date, months: int, expected: date) -> None:
        assert add_calendar_months(start, months) == expected

    def test_rejects_datetime_start(self) -> None:
        with pytest.raises(TypeError):
            add_calendar_months(datetime(2024, 1, 31, 12, 0), 1)  # type: ignore[arg-type]

    @pytest.mark.parametrize("bad_start", [None, "2024-01-31", 20240131, 1.5])
    def test_rejects_non_date_start(self, bad_start: Any) -> None:
        with pytest.raises(TypeError):
            add_calendar_months(bad_start, 1)

    @pytest.mark.parametrize("flag", [True, False])
    def test_rejects_bool_months(self, flag: bool) -> None:
        with pytest.raises((TypeError, ValueError)):
            add_calendar_months(date(2024, 1, 1), flag)

    @pytest.mark.parametrize("bad", [0, -1, -12])
    def test_rejects_non_positive_months(self, bad: int) -> None:
        with pytest.raises(ValueError):
            add_calendar_months(date(2024, 1, 1), bad)

    @pytest.mark.parametrize("bad", [1.0, "1", None, 1.5])
    def test_rejects_non_int_months(self, bad: Any) -> None:
        with pytest.raises(TypeError):
            add_calendar_months(date(2024, 1, 1), bad)

    def test_overflow_is_value_error_not_overflow(self) -> None:
        with pytest.raises(ValueError):
            add_calendar_months(date(9999, 12, 31), 1)
        with pytest.raises(ValueError):
            add_calendar_months(date(2024, 1, 1), 10**9)

    def test_result_is_plain_date(self) -> None:
        result = add_calendar_months(date(2024, 1, 31), 1)
        assert type(result) is date


# --------------------------------------------------------------------------- collect_profile_flags


class TestExpiry:
    def test_expiry_day_is_still_valid(self) -> None:
        p = _profile(url=None, reviewed_on="2026-01-31", valid_months=1)  # expiry 2026-02-28
        assert collect_profile_flags(p, date(2026, 2, 28)) == []
        assert collect_profile_flags(p, date(2026, 2, 27)) == []

    def test_day_after_expiry_is_expired(self) -> None:
        p = _profile(url=None, reviewed_on="2026-01-31", valid_months=1)
        assert collect_profile_flags(p, date(2026, 3, 1)) == [Flag.PROFILE_EXPIRED]

    def test_leap_expiry_boundary(self) -> None:
        p = _profile(url=None, reviewed_on="2024-01-31", valid_months=1)  # 2024-02-29
        assert collect_profile_flags(p, date(2024, 2, 29)) == []
        assert collect_profile_flags(p, date(2024, 3, 1)) == [Flag.PROFILE_EXPIRED]

    def test_future_review_date_is_not_expired(self) -> None:
        p = _profile(url=None, reviewed_on="2030-01-01", valid_months=1)
        assert collect_profile_flags(p, date(2026, 1, 1)) == []

    @pytest.mark.parametrize(
        "bad", [datetime(2026, 1, 1), datetime(2026, 1, 1, 5, 5), "2026-01-01", None, 20260101]
    )
    def test_rejects_non_date_evaluation_date(self, bad: Any) -> None:
        with pytest.raises(TypeError):
            collect_profile_flags(_profile(), bad)

    def test_rejects_non_profile_and_bad_context(self) -> None:
        with pytest.raises(TypeError):
            collect_profile_flags({"x": 1}, date(2026, 1, 1))  # type: ignore[arg-type]
        with pytest.raises(TypeError):
            collect_profile_flags(_profile(), date(2026, 1, 1), {"observed_url": "x"})  # type: ignore[arg-type]


class TestStaleVsUnverifiedMatrix:
    EVAL = date(2026, 2, 1)  # profile reviewed 2026-01-15 +6 -> valid

    def _flags(self, profile: Profile, ctx: Optional[RuntimeSpecContext]) -> List[Flag]:
        return collect_profile_flags(profile, self.EVAL, ctx)

    def test_no_source_at_all_never_flags(self) -> None:
        for url in (None, ""):
            p = _profile(url=url)
            assert self._flags(p, None) == []
            assert self._flags(p, RuntimeSpecContext()) == []

    def test_no_source_with_observed_url_is_stale(self) -> None:
        p = _profile(url=None)
        assert self._flags(p, RuntimeSpecContext(observed_url=URL)) == [Flag.PROFILE_STALE]

    @pytest.mark.parametrize("url", [None, ""])
    def test_empty_profile_url_vs_observed_empty_is_neutral(self, url: Optional[str]) -> None:
        p = _profile(url=url)
        assert self._flags(p, RuntimeSpecContext(observed_url="")) == []
        assert self._flags(p, RuntimeSpecContext(observed_url=None)) == []

    def test_url_defined_no_context_is_unverified_only(self) -> None:
        assert self._flags(_profile(), None) == [Flag.SPEC_HASH_UNVERIFIED]

    def test_url_defined_empty_context_is_unverified_only(self) -> None:
        assert self._flags(_profile(), RuntimeSpecContext()) == [Flag.SPEC_HASH_UNVERIFIED]

    def test_url_defined_observed_empty_string_is_unverified_not_stale(self) -> None:
        got = self._flags(_profile(), RuntimeSpecContext(observed_url=""))
        assert Flag.PROFILE_STALE not in got
        assert got == [Flag.SPEC_HASH_UNVERIFIED]

    def test_url_match_is_clean(self) -> None:
        assert self._flags(_profile(), RuntimeSpecContext(observed_url=URL)) == []

    def test_url_mismatch_is_stale_without_unverified(self) -> None:
        got = self._flags(_profile(), RuntimeSpecContext(observed_url=URL + "/"))
        assert got == [Flag.PROFILE_STALE]

    def test_url_mismatch_case_sensitive(self) -> None:
        got = self._flags(_profile(), RuntimeSpecContext(observed_url=URL.upper()))
        assert Flag.PROFILE_STALE in got

    def test_files_only_no_context_is_unverified(self) -> None:
        p = _profile(url=None, files=[("a.pdf", SHA_A)])
        assert self._flags(p, None) == [Flag.SPEC_HASH_UNVERIFIED]

    def test_files_hash_match_clean(self) -> None:
        p = _profile(url=None, files=[("a.pdf", SHA_A)])
        ctx = RuntimeSpecContext(observed_file_hashes={"a.pdf": SHA_A})
        assert self._flags(p, ctx) == []

    def test_hex_case_normalised_both_directions(self) -> None:
        upper = SHA_HEX_MIXED.upper()
        lower = SHA_HEX_MIXED.lower()
        for expected, observed in [
            (upper, lower),
            (lower, upper),
            (SHA_HEX_MIXED, lower),
            (lower, SHA_HEX_MIXED),
        ]:
            p = _profile(url=None, files=[("a.pdf", expected)])
            ctx = RuntimeSpecContext(observed_file_hashes={"a.pdf": observed})
            assert self._flags(p, ctx) == [], (expected, observed)

    def test_hash_mismatch_is_stale_only(self) -> None:
        p = _profile(url=None, files=[("a.pdf", SHA_A)])
        ctx = RuntimeSpecContext(observed_file_hashes={"a.pdf": SHA_B})
        assert self._flags(p, ctx) == [Flag.PROFILE_STALE]

    def test_non_hex_observed_hash_is_stale(self) -> None:
        p = _profile(url=None, files=[("a.pdf", SHA_A)])
        for junk in ("zz", "a" * 63, "g" * 64, "a" * 65):
            ctx = RuntimeSpecContext(observed_file_hashes={"a.pdf": junk})
            assert self._flags(p, ctx) == [Flag.PROFILE_STALE], junk

    def test_unknown_observed_file_is_stale(self) -> None:
        p = _profile(url=None, files=[("a.pdf", SHA_A)])
        ctx = RuntimeSpecContext(observed_file_hashes={"a.pdf": SHA_A, "other.pdf": SHA_A})
        assert self._flags(p, ctx) == [Flag.PROFILE_STALE]

    def test_unknown_observed_file_when_profile_has_no_files_is_stale(self) -> None:
        p = _profile(url=None)
        ctx = RuntimeSpecContext(observed_file_hashes={"x.pdf": SHA_A})
        assert self._flags(p, ctx) == [Flag.PROFILE_STALE]

    def test_partial_observed_hashes_match_is_unverified(self) -> None:
        p = _profile(url=None, files=[("a.pdf", SHA_A), ("b.pdf", SHA_B)])
        ctx = RuntimeSpecContext(observed_file_hashes={"a.pdf": SHA_A})
        assert self._flags(p, ctx) == [Flag.SPEC_HASH_UNVERIFIED]

    def test_partial_with_mismatch_is_stale_not_unverified(self) -> None:
        p = _profile(url=None, files=[("a.pdf", SHA_A), ("b.pdf", SHA_B)])
        ctx = RuntimeSpecContext(observed_file_hashes={"a.pdf": SHA_B})
        assert self._flags(p, ctx) == [Flag.PROFILE_STALE]

    def test_url_ok_files_missing_is_unverified(self) -> None:
        p = _profile(files=[("a.pdf", SHA_A)])
        ctx = RuntimeSpecContext(observed_url=URL)
        assert self._flags(p, ctx) == [Flag.SPEC_HASH_UNVERIFIED]

    def test_files_ok_url_unobserved_is_unverified(self) -> None:
        p = _profile(files=[("a.pdf", SHA_A)])
        ctx = RuntimeSpecContext(observed_file_hashes={"a.pdf": SHA_A})
        assert self._flags(p, ctx) == [Flag.SPEC_HASH_UNVERIFIED]

    def test_url_stale_and_files_unverified_can_coexist(self) -> None:
        p = _profile(files=[("a.pdf", SHA_A), ("b.pdf", SHA_B)])
        ctx = RuntimeSpecContext(
            observed_url="https://evil.example", observed_file_hashes={"a.pdf": SHA_A}
        )
        assert self._flags(p, ctx) == [Flag.PROFILE_STALE, Flag.SPEC_HASH_UNVERIFIED]

    def test_all_verified_is_clean(self) -> None:
        p = _profile(files=[("a.pdf", SHA_A), ("b.pdf", SHA_B)])
        ctx = RuntimeSpecContext(
            observed_url=URL, observed_file_hashes={"b.pdf": SHA_B, "a.pdf": SHA_A}
        )
        assert self._flags(p, ctx) == []

    def test_flags_sorted_and_unique(self) -> None:
        p = _profile(files=[("a.pdf", SHA_A)], reviewed_on="2020-01-01", valid_months=1)
        ctx = RuntimeSpecContext(observed_url="x", observed_file_hashes={"a.pdf": SHA_B})
        got = self._flags(p, ctx)
        assert got == sorted(set(got), key=lambda f: f.value)
        assert got == [Flag.PROFILE_EXPIRED, Flag.PROFILE_STALE]

    def test_never_touches_filesystem_or_network(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def boom(*_a: Any, **_k: Any) -> Any:
            raise AssertionError("forbidden I/O")

        monkeypatch.setattr(socket, "socket", boom)
        monkeypatch.setattr(Path, "open", boom)
        monkeypatch.setattr(Path, "read_bytes", boom)
        monkeypatch.setattr(Path, "exists", boom)
        p = _profile(files=[("a.pdf", SHA_A)])
        collect_profile_flags(p, self.EVAL, None)


# --------------------------------------------------------------------------- aggregate_verdict


class TestAggregateVerdict:
    @pytest.mark.parametrize("statuses", list(itertools.chain.from_iterable(
        itertools.combinations_with_replacement(list(CheckStatus), n) for n in range(0, 4)
    )))
    def test_full_status_matrix(self, statuses: Sequence[CheckStatus]) -> None:
        checks = [_check("r%d" % i, s) for i, s in enumerate(statuses)]
        got = aggregate_verdict(checks, [], profile_id="p.x", profile_sha256=SHA_A)
        if CheckStatus.FAIL in statuses:
            expected = VerdictStatus.FAIL
        elif CheckStatus.REVIEW in statuses:
            expected = VerdictStatus.REVIEW
        else:
            expected = VerdictStatus.PASS
        assert got.verdict == expected

    def test_empty_checks_is_pass_without_flags(self) -> None:
        got = aggregate_verdict([], [], profile_id="p.x", profile_sha256=SHA_A)
        assert got.verdict == VerdictStatus.PASS and got.checks == [] and got.flags == []

    def test_empty_checks_with_blocking_flag_is_review(self) -> None:
        got = aggregate_verdict([], [Flag.PROFILE_EXPIRED], profile_id="p", profile_sha256=SHA_A)
        assert got.verdict == VerdictStatus.REVIEW

    @pytest.mark.parametrize("status", [CheckStatus.INFO, CheckStatus.NOT_SPECIFIED])
    def test_neutral_statuses_dont_mask_or_raise(self, status: CheckStatus) -> None:
        only = aggregate_verdict([_check("a", status)], [], profile_id=None, profile_sha256=None)
        assert only.verdict == VerdictStatus.PASS
        with_fail = aggregate_verdict(
            [_check("a", status), _check("b", CheckStatus.FAIL)], [], profile_id=None, profile_sha256=None
        )
        assert with_fail.verdict == VerdictStatus.FAIL
        with_review = aggregate_verdict(
            [_check("a", status), _check("b", CheckStatus.REVIEW)], [], profile_id=None, profile_sha256=None
        )
        assert with_review.verdict == VerdictStatus.REVIEW

    @pytest.mark.parametrize("flag", sorted(BLOCKING_FLAGS, key=lambda f: f.value))
    def test_each_blocking_flag_raises_pass_to_review_never_lowers_fail(self, flag: Flag) -> None:
        assert aggregate_verdict(
            [_check("a", CheckStatus.PASS)], [flag], profile_id="p", profile_sha256=SHA_A
        ).verdict == VerdictStatus.REVIEW
        assert aggregate_verdict(
            [_check("a", CheckStatus.INFO)], [flag], profile_id="p", profile_sha256=SHA_A
        ).verdict == VerdictStatus.REVIEW
        assert aggregate_verdict(
            [_check("a", CheckStatus.FAIL)], [flag], profile_id="p", profile_sha256=SHA_A
        ).verdict == VerdictStatus.FAIL
        assert aggregate_verdict(
            [_check("a", CheckStatus.REVIEW)], [flag], profile_id="p", profile_sha256=SHA_A
        ).verdict == VerdictStatus.REVIEW

    def test_blocking_flags_constant_is_exact_and_frozen(self) -> None:
        assert isinstance(BLOCKING_FLAGS, frozenset)
        assert BLOCKING_FLAGS == {
            Flag.PROFILE_STALE,
            Flag.PROFILE_EXPIRED,
            Flag.PROFILE_CONFLICT,
            Flag.ORDER_DIMENSIONS_UNPARSEABLE,
        }
        assert Flag.SPEC_HASH_UNVERIFIED not in BLOCKING_FLAGS

    def test_spec_hash_unverified_never_changes_pass(self) -> None:
        got = aggregate_verdict(
            [_check("a", CheckStatus.PASS)], [Flag.SPEC_HASH_UNVERIFIED], profile_id="p", profile_sha256=SHA_A
        )
        assert got.verdict == VerdictStatus.PASS and got.flags == [Flag.SPEC_HASH_UNVERIFIED]
        got = aggregate_verdict([], [Flag.SPEC_HASH_UNVERIFIED], profile_id="p", profile_sha256=SHA_A)
        assert got.verdict == VerdictStatus.PASS

    def test_unverified_plus_blocking_is_review(self) -> None:
        got = aggregate_verdict(
            [], [Flag.SPEC_HASH_UNVERIFIED, Flag.PROFILE_CONFLICT], profile_id="p", profile_sha256=SHA_A
        )
        assert got.verdict == VerdictStatus.REVIEW

    def test_deterministic_sorting_and_dedup(self) -> None:
        checks = [_check("z", CheckStatus.PASS), _check("a", CheckStatus.PASS), _check("m", CheckStatus.INFO)]
        flags = [Flag.SPEC_HASH_UNVERIFIED, Flag.PROFILE_STALE, Flag.PROFILE_STALE, Flag.ORDER_DIMENSIONS_UNPARSEABLE]
        first = aggregate_verdict(checks, flags, profile_id="p", profile_sha256=SHA_A)
        second = aggregate_verdict(list(reversed(checks)), list(reversed(flags)), profile_id="p", profile_sha256=SHA_A)
        assert first == second
        assert first.model_dump_json() == second.model_dump_json()
        assert [c.rule_id for c in first.checks] == ["a", "m", "z"]
        assert [f.value for f in first.flags] == sorted({f.value for f in flags})
        assert len(first.flags) == 3

    def test_does_not_mutate_inputs(self) -> None:
        checks = [_check("b", CheckStatus.PASS), _check("a", CheckStatus.PASS)]
        flags = [Flag.PROFILE_STALE, Flag.PROFILE_EXPIRED]
        aggregate_verdict(checks, flags, profile_id="p", profile_sha256=SHA_A)
        assert [c.rule_id for c in checks] == ["b", "a"]
        assert flags == [Flag.PROFILE_STALE, Flag.PROFILE_EXPIRED]

    def test_rejects_bad_element_types(self) -> None:
        with pytest.raises(TypeError):
            aggregate_verdict("abc", [], profile_id=None, profile_sha256=None)  # type: ignore[arg-type]
        with pytest.raises(TypeError):
            aggregate_verdict([], ["PROFILE_STALE"], profile_id=None, profile_sha256=None)  # type: ignore[list-item]
        with pytest.raises(TypeError):
            aggregate_verdict([{"rule_id": "x"}], [], profile_id=None, profile_sha256=None)  # type: ignore[list-item]


# --------------------------------------------------------------------------- redaction in factories

HOSTILE_IDS = [
    "/etc/passwd",
    "/Users/alice/secret/profile.yaml",
    "C:\\secret\\p.yaml",
    "..\\..\\x",
    "../../x",
    "a/b",
    "",
    "   ",
    "\t\n",
    "..",
    ".",
    "a\x00b",
    "a\nb",
    "a\x1b[31mb",
    "\x7f",
    "\u202e/etc",
]


def _assert_no_path_leak(verdict: Any) -> None:
    dumped = verdict.model_dump_json()
    assert "/" not in (verdict.profile_id or "")
    assert "\\" not in (verdict.profile_id or "")
    assert "secret" not in dumped and "alice" not in dumped and "passwd" not in dumped


class TestFactoryRedaction:
    @pytest.mark.parametrize("pid", HOSTILE_IDS)
    def test_no_profile_factory(self, pid: str) -> None:
        v = build_no_profile_verdict(profile_id=pid)
        assert v.verdict == VerdictStatus.NO_PROFILE and v.checks == [] and v.profile_sha256 is None
        _assert_no_path_leak(v)

    @pytest.mark.parametrize("pid", HOSTILE_IDS)
    def test_error_factory(self, pid: str) -> None:
        v = build_error_verdict(profile_id=pid, profile_sha256=SHA_A, flags=[Flag.PROFILE_STALE])
        assert v.verdict == VerdictStatus.ERROR and v.checks == []
        assert v.profile_sha256 == SHA_A and v.flags == [Flag.PROFILE_STALE]
        _assert_no_path_leak(v)

    @pytest.mark.parametrize("bad", [123, b"/x", ["a"], object()])
    def test_non_str_profile_id_redacted(self, bad: Any) -> None:
        assert build_no_profile_verdict(profile_id=bad).profile_id is None
        assert build_error_verdict(profile_id=bad).profile_id is None

    def test_valid_profile_id_preserved(self) -> None:
        assert build_no_profile_verdict(profile_id="meta.ig.stories_9x16").profile_id == "meta.ig.stories_9x16"
        assert build_error_verdict(profile_id="custom.x").profile_id == "custom.x"

    def test_defaults(self) -> None:
        v = build_no_profile_verdict()
        assert (v.profile_id, v.profile_sha256, v.flags, v.checks) == (None, None, [], [])
        e = build_error_verdict()
        assert (e.verdict, e.profile_id, e.profile_sha256) == (VerdictStatus.ERROR, None, None)

    def test_not_applicable_factory(self) -> None:
        v = build_not_applicable_verdict("p.x", SHA_A, [Flag.PROFILE_EXPIRED, Flag.PROFILE_EXPIRED])
        assert v.verdict == VerdictStatus.NOT_APPLICABLE and v.checks == []
        assert v.flags == [Flag.PROFILE_EXPIRED]

    def test_flag_inputs_validated(self) -> None:
        for factory in (build_no_profile_verdict, build_error_verdict):
            with pytest.raises(TypeError):
                factory(flags="PROFILE_STALE")  # type: ignore[arg-type]
            with pytest.raises(TypeError):
                factory(flags=["PROFILE_STALE"])  # type: ignore[list-item]


# --------------------------------------------------------------------------- QAEngine ctor


class TestEngineConstructor:
    def test_rejects_non_registry(self) -> None:
        with pytest.raises(TypeError):
            QAEngine(object())  # type: ignore[arg-type]

    def test_rejects_non_mapping_extractors(self, tmp_path: Path) -> None:
        with pytest.raises(TypeError):
            QAEngine(_registry(tmp_path), [_Extractor(lambda p: None)])  # type: ignore[arg-type]

    def test_rejects_domain_mismatch(self, tmp_path: Path) -> None:
        with pytest.raises((TypeError, ValueError)):
            QAEngine(_registry(tmp_path), {Domain.HTML5: _Extractor(lambda p: None)})

    def test_rejects_protocol_violators(self, tmp_path: Path) -> None:
        class NoExtract:
            domain = Domain.VIDEO

        class NoDomain:
            def extract(self, file_path: Any) -> Any:
                return None

        class NonCallableExtract:
            domain = Domain.VIDEO
            extract = 5

        class BadDomainValue:
            domain = "video"

            def extract(self, file_path: Any) -> Any:
                return None

        reg = _registry(tmp_path)
        for bad in (NoExtract(), NoDomain(), NonCallableExtract(), BadDomainValue(), None, "video", object()):
            with pytest.raises((TypeError, ValueError)):
                QAEngine(reg, {Domain.VIDEO: bad})  # type: ignore[dict-item]

    def test_rejects_class_instead_of_instance_and_str_keys(self, tmp_path: Path) -> None:
        reg = _registry(tmp_path)
        with pytest.raises((TypeError, ValueError)):
            QAEngine(reg, {Domain.VIDEO: _Extractor})  # type: ignore[dict-item]
        with pytest.raises((TypeError, ValueError)):
            QAEngine(reg, {"video": _Extractor(lambda p: None)})  # type: ignore[dict-item]

    def test_accepts_valid_and_none(self, tmp_path: Path) -> None:
        reg = _registry(tmp_path)
        QAEngine(reg)
        QAEngine(reg, {})
        QAEngine(reg, {Domain.VIDEO: _Extractor(lambda p: None)})
        assert isinstance(_Extractor(lambda p: None), DomainExtractor)

    def test_constructor_copies_mapping(self, tmp_path: Path) -> None:
        reg = _registry(tmp_path, _yaml())
        mapping: Dict[Domain, Any] = {Domain.VIDEO: _Extractor(lambda p: _fact_set())}
        engine_ = QAEngine(reg, mapping)
        mapping.clear()
        v = engine_.evaluate_file("x.mp4", "qa.video.p", evaluation_date=date(2026, 2, 1))
        assert v.verdict != VerdictStatus.ERROR


# --------------------------------------------------------------------------- QAEngine evaluate_file


class TestEvaluateFile:
    EVAL = date(2026, 2, 1)

    def _engine(self, tmp_path: Path, handler: Any, **yaml_kw: Any) -> Any:
        ext = _Extractor(handler)
        reg = _registry(tmp_path, _yaml(**yaml_kw))
        return QAEngine(reg, {Domain.VIDEO: ext}), ext

    @pytest.mark.parametrize(
        "pid", [None, "", "   ", "unknown.id", SECRET, "C:\\secret\\p.yaml", "..", "a\x00b", "a\nb"]
    )
    def test_missing_profile_does_not_call_extractor(self, tmp_path: Path, pid: Optional[str]) -> None:
        eng, ext = self._engine(tmp_path, lambda p: _fact_set())
        v = eng.evaluate_file(SECRET, pid, evaluation_date=self.EVAL)
        assert v.verdict == VerdictStatus.NO_PROFILE
        assert ext.calls == 0
        _assert_no_path_leak(v)

    def test_non_str_profile_id_no_profile(self, tmp_path: Path) -> None:
        eng, ext = self._engine(tmp_path, lambda p: _fact_set())
        for bad in (123, b"qa.video.p", ["qa.video.p"]):
            v = eng.evaluate_file("x.mp4", bad, evaluation_date=self.EVAL)  # type: ignore[arg-type]
            assert v.verdict == VerdictStatus.NO_PROFILE
        assert ext.calls == 0

    def test_exception_with_secret_in_cause_and_context(self, tmp_path: Path) -> None:
        def handler(path: Any) -> Any:
            try:
                raise OSError(SECRET)
            except OSError as inner:
                raise RuntimeError("cannot read " + SECRET) from inner

        eng, ext = self._engine(tmp_path, handler)
        v = eng.evaluate_file(SECRET, "qa.video.p", evaluation_date=self.EVAL)
        assert v.verdict == VerdictStatus.ERROR
        assert ext.calls == 1
        dumped = v.model_dump_json()
        assert "alice" not in dumped and "secret_campaign" not in dumped and "spot_final" not in dumped
        assert v.profile_id == "qa.video.p" and v.profile_sha256 is not None

    @pytest.mark.parametrize("exc", [ValueError, OSError, RuntimeError, KeyError, ZeroDivisionError])
    def test_any_extractor_exception_is_error(self, tmp_path: Path, exc: Any) -> None:
        def handler(path: Any) -> Any:
            raise exc(SECRET)

        eng, _ = self._engine(tmp_path, handler)
        v = eng.evaluate_file(SECRET, "qa.video.p", evaluation_date=self.EVAL)
        assert v.verdict == VerdictStatus.ERROR
        assert "alice" not in v.model_dump_json()

    @pytest.mark.parametrize("ret", [None, {}, "FactSet", 5, [_fact_set()], object()])
    def test_non_factset_return_is_error(self, tmp_path: Path, ret: Any) -> None:
        eng, _ = self._engine(tmp_path, lambda p: ret)
        v = eng.evaluate_file("x.mp4", "qa.video.p", evaluation_date=self.EVAL)
        assert v.verdict == VerdictStatus.ERROR

    def test_error_verdict_still_carries_profile_flags(self, tmp_path: Path) -> None:
        def handler(path: Any) -> Any:
            raise RuntimeError(SECRET)

        eng, _ = self._engine(tmp_path, handler, reviewed_on="2020-01-01")
        v = eng.evaluate_file("x.mp4", "qa.video.p", evaluation_date=self.EVAL)
        assert v.verdict == VerdictStatus.ERROR
        assert Flag.PROFILE_EXPIRED in v.flags and Flag.SPEC_HASH_UNVERIFIED in v.flags

    def test_domain_mismatch_from_extractor_is_not_applicable(self, tmp_path: Path) -> None:
        eng, _ = self._engine(tmp_path, lambda p: _fact_set(domain=Domain.HTML5, facts={"bundle.index": True}))
        v = eng.evaluate_file("x.mp4", "qa.video.p", evaluation_date=self.EVAL)
        assert v.verdict == VerdictStatus.NOT_APPLICABLE
        assert v.checks == [] and v.profile_id == "qa.video.p" and v.profile_sha256 is not None
        assert v.flags == [Flag.SPEC_HASH_UNVERIFIED]

    def test_no_extractor_registered_is_error_with_flags(self, tmp_path: Path) -> None:
        eng = QAEngine(_registry(tmp_path, _yaml()), {})
        v = eng.evaluate_file("x.mp4", "qa.video.p", evaluation_date=self.EVAL)
        assert v.verdict == VerdictStatus.ERROR and v.flags == [Flag.SPEC_HASH_UNVERIFIED]

    def test_bad_file_path_type_is_error(self, tmp_path: Path) -> None:
        eng, ext = self._engine(tmp_path, lambda p: _fact_set())
        v = eng.evaluate_file(12345, "qa.video.p", evaluation_date=self.EVAL)  # type: ignore[arg-type]
        assert v.verdict == VerdictStatus.ERROR and ext.calls == 0

    def test_path_object_and_str_pass_through(self, tmp_path: Path) -> None:
        seen: List[Any] = []

        def handler(path: Any) -> Any:
            seen.append(path)
            return _fact_set()

        eng, _ = self._engine(tmp_path, handler)
        eng.evaluate_file(Path("a.mp4"), "qa.video.p", evaluation_date=self.EVAL)
        eng.evaluate_file("a.mp4", "qa.video.p", evaluation_date=self.EVAL)
        assert seen == [Path("a.mp4"), "a.mp4"]

    def test_datetime_evaluation_date_rejected_before_extraction(self, tmp_path: Path) -> None:
        eng, ext = self._engine(tmp_path, lambda p: _fact_set())
        with pytest.raises(TypeError):
            eng.evaluate_file("x.mp4", "qa.video.p", evaluation_date=datetime(2026, 2, 1))  # type: ignore[arg-type]
        assert ext.calls == 0

    def test_evaluation_date_is_required(self, tmp_path: Path) -> None:
        eng, _ = self._engine(tmp_path, lambda p: _fact_set())
        with pytest.raises(TypeError):
            eng.evaluate_file("x.mp4", "qa.video.p")  # type: ignore[call-arg]


# --------------------------------------------------------------------------- QAEngine evaluate_fact_set


class TestEvaluateFactSet:
    EVAL = date(2026, 2, 1)

    def _eng(self, tmp_path: Path, **kw: Any) -> QAEngine:
        return QAEngine(_registry(tmp_path, _yaml(**kw)))

    def test_critical_error_vs_partial_error(self, tmp_path: Path) -> None:
        eng = self._eng(tmp_path)
        critical = eng.evaluate_fact_set(
            _fact_set(facts={}, errors=["probe_failed"]), "qa.video.p", evaluation_date=self.EVAL
        )
        assert critical.verdict == VerdictStatus.ERROR and critical.checks == []
        partial = eng.evaluate_fact_set(
            _fact_set(facts={"video.codec": "h264"}, errors=["loudness_timeout"]),
            "qa.video.p",
            evaluation_date=self.EVAL,
        )
        assert partial.verdict == VerdictStatus.PASS
        assert [c.rule_id for c in partial.checks] == ["video.codec"]

    def test_empty_facts_without_errors_is_not_error_and_fails_closed(self, tmp_path: Path) -> None:
        eng = self._eng(tmp_path)
        v = eng.evaluate_fact_set(_fact_set(facts={}), "qa.video.p", evaluation_date=self.EVAL)
        # on_missing: fail -> must not silently PASS
        assert v.verdict == VerdictStatus.FAIL

    def test_partial_error_missing_fact_honours_on_missing(self, tmp_path: Path) -> None:
        eng = self._eng(tmp_path)
        v = eng.evaluate_fact_set(
            _fact_set(facts={"other.key": 1}, errors=["probe_partial"]), "qa.video.p", evaluation_date=self.EVAL
        )
        assert v.verdict == VerdictStatus.FAIL

    def test_critical_error_keeps_profile_flags(self, tmp_path: Path) -> None:
        eng = self._eng(tmp_path, reviewed_on="2020-01-01")
        v = eng.evaluate_fact_set(
            _fact_set(facts={}, errors=["x"]), "qa.video.p", evaluation_date=self.EVAL
        )
        assert v.flags == [Flag.PROFILE_EXPIRED, Flag.SPEC_HASH_UNVERIFIED]

    def test_domain_mismatch_precedes_critical_error(self, tmp_path: Path) -> None:
        eng = self._eng(tmp_path)
        v = eng.evaluate_fact_set(
            _fact_set(domain=Domain.HTML5, facts={}, errors=["x"]), "qa.video.p", evaluation_date=self.EVAL
        )
        assert v.verdict == VerdictStatus.NOT_APPLICABLE

    def test_flag_union_expired_conflict_order_unparseable(self, tmp_path: Path) -> None:
        extra = textwrap.indent(
            textwrap.dedent(
                """\
                variants:
                  - when:
                      video.codec: "h264"
                    rules:
                      video.codec:
                        equals: "h264"
                  - when:
                      video.resolution: "1920x1080"
                    rules:
                      video.codec:
                        equals: "h264"
                """
            ),
            "",
        )
        eng = self._eng(tmp_path, reviewed_on="2020-01-01", valid_months=1, extra_rules=extra)
        fs = _fact_set(facts={"video.codec": "h264", "video.resolution": "1920x1080"})
        v = eng.evaluate_fact_set(
            fs,
            "qa.video.p",
            evaluation_date=self.EVAL,
            order_context=OrderContext(values={}, dimensions_unparseable=True),
        )
        assert Flag.PROFILE_EXPIRED in v.flags
        assert Flag.PROFILE_CONFLICT in v.flags
        assert Flag.ORDER_DIMENSIONS_UNPARSEABLE in v.flags
        assert v.flags == sorted(set(v.flags), key=lambda f: f.value)
        assert v.verdict in (VerdictStatus.REVIEW, VerdictStatus.FAIL)

    def test_flags_alone_raise_pass_to_review_but_unverified_does_not(self, tmp_path: Path) -> None:
        fs = _fact_set()
        ok = self._eng(tmp_path).evaluate_fact_set(fs, "qa.video.p", evaluation_date=self.EVAL)
        assert ok.verdict == VerdictStatus.PASS and ok.flags == [Flag.SPEC_HASH_UNVERIFIED]
        expired = self._eng(tmp_path / "e", reviewed_on="2020-01-01").evaluate_fact_set(
            fs, "qa.video.p", evaluation_date=self.EVAL
        )
        assert expired.verdict == VerdictStatus.REVIEW

    def test_expiry_boundary_via_engine(self, tmp_path: Path) -> None:
        eng = self._eng(tmp_path, url=None, reviewed_on="2026-01-31", valid_months=1)
        on_day = eng.evaluate_fact_set(_fact_set(), "qa.video.p", evaluation_date=date(2026, 2, 28))
        after = eng.evaluate_fact_set(_fact_set(), "qa.video.p", evaluation_date=date(2026, 3, 1))
        assert (on_day.verdict, on_day.flags) == (VerdictStatus.PASS, [])
        assert (after.verdict, after.flags) == (VerdictStatus.REVIEW, [Flag.PROFILE_EXPIRED])

    def test_deterministic_repeat(self, tmp_path: Path) -> None:
        eng = self._eng(tmp_path)
        a = eng.evaluate_fact_set(_fact_set(), "qa.video.p", evaluation_date=self.EVAL)
        b = eng.evaluate_fact_set(_fact_set(), "qa.video.p", evaluation_date=self.EVAL)
        assert a.model_dump_json() == b.model_dump_json()

    @pytest.mark.parametrize("pid", HOSTILE_IDS + [SECRET])
    def test_hostile_profile_id_no_leak_no_validation_error(self, tmp_path: Path, pid: str) -> None:
        v = self._eng(tmp_path).evaluate_fact_set(_fact_set(), pid, evaluation_date=self.EVAL)
        assert v.verdict == VerdictStatus.NO_PROFILE
        _assert_no_path_leak(v)

    def test_type_validation(self, tmp_path: Path) -> None:
        eng = self._eng(tmp_path)
        with pytest.raises(TypeError):
            eng.evaluate_fact_set({"facts": {}}, "qa.video.p", evaluation_date=self.EVAL)  # type: ignore[arg-type]
        with pytest.raises(TypeError):
            eng.evaluate_fact_set(_fact_set(), "qa.video.p", evaluation_date="2026-02-01")  # type: ignore[arg-type]
        with pytest.raises(TypeError):
            eng.evaluate_fact_set(
                _fact_set(), "qa.video.p", evaluation_date=self.EVAL, order_context={}  # type: ignore[arg-type]
            )
        with pytest.raises(TypeError):
            eng.evaluate_fact_set(
                _fact_set(), "qa.video.p", evaluation_date=self.EVAL, runtime_spec_context={}  # type: ignore[arg-type]
            )

    def test_runtime_spec_context_flows_through(self, tmp_path: Path) -> None:
        eng = self._eng(tmp_path)
        v = eng.evaluate_fact_set(
            _fact_set(),
            "qa.video.p",
            evaluation_date=self.EVAL,
            runtime_spec_context=RuntimeSpecContext(observed_url="https://other.example"),
        )
        assert v.flags == [Flag.PROFILE_STALE] and v.verdict == VerdictStatus.REVIEW


# --------------------------------------------------------------------------- isolation / determinism / offline


def _engine_sources() -> List[Path]:
    return sorted((REPO_ROOT / "engine").glob("*.py"))


class TestIsolation:
    def test_import_engine_loads_no_domains_or_network_modules(self) -> None:
        code = (
            "import sys, engine\n"
            "bad = [m for m in sys.modules if m == 'domains' or m.startswith('domains.') "
            "or m.split('.')[0] in {'requests','urllib3','httpx','aiohttp','http','ftplib','smtplib','ssl'} "
            "or m in {'urllib.request','urllib.error'}]\n"
            "print('BAD:' + ','.join(sorted(bad)))\n"
        )
        out = subprocess.run(
            [sys.executable, "-c", code], cwd=str(REPO_ROOT), capture_output=True, text=True, check=True
        ).stdout.strip()
        assert out == "BAD:", out

    def test_no_wall_clock_calls_in_new_modules(self) -> None:
        forbidden = {("date", "today"), ("datetime", "now"), ("datetime", "utcnow"), ("datetime", "today"),
                     ("time", "time"), ("time", "monotonic")}
        for name in ("verdict.py", "runner.py"):
            tree = ast.parse((REPO_ROOT / "engine" / name).read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
                    assert (node.value.id, node.attr) not in forbidden, (name, node.lineno)
                if isinstance(node, ast.Attribute) and node.attr in {"today", "utcnow"}:
                    raise AssertionError((name, node.lineno))

    def test_no_forbidden_imports_in_engine(self) -> None:
        banned = {"socket", "requests", "urllib", "urllib3", "http", "httpx", "aiohttp", "subprocess",
                  "domains", "ftplib", "smtplib", "ssl", "asyncio"}
        for path in _engine_sources():
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                mods: List[str] = []
                if isinstance(node, ast.Import):
                    mods = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom) and node.module:
                    mods = [node.module]
                for mod in mods:
                    assert mod.split(".")[0] not in banned, (path.name, mod)

    def test_python39_syntax_compat(self) -> None:
        for path in _engine_sources():
            source = path.read_text(encoding="utf-8")
            ast.parse(source, filename=str(path), feature_version=(3, 9))
            assert "from __future__ import annotations" in source, path.name
            tree = ast.parse(source)
            assert not any(type(n).__name__ in {"Match", "TryStar"} for n in ast.walk(tree)), path.name

    def test_no_walrus_free_of_pep604_runtime_unions(self) -> None:
        # `X | Y` in runtime (non-annotation) context breaks on 3.9
        for name in ("verdict.py", "runner.py"):
            tree = ast.parse((REPO_ROOT / "engine" / name).read_text(encoding="utf-8"))
            annotation_nodes = set()
            for node in ast.walk(tree):
                for attr in ("annotation", "returns"):
                    ann = getattr(node, attr, None)
                    if ann is not None:
                        annotation_nodes.update(id(n) for n in ast.walk(ann))
            for node in ast.walk(tree):
                if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
                    assert id(node) in annotation_nodes, (name, node.lineno)

    def test_public_exports(self) -> None:
        for symbol in (
            "BLOCKING_FLAGS", "DomainExtractor", "QAEngine", "add_calendar_months", "aggregate_verdict",
            "build_error_verdict", "build_no_profile_verdict", "build_not_applicable_verdict",
            "collect_profile_flags",
        ):
            assert symbol in engine.__all__, symbol
            assert hasattr(engine, symbol), symbol
        assert len(engine.__all__) == len(set(engine.__all__))
        for symbol in engine.__all__:
            assert hasattr(engine, symbol), symbol

    def test_full_pipeline_with_socket_blocked(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        def boom(*_a: Any, **_k: Any) -> Any:
            raise AssertionError("network access attempted")

        monkeypatch.setattr(socket, "socket", boom)
        monkeypatch.setattr(socket, "create_connection", boom)
        monkeypatch.setattr(socket, "getaddrinfo", boom)
        monkeypatch.setattr(socket, "gethostbyname", boom)

        ext = _Extractor(lambda p: _fact_set())
        eng = QAEngine(_registry(tmp_path, _yaml(files=[("a.pdf", SHA_A)])), {Domain.VIDEO: ext})
        v = eng.evaluate_file(
            "x.mp4",
            "qa.video.p",
            evaluation_date=date(2026, 2, 1),
            runtime_spec_context=RuntimeSpecContext(observed_url=URL, observed_file_hashes={"a.pdf": SHA_A}),
        )
        assert v.verdict == VerdictStatus.PASS and v.flags == []

    def test_evaluation_independent_of_wall_clock(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        import datetime as dt

        class Exploding(dt.date):
            @classmethod
            def today(cls) -> Any:  # pragma: no cover - must never run
                raise AssertionError("date.today() called")

        monkeypatch.setattr(dt, "date", Exploding)
        eng = QAEngine(_registry(tmp_path, _yaml()))
        v = eng.evaluate_fact_set(_fact_set(), "qa.video.p", evaluation_date=date(2026, 2, 1))
        assert v.verdict == VerdictStatus.PASS
