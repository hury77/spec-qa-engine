"""Offline domain extractor protocol and QAEngine facade for spec-qa-engine."""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
from typing import Dict, Mapping, Optional, Protocol, Union, runtime_checkable

from engine.evaluator import evaluate_profile
from engine.registry import ProfileRegistry
from engine.schema import (
    Domain,
    FactSet,
    OrderContext,
    RuntimeSpecContext,
    Verdict,
)
from engine.verdict import (
    aggregate_verdict,
    build_error_verdict,
    build_no_profile_verdict,
    build_not_applicable_verdict,
    collect_profile_flags,
)


def _require_strict_date(value: object, param_name: str) -> date:
    if isinstance(value, datetime) or not isinstance(value, date):
        raise TypeError(f"{param_name} must be a datetime.date instance (not datetime).")
    return value


@runtime_checkable
class DomainExtractor(Protocol):
    """Engine-owned protocol for offline domain fact extractors."""

    @property
    def domain(self) -> Domain:
        """Target domain supported by this extractor."""
        ...

    def extract(self, file_path: Union[Path, str]) -> FactSet:
        """Extract redacted technical facts from a local asset offline."""
        ...


class QAEngine:
    """Main offline facade orchestrating profile loading, extraction, and Verdict aggregation."""

    def __init__(
        self,
        registry: ProfileRegistry,
        extractors: Optional[Mapping[Domain, DomainExtractor]] = None,
    ) -> None:
        if not isinstance(registry, ProfileRegistry):
            raise TypeError("registry must be an instance of ProfileRegistry.")

        self._registry = registry
        self._extractors: Dict[Domain, DomainExtractor] = {}

        if extractors is not None:
            if not isinstance(extractors, Mapping):
                raise TypeError("extractors must be a mapping of Domain to DomainExtractor.")

            for domain_key, extractor in extractors.items():
                if not isinstance(domain_key, Domain):
                    raise TypeError("Extractor mapping keys must be Domain enum members.")
                if (
                    isinstance(extractor, type)
                    or not isinstance(extractor, DomainExtractor)
                    or not callable(getattr(extractor, "extract", None))
                ):
                    raise TypeError(
                        "Extractor must be an instance satisfying the DomainExtractor protocol."
                    )

                extractor_domain = extractor.domain
                if not isinstance(extractor_domain, Domain):
                    raise ValueError("Extractor domain attribute must be a Domain enum member.")
                if extractor_domain != domain_key:
                    raise ValueError(
                        "Extractor domain does not match its registered mapping key."
                    )

                self._extractors[domain_key] = extractor

    def evaluate_fact_set(
        self,
        fact_set: FactSet,
        profile_id: Optional[str],
        *,
        evaluation_date: date,
        order_context: Optional[OrderContext] = None,
        runtime_spec_context: Optional[RuntimeSpecContext] = None,
    ) -> Verdict:
        """Evaluate an already-extracted FactSet against a registered profile."""
        if not isinstance(fact_set, FactSet):
            raise TypeError("fact_set must be an instance of FactSet.")
        _require_strict_date(evaluation_date, "evaluation_date")
        if order_context is not None and not isinstance(order_context, OrderContext):
            raise TypeError("order_context must be an instance of OrderContext or None.")
        if runtime_spec_context is not None and not isinstance(
            runtime_spec_context, RuntimeSpecContext
        ):
            raise TypeError(
                "runtime_spec_context must be an instance of RuntimeSpecContext or None."
            )

        if (
            type(profile_id) is not str
            or not profile_id.strip()
            or not self._registry.contains(profile_id)
        ):
            return build_no_profile_verdict(profile_id=profile_id)

        loaded = self._registry.get(profile_id)
        profile_flags = collect_profile_flags(
            loaded.profile,
            evaluation_date,
            runtime_spec_context,
        )

        if fact_set.domain != loaded.profile.domain:
            return build_not_applicable_verdict(
                profile_id=loaded.profile.profile_id,
                profile_sha256=loaded.sha256,
                flags=profile_flags,
            )

        if len(fact_set.extraction_errors) > 0 and len(fact_set.facts) == 0:
            return build_error_verdict(
                profile_id=loaded.profile.profile_id,
                profile_sha256=loaded.sha256,
                flags=profile_flags,
            )

        eval_result = evaluate_profile(
            loaded.profile,
            fact_set,
            order_context=order_context,
        )
        all_flags = list(profile_flags) + list(eval_result.flags)
        return aggregate_verdict(
            eval_result.checks,
            all_flags,
            profile_id=loaded.profile.profile_id,
            profile_sha256=loaded.sha256,
        )

    def evaluate_file(
        self,
        file_path: Union[Path, str],
        profile_id: Optional[str],
        *,
        evaluation_date: date,
        order_context: Optional[OrderContext] = None,
        runtime_spec_context: Optional[RuntimeSpecContext] = None,
    ) -> Verdict:
        """Extract facts via the domain's registered DomainExtractor and evaluate against profile."""
        _require_strict_date(evaluation_date, "evaluation_date")
        if order_context is not None and not isinstance(order_context, OrderContext):
            raise TypeError("order_context must be an instance of OrderContext or None.")
        if runtime_spec_context is not None and not isinstance(
            runtime_spec_context, RuntimeSpecContext
        ):
            raise TypeError(
                "runtime_spec_context must be an instance of RuntimeSpecContext or None."
            )

        if (
            type(profile_id) is not str
            or not profile_id.strip()
            or not self._registry.contains(profile_id)
        ):
            return build_no_profile_verdict(profile_id=profile_id)

        loaded = self._registry.get(profile_id)
        profile_flags = collect_profile_flags(
            loaded.profile,
            evaluation_date,
            runtime_spec_context,
        )

        extractor = self._extractors.get(loaded.profile.domain)
        if extractor is None:
            return build_error_verdict(
                profile_id=loaded.profile.profile_id,
                profile_sha256=loaded.sha256,
                flags=profile_flags,
            )

        if not isinstance(file_path, (str, Path)):
            return build_error_verdict(
                profile_id=loaded.profile.profile_id,
                profile_sha256=loaded.sha256,
                flags=profile_flags,
            )

        try:
            fact_set = extractor.extract(file_path)
        except Exception:
            return build_error_verdict(
                profile_id=loaded.profile.profile_id,
                profile_sha256=loaded.sha256,
                flags=profile_flags,
            )

        if not isinstance(fact_set, FactSet):
            return build_error_verdict(
                profile_id=loaded.profile.profile_id,
                profile_sha256=loaded.sha256,
                flags=profile_flags,
            )

        return self.evaluate_fact_set(
            fact_set,
            loaded.profile.profile_id,
            evaluation_date=evaluation_date,
            order_context=order_context,
            runtime_spec_context=runtime_spec_context,
        )
