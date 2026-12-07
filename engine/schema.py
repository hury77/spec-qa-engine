"""Strict Pydantic v2 data contracts for spec-qa-engine."""

from __future__ import annotations

import math
import re
from datetime import date, datetime
from enum import Enum
from typing import Any, Dict, List, Optional, Union

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictFloat,
    StrictInt,
    StrictStr,
    field_validator,
    model_serializer,
    model_validator,
)

ScalarValue = Union[StrictStr, StrictBool, StrictInt, StrictFloat]
StrictNumber = Union[StrictInt, StrictFloat]
FactValue = Optional[ScalarValue]
VariantConditionValue = Union[ScalarValue, List[ScalarValue]]

_HEX_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_PROFILE_ID_RE = re.compile(r"^[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+)+$")
_FILE_EXT_RE = re.compile(r"^\.[a-z0-9][a-z0-9_-]*$")

_MARGIN_KEYS = ("top_pct", "bottom_pct", "left_pct", "right_pct")
_RECT_KEYS = ("x_pct", "y_pct", "w_pct", "h_pct")


def _validate_non_empty_str(value: str, field_name: str) -> str:
    if not value or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty string.")
    return value


def _validate_sha256_hex(value: str, field_name: str) -> str:
    if not isinstance(value, str) or not _HEX_SHA256_RE.fullmatch(value):
        raise ValueError(f"{field_name} must be exactly 64 hexadecimal characters.")
    return value.lower()


def _reject_non_finite_json(value: Any) -> None:
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("NaN and Infinity values are forbidden in strict JSON contracts.")
    if isinstance(value, dict):
        for key, item in value.items():
            _reject_non_finite_json(key)
            _reject_non_finite_json(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _reject_non_finite_json(item)


class Domain(str, Enum):
    VIDEO = "video"
    HTML5 = "html5"


class RuleStrength(str, Enum):
    REQUIRED = "required"
    REVIEW = "review"
    INFO = "info"


class OnMissing(str, Enum):
    REVIEW = "review"
    FAIL = "fail"


class VerdictStatus(str, Enum):
    PASS = "PASS"
    FAIL = "FAIL"
    REVIEW = "REVIEW"
    NOT_APPLICABLE = "NOT_APPLICABLE"
    NO_PROFILE = "NO_PROFILE"
    ERROR = "ERROR"


class CheckStatus(str, Enum):
    PASS = "PASS"
    FAIL = "FAIL"
    REVIEW = "REVIEW"
    INFO = "INFO"
    NOT_SPECIFIED = "NOT_SPECIFIED"


class CheckSource(str, Enum):
    SPEC = "spec"
    ORDER = "order"
    MEASUREMENT_MARGIN = "measurement_margin"


class Flag(str, Enum):
    PROFILE_STALE = "PROFILE_STALE"
    PROFILE_EXPIRED = "PROFILE_EXPIRED"
    PROFILE_CONFLICT = "PROFILE_CONFLICT"
    ORDER_DIMENSIONS_UNPARSEABLE = "ORDER_DIMENSIONS_UNPARSEABLE"
    SPEC_HASH_UNVERIFIED = "SPEC_HASH_UNVERIFIED"


class ContractModel(BaseModel):
    """Base contract model enforcing closed schemas and strict finite JSON numbers."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class SourceFileSpec(ContractModel):
    name: StrictStr
    sha256: StrictStr

    @field_validator("name")
    @classmethod
    def _check_name(cls, value: str) -> str:
        return _validate_non_empty_str(value, "name")

    @field_validator("sha256")
    @classmethod
    def _check_sha256(cls, value: str) -> str:
        return _validate_sha256_hex(value, "sha256")


class SourceSpec(ContractModel):
    url: Optional[StrictStr]
    files: List[SourceFileSpec] = Field(default_factory=list)


class ReviewSpec(ContractModel):
    reviewed_by: StrictStr
    reviewed_on: date
    valid_months: StrictInt

    @field_validator("reviewed_by")
    @classmethod
    def _check_reviewed_by(cls, value: str) -> str:
        return _validate_non_empty_str(value, "reviewed_by")

    @field_validator("reviewed_on", mode="before")
    @classmethod
    def _parse_reviewed_on(cls, value: Any) -> date:
        if isinstance(value, datetime):
            raise ValueError("reviewed_on must be an ISO-8601 YYYY-MM-DD date, not datetime.")
        if isinstance(value, date):
            return value
        if isinstance(value, str) and _ISO_DATE_RE.fullmatch(value):
            return date.fromisoformat(value)
        raise ValueError("reviewed_on must be an ISO-8601 date in YYYY-MM-DD format.")

    @field_validator("valid_months")
    @classmethod
    def _check_valid_months(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("valid_months must be greater than 0.")
        return value


class RuleSpec(ContractModel):
    equals: Optional[ScalarValue] = None
    allowed: Optional[List[ScalarValue]] = None
    min: Optional[StrictNumber] = None
    max: Optional[StrictNumber] = None
    target: Optional[StrictNumber] = None
    tol: Optional[StrictNumber] = None
    tol_frames: Optional[StrictInt] = None
    measure: Optional[StrictStr] = None
    measurement_margin: StrictFloat = 0.0
    from_order: StrictBool = False
    strength: RuleStrength = RuleStrength.REQUIRED
    on_missing: OnMissing = OnMissing.REVIEW

    @field_validator("measure")
    @classmethod
    def _check_measure(cls, value: Optional[str]) -> Optional[str]:
        if value is not None:
            return _validate_non_empty_str(value, "measure")
        return value

    @model_validator(mode="after")
    def _validate_rule_logic(self) -> RuleSpec:
        has_condition = (
            self.equals is not None
            or self.allowed is not None
            or self.min is not None
            or self.max is not None
            or self.target is not None
            or self.from_order
        )
        if not has_condition:
            raise ValueError(
                "RuleSpec must define at least one evaluation condition "
                "(equals, allowed, min, max, target, or from_order=True)."
            )

        exclusive_count = sum(
            op is not None for op in (self.equals, self.allowed, self.target)
        )
        if exclusive_count > 1:
            raise ValueError(
                "Operators 'equals', 'allowed', and 'target' are mutually exclusive."
            )

        if self.allowed is not None and len(self.allowed) == 0:
            raise ValueError("'allowed' must be a non-empty list.")

        if self.target is not None and self.tol is None:
            raise ValueError("Operator 'target' requires 'tol' to be specified.")

        if self.tol is not None and self.tol < 0:
            raise ValueError("'tol' must be >= 0.")

        if self.tol_frames is not None and self.tol_frames < 0:
            raise ValueError("'tol_frames' must be >= 0.")

        if self.measurement_margin < 0.0:
            raise ValueError("'measurement_margin' must be >= 0.0.")

        if self.min is not None and self.max is not None and self.min > self.max:
            raise ValueError("'min' cannot be greater than 'max'.")

        return self


class VariantSpec(ContractModel):
    when: Dict[StrictStr, VariantConditionValue]
    rules: Dict[StrictStr, RuleSpec]

    @field_validator("when", mode="before")
    @classmethod
    def _reject_invalid_when_containers(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            raise ValueError("'when' must be a non-empty mapping.")
        for cond_key, cond_val in value.items():
            if isinstance(cond_val, (dict, tuple, set, frozenset)) or cond_val is None:
                raise ValueError(
                    "'when' values must be scalar primitives or non-empty lists of scalars."
                )
            if isinstance(cond_val, list):
                if len(cond_val) == 0:
                    raise ValueError("'when' list condition cannot be empty.")
                for item in cond_val:
                    if isinstance(item, (dict, list, tuple, set, frozenset)) or item is None:
                        raise ValueError("'when' list elements must be scalar primitives.")
        return value

    @model_validator(mode="after")
    def _validate_non_empty_mappings(self) -> VariantSpec:
        if len(self.when) == 0:
            raise ValueError("'when' must be a non-empty dictionary.")
        for key in self.when:
            _validate_non_empty_str(key, "when key")

        if len(self.rules) == 0:
            raise ValueError("'rules' in VariantSpec must be a non-empty dictionary.")
        for key in self.rules:
            _validate_non_empty_str(key, "rules key")
        return self


class SafeZoneSpec(ContractModel):
    name: StrictStr
    top_pct: Optional[StrictFloat] = None
    bottom_pct: Optional[StrictFloat] = None
    left_pct: Optional[StrictFloat] = None
    right_pct: Optional[StrictFloat] = None
    x_pct: Optional[StrictFloat] = None
    y_pct: Optional[StrictFloat] = None
    w_pct: Optional[StrictFloat] = None
    h_pct: Optional[StrictFloat] = None

    @property
    def kind(self) -> str:
        return "margin" if self.top_pct is not None else "rect"

    @model_validator(mode="after")
    def _validate_safe_zone(self) -> SafeZoneSpec:
        _validate_non_empty_str(self.name, "name")

        has_margin_field = any(key in self.model_fields_set for key in _MARGIN_KEYS)
        has_rect_field = any(key in self.model_fields_set for key in _RECT_KEYS)
        if has_margin_field and has_rect_field:
            raise ValueError("SafeZoneSpec cannot mix 'margin' and 'rect' fields.")

        margin_values = [getattr(self, key) for key in _MARGIN_KEYS]
        rect_values = [getattr(self, key) for key in _RECT_KEYS]

        if all(v is not None for v in margin_values) and all(v is None for v in rect_values):
            for v in margin_values:
                assert v is not None
                if v < 0.0 or v > 100.0:
                    raise ValueError("SafeZoneSpec margin percentages must be within [0.0, 100.0].")
            assert self.left_pct is not None and self.right_pct is not None
            assert self.top_pct is not None and self.bottom_pct is not None
            if self.left_pct + self.right_pct >= 100.0:
                raise ValueError("SafeZoneSpec requires left_pct + right_pct < 100.0.")
            if self.top_pct + self.bottom_pct >= 100.0:
                raise ValueError("SafeZoneSpec requires top_pct + bottom_pct < 100.0.")
        elif all(v is not None for v in rect_values) and all(v is None for v in margin_values):
            for v in rect_values:
                assert v is not None
                if v < 0.0 or v > 100.0:
                    raise ValueError("SafeZoneSpec rect percentages must be within [0.0, 100.0].")
            assert self.x_pct is not None and self.w_pct is not None
            assert self.y_pct is not None and self.h_pct is not None
            if self.x_pct + self.w_pct > 100.0:
                raise ValueError("SafeZoneSpec requires x_pct + w_pct <= 100.0.")
            if self.y_pct + self.h_pct > 100.0:
                raise ValueError("SafeZoneSpec requires y_pct + h_pct <= 100.0.")
        else:
            raise ValueError(
                "SafeZoneSpec must define either all margin fields "
                "(top_pct, bottom_pct, left_pct, right_pct) or all rect fields "
                "(x_pct, y_pct, w_pct, h_pct)."
            )
        return self

    @model_serializer
    def _serialize(self) -> Dict[str, Any]:
        if self.top_pct is not None:
            return {
                "name": self.name,
                "top_pct": self.top_pct,
                "bottom_pct": self.bottom_pct,
                "left_pct": self.left_pct,
                "right_pct": self.right_pct,
            }
        return {
            "name": self.name,
            "x_pct": self.x_pct,
            "y_pct": self.y_pct,
            "w_pct": self.w_pct,
            "h_pct": self.h_pct,
        }


class Profile(ContractModel):
    profile_id: StrictStr
    domain: Domain
    version: StrictStr
    description: StrictStr
    source: SourceSpec
    review: ReviewSpec
    rules: Dict[StrictStr, RuleSpec]
    variants: List[VariantSpec] = Field(default_factory=list)
    safe_zones: List[SafeZoneSpec] = Field(default_factory=list)

    @field_validator("profile_id")
    @classmethod
    def _check_profile_id(cls, value: str) -> str:
        _validate_non_empty_str(value, "profile_id")
        if not _PROFILE_ID_RE.fullmatch(value):
            raise ValueError(
                "profile_id must use canonical dot notation (e.g. 'xr.es.tvc_hd')."
            )
        return value

    @field_validator("version")
    @classmethod
    def _check_version(cls, value: str) -> str:
        return _validate_non_empty_str(value, "version")

    @field_validator("rules")
    @classmethod
    def _check_rule_keys(cls, value: Dict[str, RuleSpec]) -> Dict[str, RuleSpec]:
        for key in value:
            _validate_non_empty_str(key, "rules key")
        return value


class FactSet(ContractModel):
    schema_version: StrictStr
    domain: Domain
    file_extension: StrictStr
    file_size_bytes: StrictInt
    facts: Dict[StrictStr, FactValue]
    raw_probe: Dict[StrictStr, Any]
    extraction_errors: List[StrictStr]

    @field_validator("schema_version")
    @classmethod
    def _check_schema_version(cls, value: str) -> str:
        return _validate_non_empty_str(value, "schema_version")

    @field_validator("file_extension")
    @classmethod
    def _check_file_extension(cls, value: str) -> str:
        if value == "":
            return value
        if "/" in value or "\\" in value:
            raise ValueError("file_extension must not contain path separators.")
        if not _FILE_EXT_RE.fullmatch(value):
            raise ValueError(
                "file_extension must be '' or a lowercase leading-dot extension (e.g. '.mp4')."
            )
        return value

    @field_validator("file_size_bytes")
    @classmethod
    def _check_file_size_bytes(cls, value: int) -> int:
        if value < 0:
            raise ValueError("file_size_bytes must be >= 0.")
        return value

    @field_validator("facts", mode="before")
    @classmethod
    def _check_flat_facts_before(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            raise ValueError("facts must be a flat dictionary.")
        for key, item in value.items():
            if isinstance(item, (dict, list, tuple, set, frozenset)):
                raise ValueError(
                    "facts must be a flat mapping of primitive values; nested containers are forbidden."
                )
        return value

    @field_validator("facts")
    @classmethod
    def _check_fact_keys(cls, value: Dict[str, FactValue]) -> Dict[str, FactValue]:
        for key in value:
            _validate_non_empty_str(key, "facts key")
        return value

    @field_validator("raw_probe")
    @classmethod
    def _check_raw_probe(cls, value: Dict[str, Any]) -> Dict[str, Any]:
        _reject_non_finite_json(value)
        return value


class CheckResult(ContractModel):
    rule_id: StrictStr
    status: CheckStatus
    strength: RuleStrength
    source: CheckSource
    measured: Any
    required: Any
    message: StrictStr

    @field_validator("rule_id")
    @classmethod
    def _check_rule_id(cls, value: str) -> str:
        return _validate_non_empty_str(value, "rule_id")

    @field_validator("measured", "required")
    @classmethod
    def _check_finite_values(cls, value: Any) -> Any:
        _reject_non_finite_json(value)
        return value


class Verdict(ContractModel):
    verdict: VerdictStatus
    flags: List[Flag]
    profile_id: Optional[StrictStr]
    profile_sha256: Optional[StrictStr]
    checks: List[CheckResult]

    @field_validator("flags")
    @classmethod
    def _deduplicate_and_sort_flags(cls, value: List[Flag]) -> List[Flag]:
        return sorted(set(value), key=lambda flag: flag.value)

    @field_validator("profile_id")
    @classmethod
    def _check_profile_id(cls, value: Optional[str]) -> Optional[str]:
        if value is not None:
            _validate_non_empty_str(value, "profile_id")
            if "/" in value or "\\" in value:
                raise ValueError("profile_id must not contain filesystem path separators.")
        return value

    @field_validator("profile_sha256")
    @classmethod
    def _check_profile_sha256(cls, value: Optional[str]) -> Optional[str]:
        if value is not None:
            return _validate_sha256_hex(value, "profile_sha256")
        return value


class OrderContext(ContractModel):
    values: Dict[StrictStr, ScalarValue] = Field(default_factory=dict)
    dimensions_unparseable: StrictBool = False

    @field_validator("values", mode="before")
    @classmethod
    def _reject_nested_order_values(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            raise ValueError("values must be a dictionary.")
        for item in value.values():
            if isinstance(item, (dict, list, tuple, set, frozenset)) or item is None:
                raise ValueError("OrderContext values must be non-null scalar primitives.")
        return value

    @field_validator("values")
    @classmethod
    def _check_order_keys(cls, value: Dict[str, ScalarValue]) -> Dict[str, ScalarValue]:
        for key in value:
            _validate_non_empty_str(key, "OrderContext key")
        return value


class RuntimeSpecContext(ContractModel):
    observed_url: Optional[StrictStr] = None
    observed_file_hashes: Dict[StrictStr, StrictStr] = Field(default_factory=dict)

    @field_validator("observed_file_hashes")
    @classmethod
    def _normalize_observed_hashes(cls, value: Dict[str, str]) -> Dict[str, str]:
        normalized: Dict[str, str] = {}
        for name, digest in value.items():
            _validate_non_empty_str(name, "observed_file_hashes key")
            if "/" in name or "\\" in name:
                raise ValueError("observed_file_hashes keys must be file names, not paths.")
            normalized[name] = digest.lower() if _HEX_SHA256_RE.fullmatch(digest) else digest
        return normalized
