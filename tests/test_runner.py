"""Unit tests for DomainExtractor protocol and QAEngine facade (TASK-003)."""

from __future__ import annotations

import ast
import hashlib
import socket
import subprocess
import sys
import textwrap
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Union

import pytest

import engine
from engine import (
    CheckStatus,
    Domain,
    DomainExtractor,
    FactSet,
    Flag,
    OrderContext,
    ProfileRegistry,
    QAEngine,
    RuntimeSpecContext,
    VerdictStatus,
)

SPEC_PDF_SHA = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"

BASE_VIDEO_PROFILE_YAML = textwrap.dedent(
    f"""\
    profile_id: "xr.es.tvc_hd"
    domain: "video"
    version: "1.0.0"
    description: "Spanish TVC HD broadcast delivery specification"
    source:
      url: "https://publisher.example/es-tvc-spec"
      files:
        - name: "es_tvc_2026.pdf"
          sha256: "{SPEC_PDF_SHA}"
    review:
      reviewed_by: "qa-team"
      reviewed_on: "2026-01-15"
      valid_months: 6
    rules:
      video.codec:
        equals: "h264"
        strength: "required"
        on_missing: "fail"
      video.resolution:
        equals: "1920x1080"
        strength: "required"
        on_missing: "review"
      audio.loudness.integrated:
        target: -23.0
        tol: 1.0
        strength: "required"
        on_missing: "review"
      video.duration_s:
        from_order: true
        tol: 0.04
        strength: "required"
        on_missing: "fail"
    """
)

CONFLICT_VARIANT_PROFILE_YAML = textwrap.dedent(
    """\
    profile_id: "test.video.conflict"
    domain: "video"
    version: "1.0.0"
    description: "Profile with overlapping variants to trigger PROFILE_CONFLICT"
    source:
      url: null
      files: []
    review:
      reviewed_by: "qa-team"
      reviewed_on: "2026-01-01"
      valid_months: 2
    rules:
      video.codec:
        equals: "h264"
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
)


def _build_registry(tmp_path: Path) -> ProfileRegistry:
    profiles_dir = tmp_path / "profiles"
    profiles_dir.mkdir(parents=True, exist_ok=True)
    (profiles_dir / "tvc_hd.yaml").write_bytes(BASE_VIDEO_PROFILE_YAML.encode("utf-8"))
    (profiles_dir / "conflict.yaml").write_bytes(
        CONFLICT_VARIANT_PROFILE_YAML.encode("utf-8")
    )
    return ProfileRegistry.from_directories([profiles_dir])


def _make_fact_set(
    *,
    domain: Domain = Domain.VIDEO,
    facts: Optional[Dict[str, Any]] = None,
    extraction_errors: Optional[List[str]] = None,
) -> FactSet:
    default_facts: Dict[str, Any] = {
        "video.codec": "h264",
        "video.resolution": "1920x1080",
        "audio.loudness.integrated": -23.0,
        "video.duration_s": 20.0,
    }
    return FactSet(
        schema_version="1.0",
        domain=domain,
        file_extension=".mp4" if domain == Domain.VIDEO else ".zip",
        file_size_bytes=1048576,
        facts=default_facts if facts is None else facts,
        raw_probe={"streams": []},
        extraction_errors=extraction_errors or [],
    )


class StubVideoExtractor:
    """Attribute-based DomainExtractor implementation without explicit subclassing."""

    domain: Domain = Domain.VIDEO

    def __init__(self, handler: Callable[[Union[Path, str]], Any]) -> None:
        self._handler = handler
        self.calls: List[Union[Path, str]] = []

    def extract(self, file_path: Union[Path, str]) -> FactSet:
        self.calls.append(file_path)
        return self._handler(file_path)


class PropertyHtml5Extractor:
    """Property-based DomainExtractor implementation without explicit subclassing."""

    @property
    def domain(self) -> Domain:
        return Domain.HTML5

    def extract(self, file_path: Union[Path, str]) -> FactSet:
        return _make_fact_set(domain=Domain.HTML5, facts={"bundle.index": True})


class TestDomainExtractorProtocolAndEngineInit:
    def test_runtime_checkable_protocol_compliance(self) -> None:
        video_ext = StubVideoExtractor(lambda _p: _make_fact_set())
        html5_ext = PropertyHtml5Extractor()
        assert isinstance(video_ext, DomainExtractor)
        assert isinstance(html5_ext, DomainExtractor)

    def test_engine_init_rejects_invalid_registry_and_extractor_mappings(
        self, tmp_path: Path
    ) -> None:
        registry = _build_registry(tmp_path)

        with pytest.raises(TypeError):
            QAEngine(registry="not-a-registry")  # type: ignore[arg-type]

        with pytest.raises(TypeError):
            QAEngine(registry=registry, extractors=[])  # type: ignore[arg-type]

        # Non-Domain key
        video_ext = StubVideoExtractor(lambda _p: _make_fact_set())
        with pytest.raises(TypeError):
            QAEngine(registry=registry, extractors={"video": video_ext})  # type: ignore[dict-item]

        # Domain mismatch between mapping key and extractor.domain
        html5_ext = PropertyHtml5Extractor()
        with pytest.raises(ValueError):
            QAEngine(registry=registry, extractors={Domain.VIDEO: html5_ext})

        # Uninstantiated class instead of instance
        with pytest.raises(TypeError):
            QAEngine(registry=registry, extractors={Domain.HTML5: PropertyHtml5Extractor})  # type: ignore[dict-item]

        # Missing extract method / non-callable extract
        class BadExtractorNonCallable:
            domain = Domain.VIDEO
            extract = 123

        with pytest.raises(TypeError):
            QAEngine(
                registry=registry,
                extractors={Domain.VIDEO: BadExtractorNonCallable()},  # type: ignore[dict-item]
            )

        # Invalid extractor.domain type
        class BadExtractorDomainValue:
            domain = "unknown"

            def extract(self, file_path: Union[Path, str]) -> FactSet:
                return _make_fact_set()

        with pytest.raises(ValueError):
            QAEngine(
                registry=registry,
                extractors={Domain.VIDEO: BadExtractorDomainValue()},  # type: ignore[dict-item]
            )


class TestQAEngineEvaluateFactSet:
    @pytest.mark.parametrize(
        ("raw_profile_id", "expected_profile_id"),
        [
            (None, None),
            ("", None),
            ("   ", None),
            ("missing.publisher.profile", "missing.publisher.profile"),
            ("/Users/alice/secret_campaign/profile.yaml", None),
            ("C:\\Users\\alice\\secret_campaign\\profile.yaml", None),
        ],
    )
    def test_no_profile_handling_and_redaction(
        self,
        tmp_path: Path,
        raw_profile_id: Optional[str],
        expected_profile_id: Optional[str],
    ) -> None:
        qa_engine = QAEngine(_build_registry(tmp_path))
        fact_set = _make_fact_set()

        verdict = qa_engine.evaluate_fact_set(
            fact_set,
            raw_profile_id,
            evaluation_date=date(2026, 3, 1),
        )
        assert verdict.verdict == VerdictStatus.NO_PROFILE
        assert verdict.profile_id == expected_profile_id
        assert verdict.profile_sha256 is None
        assert verdict.checks == []
        assert verdict.flags == []
        dumped = verdict.model_dump_json()
        assert "alice" not in dumped
        assert "secret_campaign" not in dumped

    def test_not_applicable_on_domain_mismatch_preserves_metadata_and_profile_flags(
        self, tmp_path: Path
    ) -> None:
        qa_engine = QAEngine(_build_registry(tmp_path))
        html5_facts = _make_fact_set(domain=Domain.HTML5, facts={"html.entry": "index.html"})
        expected_sha = hashlib.sha256(BASE_VIDEO_PROFILE_YAML.encode("utf-8")).hexdigest()

        # Evaluation date 2026-09-01 > 2026-07-15 (expired), no runtime_spec_context (unverified)
        verdict = qa_engine.evaluate_fact_set(
            html5_facts,
            "xr.es.tvc_hd",
            evaluation_date=date(2026, 9, 1),
        )
        assert verdict.verdict == VerdictStatus.NOT_APPLICABLE
        assert verdict.profile_id == "xr.es.tvc_hd"
        assert verdict.profile_sha256 == expected_sha
        assert verdict.checks == []
        assert verdict.flags == [Flag.PROFILE_EXPIRED, Flag.SPEC_HASH_UNVERIFIED]

    def test_critical_extraction_error_returns_error_verdict(self, tmp_path: Path) -> None:
        qa_engine = QAEngine(_build_registry(tmp_path))
        broken_facts = _make_fact_set(
            facts={},
            extraction_errors=["ffprobe_container_corrupted"],
        )
        expected_sha = hashlib.sha256(BASE_VIDEO_PROFILE_YAML.encode("utf-8")).hexdigest()

        verdict = qa_engine.evaluate_fact_set(
            broken_facts,
            "xr.es.tvc_hd",
            evaluation_date=date(2026, 3, 1),
        )
        assert verdict.verdict == VerdictStatus.ERROR
        assert verdict.profile_id == "xr.es.tvc_hd"
        assert verdict.profile_sha256 == expected_sha
        assert verdict.checks == []
        assert verdict.flags == [Flag.SPEC_HASH_UNVERIFIED]

    def test_partial_extraction_errors_with_present_facts_evaluate_rules_normally(
        self, tmp_path: Path
    ) -> None:
        qa_engine = QAEngine(_build_registry(tmp_path))
        verified_spec_ctx = RuntimeSpecContext(
            observed_url="https://publisher.example/es-tvc-spec",
            observed_file_hashes={"es_tvc_2026.pdf": SPEC_PDF_SHA},
        )

        # Case 1: loudness missing (on_missing: "review"), codec & resolution present -> REVIEW
        partial_loudness_missing = _make_fact_set(
            facts={
                "video.codec": "h264",
                "video.resolution": "1920x1080",
            },
            extraction_errors=["loudness_filter_timeout"],
        )
        verdict_review = qa_engine.evaluate_fact_set(
            partial_loudness_missing,
            "xr.es.tvc_hd",
            evaluation_date=date(2026, 3, 1),
            runtime_spec_context=verified_spec_ctx,
        )
        assert verdict_review.verdict == VerdictStatus.REVIEW
        checks_by_id = {c.rule_id: c for c in verdict_review.checks}
        assert checks_by_id["video.codec"].status == CheckStatus.PASS
        assert checks_by_id["audio.loudness.integrated"].status == CheckStatus.REVIEW
        assert checks_by_id["video.duration_s"].status == CheckStatus.NOT_SPECIFIED

        # Case 2: video.codec missing (on_missing: "fail") -> FAIL
        partial_codec_missing = _make_fact_set(
            facts={
                "video.resolution": "1920x1080",
                "audio.loudness.integrated": -23.0,
            },
            extraction_errors=["video_stream_decode_error"],
        )
        verdict_fail = qa_engine.evaluate_fact_set(
            partial_codec_missing,
            "xr.es.tvc_hd",
            evaluation_date=date(2026, 3, 1),
            runtime_spec_context=verified_spec_ctx,
        )
        assert verdict_fail.verdict == VerdictStatus.FAIL
        checks_by_id_fail = {c.rule_id: c for c in verdict_fail.checks}
        assert checks_by_id_fail["video.codec"].status == CheckStatus.FAIL

    def test_combines_profile_flags_and_evaluator_flags_deterministically(
        self, tmp_path: Path
    ) -> None:
        qa_engine = QAEngine(_build_registry(tmp_path))
        facts = _make_fact_set(
            facts={"video.codec": "h264", "video.resolution": "1920x1080"}
        )

        # Profile expired (2026-01-01 + 2 months < 2026-05-01)
        # + observed_url on local profile (PROFILE_STALE)
        # + two matching variants (PROFILE_CONFLICT)
        # + dimensions_unparseable (ORDER_DIMENSIONS_UNPARSEABLE)
        verdict = qa_engine.evaluate_fact_set(
            facts,
            "test.video.conflict",
            evaluation_date=date(2026, 5, 1),
            order_context=OrderContext(dimensions_unparseable=True),
            runtime_spec_context=RuntimeSpecContext(
                observed_url="https://unexpected.example/spec"
            ),
        )
        assert verdict.verdict == VerdictStatus.REVIEW
        assert verdict.flags == [
            Flag.ORDER_DIMENSIONS_UNPARSEABLE,
            Flag.PROFILE_CONFLICT,
            Flag.PROFILE_EXPIRED,
            Flag.PROFILE_STALE,
        ]

    def test_rejects_datetime_as_evaluation_date(self, tmp_path: Path) -> None:
        qa_engine = QAEngine(_build_registry(tmp_path))
        with pytest.raises(TypeError):
            qa_engine.evaluate_fact_set(
                _make_fact_set(),
                "xr.es.tvc_hd",
                evaluation_date=datetime(2026, 3, 1, 8, 0),  # type: ignore[arg-type]
            )


class TestQAEngineEvaluateFile:
    def test_evaluate_file_full_pipeline_pass_review_and_fail(
        self, tmp_path: Path
    ) -> None:
        registry = _build_registry(tmp_path)
        current_facts = _make_fact_set()
        extractor = StubVideoExtractor(lambda _p: current_facts)
        qa_engine = QAEngine(registry, extractors={Domain.VIDEO: extractor})

        verified_spec_ctx = RuntimeSpecContext(
            observed_url="https://publisher.example/es-tvc-spec",
            observed_file_hashes={"es_tvc_2026.pdf": SPEC_PDF_SHA},
        )

        # 1. All checks pass & valid date -> PASS
        pass_verdict = qa_engine.evaluate_file(
            tmp_path / "spot.mp4",
            "xr.es.tvc_hd",
            evaluation_date=date(2026, 3, 1),
            order_context=OrderContext(values={"video.duration_s": 20.0}),
            runtime_spec_context=verified_spec_ctx,
        )
        assert pass_verdict.verdict == VerdictStatus.PASS
        assert pass_verdict.flags == []
        assert len(extractor.calls) == 1

        # 2. All checks pass, but profile expired -> elevated to REVIEW
        review_verdict = qa_engine.evaluate_file(
            str(tmp_path / "spot.mp4"),
            "xr.es.tvc_hd",
            evaluation_date=date(2026, 10, 1),
            order_context=OrderContext(values={"video.duration_s": 20.0}),
            runtime_spec_context=verified_spec_ctx,
        )
        assert review_verdict.verdict == VerdictStatus.REVIEW
        assert review_verdict.flags == [Flag.PROFILE_EXPIRED]

        # 3. Rule violation (wrong codec) -> FAIL even when expired
        current_facts = _make_fact_set(
            facts={
                "video.codec": "mpeg2video",
                "video.resolution": "1920x1080",
                "audio.loudness.integrated": -23.0,
                "video.duration_s": 20.0,
            }
        )
        fail_verdict = qa_engine.evaluate_file(
            tmp_path / "spot.mp4",
            "xr.es.tvc_hd",
            evaluation_date=date(2026, 10, 1),
            order_context=OrderContext(values={"video.duration_s": 20.0}),
            runtime_spec_context=verified_spec_ctx,
        )
        assert fail_verdict.verdict == VerdictStatus.FAIL
        assert fail_verdict.flags == [Flag.PROFILE_EXPIRED]

    @pytest.mark.parametrize(
        "missing_profile_id",
        [None, "", "   ", "unknown.profile", "/Users/alice/secret/p.yaml"],
    )
    def test_evaluate_file_does_not_invoke_extractor_when_profile_missing(
        self, tmp_path: Path, missing_profile_id: Optional[str]
    ) -> None:
        registry = _build_registry(tmp_path)
        extractor = StubVideoExtractor(lambda _p: _make_fact_set())
        qa_engine = QAEngine(registry, extractors={Domain.VIDEO: extractor})

        verdict = qa_engine.evaluate_file(
            "/Users/alice/secret_campaign/spot_final.mov",
            missing_profile_id,
            evaluation_date=date(2026, 3, 1),
        )
        assert verdict.verdict == VerdictStatus.NO_PROFILE
        assert extractor.calls == []
        assert "spot_final" not in verdict.model_dump_json()
        assert "alice" not in verdict.model_dump_json()

    def test_evaluate_file_returns_error_when_domain_extractor_not_registered(
        self, tmp_path: Path
    ) -> None:
        registry = _build_registry(tmp_path)
        # Only HTML5 extractor registered; profile requires Domain.VIDEO
        qa_engine = QAEngine(
            registry, extractors={Domain.HTML5: PropertyHtml5Extractor()}
        )

        verdict = qa_engine.evaluate_file(
            "/Users/alice/secret_campaign/spot_final.mov",
            "xr.es.tvc_hd",
            evaluation_date=date(2026, 3, 1),
        )
        assert verdict.verdict == VerdictStatus.ERROR
        assert verdict.profile_id == "xr.es.tvc_hd"
        assert verdict.profile_sha256 is not None
        assert verdict.checks == []
        assert verdict.flags == [Flag.SPEC_HASH_UNVERIFIED]

    @pytest.mark.parametrize(
        "failing_handler",
        [
            lambda _p: (_ for _ in ()).throw(
                FileNotFoundError(
                    "No such file: '/Users/alice/secret_campaign/spot_final.mov'"
                )
            ),
            lambda _p: (_ for _ in ()).throw(
                RuntimeError(
                    "ffprobe crashed on C:\\Clients\\SecretBrand\\spot_final.mov"
                )
            ),
            lambda _p: {"not": "a_fact_set", "path": "/Users/alice/spot_final.mov"},
            lambda _p: None,
            lambda _p: "/Users/alice/secret_campaign/spot_final.mov",
        ],
    )
    def test_evaluate_file_fail_closed_on_extractor_exception_or_bad_return_with_zero_leakage(
        self,
        tmp_path: Path,
        failing_handler: Callable[[Union[Path, str]], Any],
    ) -> None:
        registry = _build_registry(tmp_path)
        extractor = StubVideoExtractor(failing_handler)
        qa_engine = QAEngine(registry, extractors={Domain.VIDEO: extractor})

        secret_path = "/Users/alice/secret_campaign/spot_final.mov"
        verdict = qa_engine.evaluate_file(
            secret_path,
            "xr.es.tvc_hd",
            evaluation_date=date(2026, 3, 1),
        )
        assert verdict.verdict == VerdictStatus.ERROR
        assert verdict.profile_id == "xr.es.tvc_hd"
        assert verdict.checks == []

        serialized = verdict.model_dump_json()
        for forbidden_fragment in (
            "alice",
            "secret_campaign",
            "SecretBrand",
            "spot_final",
            ".mov",
        ):
            assert forbidden_fragment not in serialized


class TestArchitecturalIsolationAndOfflineInvariants:
    def test_engine_does_not_import_domains_or_network_clients(self) -> None:
        repo_root = Path(engine.__file__).resolve().parent.parent
        code = textwrap.dedent(
            """\
            import sys
            import engine
            import engine.runner
            import engine.verdict

            forbidden_prefixes = (
                "domains",
                "urllib.request",
                "http.client",
                "requests",
                "httpx",
                "aiohttp",
            )
            loaded_forbidden = [
                mod for mod in sys.modules
                if any(mod == p or mod.startswith(p + ".") for p in forbidden_prefixes)
            ]
            assert not loaded_forbidden, f"Forbidden modules loaded: {loaded_forbidden}"
            """
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr or proc.stdout

    def test_engine_ast_contains_no_domains_imports_or_wall_clock_calls(self) -> None:
        engine_dir = Path(engine.__file__).resolve().parent
        for py_file in sorted(engine_dir.glob("*.py")):
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=py_file.name)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        assert not (
                            alias.name == "domains"
                            or alias.name.startswith("domains.")
                        ), f"Forbidden domains import in {py_file.name}"
                elif isinstance(node, ast.ImportFrom):
                    mod = node.module or ""
                    assert not (
                        mod == "domains" or mod.startswith("domains.")
                    ), f"Forbidden domains import in {py_file.name}"
                elif isinstance(node, ast.Call) and isinstance(
                    node.func, ast.Attribute
                ):
                    assert node.func.attr not in {
                        "today",
                        "now",
                        "utcnow",
                    }, f"Forbidden wall-clock call '{node.func.attr}()' in {py_file.name}"

    def test_full_pipeline_runs_100_percent_offline_with_socket_blocked(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def _blocked_socket(*_args: Any, **_kwargs: Any) -> Any:
            raise AssertionError("Network socket access is strictly forbidden!")

        monkeypatch.setattr(socket, "socket", _blocked_socket)
        monkeypatch.setattr(socket, "create_connection", _blocked_socket)

        registry = _build_registry(tmp_path)
        extractor = StubVideoExtractor(lambda _p: _make_fact_set())
        qa_engine = QAEngine(registry, extractors={Domain.VIDEO: extractor})

        verdict = qa_engine.evaluate_file(
            tmp_path / "offline_spot.mp4",
            "xr.es.tvc_hd",
            evaluation_date=date(2026, 3, 1),
            order_context=OrderContext(values={"video.duration_s": 20.0}),
        )
        assert verdict.verdict == VerdictStatus.PASS
        assert verdict.flags == [Flag.SPEC_HASH_UNVERIFIED]
