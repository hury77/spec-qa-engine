"""Pure, offline Polish presentation layer for UI and FastAPI integration."""

from __future__ import annotations

import copy
import math
import re
from typing import Any, Dict, FrozenSet, List, Optional, Tuple

from pydantic import StrictBool, StrictStr, field_validator

from engine.schema import (
    CheckResult,
    CheckSource,
    CheckStatus,
    ContractModel,
    Domain,
    Flag,
    Profile,
    RuleStrength,
    SafeZoneSpec,
    Verdict,
    VerdictStatus,
)
from engine.verdict import BLOCKING_FLAGS

_SAFE_RULE_ID_RE = re.compile(r"^[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+)*$")
_RATIONAL_RE = re.compile(r"^[+-]?\d+/\d+$")
_WIN_DRIVE_RE = re.compile(r"(?:^|\s)[A-Za-z]:[/\\]")
_UNIX_MULTI_SEG_RE = re.compile(r"(?:^|[\s'\"(])(?:/[A-Za-z0-9._-]+){2,}")
_REL_PATH_FILE_RE = re.compile(r"[A-Za-z0-9._-]+/[A-Za-z0-9._-]+\.[A-Za-z0-9]{1,8}")
_REL_MULTI_SEG_RE = re.compile(r"(?:[A-Za-z0-9._-]+/){2,}[A-Za-z0-9._-]+")

_SUSPICIOUS_RULE_SUFFIXES: FrozenSet[str] = frozenset(
    {
        "mp4",
        "mov",
        "mkv",
        "avi",
        "webm",
        "mxf",
        "m4v",
        "m4a",
        "mp3",
        "wav",
        "aac",
        "flac",
        "ogg",
        "zip",
        "tar",
        "gz",
        "yaml",
        "yml",
        "json",
        "xml",
        "py",
        "sh",
        "exe",
        "tmp",
        "log",
    }
)

VERDICT_STATUS_LABELS: Dict[VerdictStatus, str] = {
    VerdictStatus.PASS: "Zgodny ze specyfikacją",
    VerdictStatus.FAIL: "Niezgodny ze specyfikacją",
    VerdictStatus.REVIEW: "Wymaga ręcznej weryfikacji",
    VerdictStatus.NOT_APPLICABLE: "Profil nie dotyczy pliku",
    VerdictStatus.NO_PROFILE: "Brak profilu specyfikacji",
    VerdictStatus.ERROR: "Błąd weryfikacji",
}

CHECK_STATUS_LABELS: Dict[CheckStatus, str] = {
    CheckStatus.PASS: "Zgodny",
    CheckStatus.FAIL: "Niezgodny",
    CheckStatus.REVIEW: "Do weryfikacji",
    CheckStatus.INFO: "Informacja",
    CheckStatus.NOT_SPECIFIED: "Nie określono",
}

CHECK_SOURCE_LABELS: Dict[CheckSource, str] = {
    CheckSource.SPEC: "Specyfikacja profilu",
    CheckSource.ORDER: "Zlecenie produkcyjne",
    CheckSource.MEASUREMENT_MARGIN: "Margines pomiarowy",
}

FLAG_TRANSLATIONS: Dict[Flag, Tuple[str, str]] = {
    Flag.PROFILE_STALE: (
        "Nieaktualny profil specyfikacji",
        "Źródło specyfikacji (adres URL lub skrót pliku referencyjnego) różni się od "
        "wersji zapisanej w profilu. Wymagana weryfikacja aktualności profilu.",
    ),
    Flag.PROFILE_EXPIRED: (
        "Wygasła ważność profilu",
        "Upłynął okres ważności przeglądu profilu specyfikacji. Wynik wymaga ręcznego "
        "zatwierdzenia oraz aktualizacji daty przeglądu profilu.",
    ),
    Flag.PROFILE_CONFLICT: (
        "Konflikt reguł profilu",
        "Wykryto niejednoznaczne lub sprzeczne dopasowanie reguł profilu specyfikacji. "
        "Wymagana ręczna weryfikacja konfiguracji.",
    ),
    Flag.ORDER_DIMENSIONS_UNPARSEABLE: (
        "Nieczytelne parametry zlecenia",
        "Nie udało się odczytać wymiarów lub parametrów technicznych ze zlecenia "
        "produkcyjnego. Reguły zależne od zlecenia wymagają ręcznej kontroli.",
    ),
    Flag.SPEC_HASH_UNVERIFIED: (
        "Niezweryfikowano źródła specyfikacji",
        "Nie dostarczono kontekstu źródłowego do potwierdzenia sumy kontrolnej lub "
        "adresu URL specyfikacji (flaga informacyjna, nieblokująca).",
    ),
}

KNOWN_RULE_LABELS: Dict[str, str] = {
    "container.format": "Format kontenera",
    "container.duration_s": "Czas trwania kontenera (s)",
    "container.bitrate_kbps": "Bitrate całkowity (kbps)",
    "container.size_bytes": "Rozmiar pliku (bajty)",
    "file.extension": "Rozszerzenie pliku",
    "file.size_bytes": "Rozmiar pliku (bajty)",
    "video.present": "Obecność ścieżki wideo",
    "video.codec": "Kodek wideo",
    "video.profile": "Profil kodeka wideo",
    "video.level": "Poziom kodeka wideo",
    "video.pix_fmt": "Format pikseli",
    "video.width": "Szerokość obrazu (px)",
    "video.height": "Wysokość obrazu (px)",
    "video.resolution": "Rozdzielczość obrazu",
    "video.aspect_ratio": "Proporcje obrazu",
    "video.sar": "Proporcje piksela (SAR)",
    "video.dar": "Proporcje wyświetlania (DAR)",
    "video.fps": "Klatkaż (FPS)",
    "video.duration_s": "Czas trwania wideo (s)",
    "video.bitrate_kbps": "Bitrate wideo (kbps)",
    "video.field_order": "Kolejność półobrazów (przeplot)",
    "video.color_space": "Przestrzeń barw",
    "video.color_primaries": "Barwy podstawowe (primaries)",
    "video.color_transfer": "Charakterystyka transferu (gamma)",
    "video.color_range": "Zakres tonalny",
    "audio.present": "Obecność ścieżki audio",
    "audio.codec": "Kodek audio",
    "audio.sample_rate_hz": "Częstotliwość próbkowania audio (Hz)",
    "audio.channels": "Liczba kanałów audio",
    "audio.channel_layout": "Układ kanałów audio",
    "audio.bitrate_kbps": "Bitrate audio (kbps)",
    "audio.duration_s": "Czas trwania audio (s)",
    "audio.loudness.integrated": "Głośność zintegrowana (LUFS)",
    "audio.loudness.lra": "Zakres dynamiki głośności (LRA)",
    "audio.true_peak_db": "Szczyt rzeczywisty audio (dBTP)",
}

_RULE_PREFIX_LABELS: Dict[str, str] = {
    "container": "Kontener",
    "file": "Plik",
    "video": "Wideo",
    "audio": "Audio",
    "html5": "HTML5",
}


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


def _contains_filesystem_path(text: str) -> bool:
    stripped = text.strip()
    if not stripped:
        return False
    if "\\" in stripped or "\x00" in stripped:
        return True
    lowered = stripped.lower()
    if "file://" in lowered:
        return True
    if stripped.startswith(("/", "./", "../", "~/")):
        return True
    if "/../" in stripped or stripped.endswith("/.."):
        return True
    if _WIN_DRIVE_RE.search(stripped):
        return True
    if _UNIX_MULTI_SEG_RE.search(stripped):
        return True
    if "/" in stripped and not _RATIONAL_RE.fullmatch(stripped):
        if _REL_PATH_FILE_RE.search(stripped) or _REL_MULTI_SEG_RE.search(stripped):
            return True
    return False


def _sanitize_display_string(text: str) -> str:
    if _contains_filesystem_path(text):
        return "[wartość ukryta]"
    return text


def _resolve_rule_label(rule_id: str) -> str:
    known = KNOWN_RULE_LABELS.get(rule_id)
    if known is not None:
        return known

    if not _SAFE_RULE_ID_RE.fullmatch(rule_id) or _contains_filesystem_path(rule_id):
        return "Parametr niestandardowy"

    parts = rule_id.split(".")
    if len(parts) >= 2 and parts[-1].lower() in _SUSPICIOUS_RULE_SUFFIXES:
        return "Parametr niestandardowy"

    prefix_label = _RULE_PREFIX_LABELS.get(parts[0].lower())
    if prefix_label is not None and len(parts) > 1:
        rest = " / ".join(segment.replace("_", " ").replace("-", " ") for segment in parts[1:])
        return f"{prefix_label}: {rest}"

    humanized = " / ".join(segment.replace("_", " ").replace("-", " ") for segment in parts)
    return f"Parametr: {humanized}"


def _format_scalar_or_value(value: Any) -> str:
    if value is None:
        return "brak danych"
    if isinstance(value, bool):
        return "tak" if value else "nie"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        return _sanitize_display_string(value)
    if isinstance(value, (list, tuple)):
        if not value:
            return "brak"
        return ", ".join(_format_scalar_or_value(item) for item in value)
    if isinstance(value, dict):
        if not value:
            return "brak"
        if set(value.keys()) == {"equals"}:
            return _format_scalar_or_value(value["equals"])
        if "allowed" in value and isinstance(value["allowed"], list) and len(value) == 1:
            return _format_requirement_value(value["allowed"])
        if "target" in value and "tol" in value and value["target"] is not None:
            base = f"{_format_scalar_or_value(value['target'])} (±{_format_scalar_or_value(value['tol'])})"
            extra_keys = [k for k in sorted(value.keys(), key=str) if k not in ("target", "tol")]
            if not extra_keys:
                return base
        has_min = "min" in value and value["min"] is not None
        has_max = "max" in value and value["max"] is not None
        only_bounds = set(value.keys()).issubset({"min", "max"})
        if only_bounds and has_min and has_max:
            return f"od {_format_scalar_or_value(value['min'])} do {_format_scalar_or_value(value['max'])}"
        if only_bounds and has_min:
            return f">= {_format_scalar_or_value(value['min'])}"
        if only_bounds and has_max:
            return f"<= {_format_scalar_or_value(value['max'])}"
        pairs = [
            f"{_sanitize_display_string(str(key))}={_format_scalar_or_value(value[key])}"
            for key in sorted(value.keys(), key=str)
        ]
        return ", ".join(pairs)
    return _sanitize_display_string(str(value))


def _format_requirement_value(required: Any) -> str:
    if isinstance(required, (list, tuple)):
        if len(required) == 0:
            return "brak"
        if len(required) == 1:
            return _format_scalar_or_value(required[0])
        return "jedno z: " + ", ".join(_format_scalar_or_value(item) for item in required)
    return _format_scalar_or_value(required)


def _is_order_unparseable(check: CheckResult, verdict_has_unparseable_flag: bool) -> bool:
    if verdict_has_unparseable_flag:
        return True
    msg_lower = check.message.lower()
    return "unparseable" in msg_lower or "ORDER_DIMENSIONS_UNPARSEABLE".lower() in msg_lower


def _build_check_description(
    check: CheckResult,
    *,
    verdict_has_unparseable_flag: bool = False,
) -> str:
    status = check.status
    source = check.source
    measured = check.measured
    required = check.required
    measured_text = _format_scalar_or_value(measured)
    required_text = _format_requirement_value(required)
    unparseable_order = _is_order_unparseable(check, verdict_has_unparseable_flag)

    if status == CheckStatus.PASS:
        if source == CheckSource.ORDER:
            return (
                "Parametr spełnia wymóg ze zlecenia produkcyjnego "
                f"(zmierzono: {measured_text}; wymagano: {required_text})."
            )
        if source == CheckSource.MEASUREMENT_MARGIN:
            return (
                "Parametr mieści się w dopuszczalnym zakresie z uwzględnieniem marginesu "
                f"pomiarowego (zmierzono: {measured_text}; wymagano: {required_text})."
            )
        return (
            "Parametr spełnia wymóg specyfikacji profilu "
            f"(zmierzono: {measured_text}; wymagano: {required_text})."
        )

    if status == CheckStatus.FAIL:
        if source == CheckSource.ORDER and required is None:
            if unparseable_order:
                suffix = f" (zmierzono: {measured_text})." if measured is not None else "."
                return (
                    "Brak danych ze zlecenia z powodu nieparsowalnych wymiarów — "
                    f"kontrola zakończona błędem{suffix}"
                )
            suffix = f" (zmierzono: {measured_text})." if measured is not None else "."
            return (
                "Brak wymaganej wartości w zleceniu produkcyjnym — "
                f"kontrola zakończona błędem{suffix}"
            )
        if measured is None:
            if required is not None:
                return f"Brak wymaganego faktu wejściowego w badanym pliku (wymagano: {required_text})."
            return "Brak wymaganego faktu wejściowego w badanym pliku."
        if source == CheckSource.MEASUREMENT_MARGIN:
            return (
                "Przekroczono dopuszczalny limit nawet po uwzględnieniu marginesu pomiarowego "
                f"(zmierzono: {measured_text}; wymagano: {required_text})."
            )
        if source == CheckSource.ORDER:
            return (
                "Wartość parametru nie spełnia wymogu ze zlecenia produkcyjnego "
                f"(zmierzono: {measured_text}; wymagano: {required_text})."
            )
        return (
            "Wartość parametru przekracza limit lub nie spełnia wymogu specyfikacji profilu "
            f"(zmierzono: {measured_text}; wymagano: {required_text})."
        )

    if status == CheckStatus.REVIEW:
        if source == CheckSource.MEASUREMENT_MARGIN:
            return (
                "Przekroczenie limitu nominalnego w pasie marginesu pomiarowego — "
                f"wymagana ręczna weryfikacja (zmierzono: {measured_text}; wymagano: {required_text})."
            )
        if source == CheckSource.ORDER and required is None:
            if unparseable_order:
                suffix = f" (zmierzono: {measured_text})." if measured is not None else "."
                return (
                    "Brak danych ze zlecenia z powodu nieparsowalnych wymiarów — "
                    f"wymagana ręczna weryfikacja{suffix}"
                )
            suffix = f" (zmierzono: {measured_text})." if measured is not None else "."
            return (
                "Brak wartości w zleceniu produkcyjnym — "
                f"wymagana ręczna weryfikacja{suffix}"
            )
        if measured is None:
            if required is not None:
                return (
                    "Brak faktu wejściowego w badanym pliku — "
                    f"wymagana ręczna weryfikacja (wymagano: {required_text})."
                )
            return "Brak faktu wejściowego w badanym pliku — wymagana ręczna weryfikacja."
        if source == CheckSource.ORDER:
            return (
                "Odchylenie od wymogu ze zlecenia produkcyjnego — "
                f"wymagana ręczna weryfikacja (zmierzono: {measured_text}; zalecano: {required_text})."
            )
        return (
            "Odchylenie od zalecenia specyfikacji profilu — "
            f"wymagana ręczna weryfikacja (zmierzono: {measured_text}; zalecano: {required_text})."
        )

    if status == CheckStatus.INFO:
        if source == CheckSource.ORDER and required is None:
            if unparseable_order:
                suffix = f" (zmierzono: {measured_text})." if measured is not None else "."
                return f"Informacja: brak danych ze zlecenia z powodu nieparsowalnych wymiarów{suffix}"
            suffix = f" (zmierzono: {measured_text})." if measured is not None else "."
            return f"Informacja: brak wartości odniesienia w zleceniu produkcyjnym{suffix}"
        if measured is None:
            if required is not None:
                return (
                    "Informacja: brak faktu wejściowego w badanym pliku "
                    f"(wartość referencyjna: {required_text})."
                )
            return "Informacja: brak faktu wejściowego w badanym pliku."
        if source == CheckSource.MEASUREMENT_MARGIN:
            return (
                "Informacja kontrolna w pasie marginesu pomiarowego "
                f"(zmierzono: {measured_text}; wartość referencyjna: {required_text})."
            )
        if required is not None:
            return (
                "Informacja kontrolna "
                f"(zmierzono: {measured_text}; wartość referencyjna: {required_text})."
            )
        return f"Informacja kontrolna (zmierzono: {measured_text})."

    # CheckStatus.NOT_SPECIFIED
    if source == CheckSource.ORDER:
        if unparseable_order:
            suffix = f" (zmierzono: {measured_text})." if measured is not None else "."
            return f"Wymóg nieokreślony — brak danych ze zlecenia z powodu nieparsowalnych wymiarów{suffix}"
        suffix = f" (zmierzono: {measured_text})." if measured is not None else "."
        return f"Parametr nie został określony w zleceniu produkcyjnym{suffix}"
    suffix = f" (zmierzono: {measured_text})." if measured is not None else "."
    return f"Parametr nie został określony w specyfikacji profilu{suffix}"


def _plural_polish(count: int, singular: str, few: str, many: str) -> str:
    if count == 1:
        return f"1 {singular}"
    mod10 = count % 10
    mod100 = count % 100
    if 2 <= mod10 <= 4 and not (12 <= mod100 <= 14):
        return f"{count} {few}"
    return f"{count} {many}"


def _format_errors_count(count: int) -> str:
    return _plural_polish(count, "błąd", "błędy", "błędów")


def _format_reviews_count(count: int) -> str:
    return _plural_polish(count, "uwagę do weryfikacji", "uwagi do weryfikacji", "uwag do weryfikacji")


class ProfileOption(ContractModel):
    """Serializable UI representation of an available QA specification profile."""

    profile_id: StrictStr
    domain: Domain
    version: StrictStr
    description: StrictStr
    requires_order_duration: StrictBool
    safe_zones: List[SafeZoneSpec]


class HumanFlagItem(ContractModel):
    """Localized Polish explanation of a runtime or profile governance flag."""

    code: Flag
    blocking: StrictBool
    label: StrictStr
    description: StrictStr


class HumanCheckItem(ContractModel):
    """Localized Polish explanation of a single rule evaluation result."""

    rule_id: StrictStr
    label: StrictStr
    status: CheckStatus
    status_label: StrictStr
    strength: RuleStrength
    source: CheckSource
    source_label: StrictStr
    measured: Any
    required: Any
    description: StrictStr

    @field_validator("measured", "required")
    @classmethod
    def _check_finite_values(cls, value: Any) -> Any:
        _reject_non_finite_json(value)
        return value


class HumanVerdictReport(ContractModel):
    """Complete Polish QA report ready for FastAPI JSON responses and React UI rendering."""

    verdict: VerdictStatus
    status_label: StrictStr
    summary: StrictStr
    profile_id: Optional[StrictStr]
    profile_sha256: Optional[StrictStr]
    profile_description: Optional[StrictStr]
    flags: List[HumanFlagItem]
    failed_items: List[HumanCheckItem]
    review_items: List[HumanCheckItem]
    passed_items: List[HumanCheckItem]
    info_items: List[HumanCheckItem]
    safe_zones: List[SafeZoneSpec]


def _profile_requires_order_duration(profile: Profile) -> bool:
    base_rule = profile.rules.get("video.duration_s")
    if base_rule is not None and base_rule.from_order:
        return True
    for variant in profile.variants:
        variant_rule = variant.rules.get("video.duration_s")
        if variant_rule is not None and variant_rule.from_order:
            return True
    return False


def present_profile(profile: Profile) -> ProfileOption:
    """Convert a validated Profile contract into a UI-ready ProfileOption without mutating input."""
    if not isinstance(profile, Profile):
        raise TypeError("profile must be an instance of Profile.")

    copied_zones = [zone.model_copy(deep=True) for zone in profile.safe_zones]
    return ProfileOption(
        profile_id=profile.profile_id,
        domain=profile.domain,
        version=profile.version,
        description=profile.description,
        requires_order_duration=_profile_requires_order_duration(profile),
        safe_zones=copied_zones,
    )


def _present_flag(flag: Flag) -> HumanFlagItem:
    label, description = FLAG_TRANSLATIONS[flag]
    return HumanFlagItem(
        code=flag,
        blocking=flag in BLOCKING_FLAGS,
        label=label,
        description=description,
    )


def _present_check(
    check: CheckResult,
    *,
    verdict_has_unparseable_flag: bool,
) -> HumanCheckItem:
    return HumanCheckItem(
        rule_id=check.rule_id,
        label=_resolve_rule_label(check.rule_id),
        status=check.status,
        status_label=CHECK_STATUS_LABELS[check.status],
        strength=check.strength,
        source=check.source,
        source_label=CHECK_SOURCE_LABELS[check.source],
        measured=copy.deepcopy(check.measured),
        required=copy.deepcopy(check.required),
        description=_build_check_description(
            check,
            verdict_has_unparseable_flag=verdict_has_unparseable_flag,
        ),
    )


def _build_verdict_summary(
    verdict_status: VerdictStatus,
    *,
    failed_count: int,
    review_count: int,
    passed_count: int,
    flags: List[HumanFlagItem],
) -> str:
    blocking_flags = [item for item in flags if item.blocking]
    if len(blocking_flags) == 1:
        blocking_note = f"Aktywna flaga blokująca: {blocking_flags[0].label}."
    elif len(blocking_flags) > 1:
        labels = ", ".join(item.label for item in blocking_flags)
        blocking_note = f"Aktywne flagi blokujące ({len(blocking_flags)}): {labels}."
    else:
        blocking_note = ""

    if verdict_status == VerdictStatus.PASS:
        if passed_count > 0:
            base = f"Plik spełnia wszystkie wymagania specyfikacji (zaliczone kontrole: {passed_count})."
        else:
            base = "Plik spełnia wymagania specyfikacji (brak niezgodności)."
    elif verdict_status == VerdictStatus.FAIL:
        if failed_count > 0 and review_count > 0:
            base = (
                f"Plik nie spełnia wymagań specyfikacji: wykryto {_format_errors_count(failed_count)} "
                f"oraz {_format_reviews_count(review_count)}."
            )
        elif failed_count > 0:
            base = f"Plik nie spełnia wymagań specyfikacji: wykryto {_format_errors_count(failed_count)}."
        else:
            base = "Plik nie spełnia wymagań specyfikacji."
    elif verdict_status == VerdictStatus.REVIEW:
        if review_count > 0 and failed_count > 0:
            base = (
                f"Plik wymaga ręcznej weryfikacji: wykryto {_format_reviews_count(review_count)} "
                f"oraz {_format_errors_count(failed_count)}."
            )
        elif review_count > 0:
            base = f"Plik wymaga ręcznej weryfikacji: wykryto {_format_reviews_count(review_count)}."
        elif blocking_flags:
            base = (
                "Reguły techniczne nie zgłosiły błędów, ale wynik wymaga ręcznej weryfikacji "
                "z powodu aktywnych flag blokujących."
            )
        else:
            base = "Plik wymaga ręcznej weryfikacji."
    elif verdict_status == VerdictStatus.NOT_APPLICABLE:
        base = "Wybrany profil specyfikacji nie ma zastosowania do domeny badanego pliku."
    elif verdict_status == VerdictStatus.NO_PROFILE:
        base = "Nie przeprowadzono walidacji — brak wskazanego profilu specyfikacji."
    else:  # VerdictStatus.ERROR
        base = "Walidacja zakończyła się błędem technicznym podczas analizy pliku lub profilu."
        if failed_count > 0 or review_count > 0:
            base = (
                f"{base} Wykryto {_format_errors_count(failed_count)} "
                f"oraz {_format_reviews_count(review_count)}."
            )

    if blocking_note:
        return f"{base} {blocking_note}"
    return base


def present_verdict(
    verdict: Verdict,
    profile: Optional[Profile] = None,
) -> HumanVerdictReport:
    """Convert a Verdict (and optional matching Profile) into a localized Polish HumanVerdictReport."""
    if not isinstance(verdict, Verdict):
        raise TypeError("verdict must be an instance of Verdict.")
    if profile is not None and not isinstance(profile, Profile):
        raise TypeError("profile must be an instance of Profile or None.")

    if (
        profile is not None
        and verdict.profile_id is not None
        and profile.profile_id != verdict.profile_id
    ):
        raise ValueError("Profile ID mismatch between Verdict and Profile.")

    for raw_flag in verdict.flags:
        if not isinstance(raw_flag, Flag):
            raise TypeError("All elements of verdict.flags must be Flag enum members.")
    for raw_check in verdict.checks:
        if not isinstance(raw_check, CheckResult):
            raise TypeError("All elements of verdict.checks must be CheckResult instances.")

    sorted_flags = sorted(set(verdict.flags), key=lambda item: item.value)
    has_unparseable_flag = Flag.ORDER_DIMENSIONS_UNPARSEABLE in sorted_flags
    presented_flags = [_present_flag(flag) for flag in sorted_flags]

    failed_items: List[HumanCheckItem] = []
    review_items: List[HumanCheckItem] = []
    passed_items: List[HumanCheckItem] = []
    info_items: List[HumanCheckItem] = []

    for check in verdict.checks:
        item = _present_check(
            check,
            verdict_has_unparseable_flag=has_unparseable_flag,
        )
        if check.status == CheckStatus.FAIL:
            failed_items.append(item)
        elif check.status == CheckStatus.REVIEW:
            review_items.append(item)
        elif check.status == CheckStatus.PASS:
            passed_items.append(item)
        else:
            info_items.append(item)

    failed_items.sort(key=lambda item: item.rule_id)
    review_items.sort(key=lambda item: item.rule_id)
    passed_items.sort(key=lambda item: item.rule_id)
    info_items.sort(key=lambda item: (item.rule_id, item.status.value))

    if profile is not None:
        profile_description: Optional[str] = profile.description
        safe_zones = [zone.model_copy(deep=True) for zone in profile.safe_zones]
    else:
        profile_description = None
        safe_zones = []

    summary = _build_verdict_summary(
        verdict.verdict,
        failed_count=len(failed_items),
        review_count=len(review_items),
        passed_count=len(passed_items),
        flags=presented_flags,
    )

    return HumanVerdictReport(
        verdict=verdict.verdict,
        status_label=VERDICT_STATUS_LABELS[verdict.verdict],
        summary=summary,
        profile_id=verdict.profile_id,
        profile_sha256=verdict.profile_sha256,
        profile_description=profile_description,
        flags=presented_flags,
        failed_items=failed_items,
        review_items=review_items,
        passed_items=passed_items,
        info_items=info_items,
        safe_zones=safe_zones,
    )
