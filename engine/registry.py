"""Offline YAML profile loader and deterministic registry with zero path leakage."""

from __future__ import annotations

import hashlib
import math
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple, Union

import yaml
from pydantic import ValidationError

from engine.schema import Profile, _HEX_SHA256_RE


class ProfileLoadError(Exception):
    """Base error for profile loading and registry operations (path-redacted)."""


class ProfileValidationError(ProfileLoadError):
    """Raised when a YAML profile violates the Profile contract schema."""


class ProfileNotFoundError(ProfileLoadError):
    """Raised when a requested profile_id does not exist in the registry."""


class DuplicateProfileError(ProfileLoadError):
    """Raised when two distinct profile files declare the same profile_id."""


class _UniqueKeySafeLoader(yaml.SafeLoader):
    """SafeLoader subclass rejecting duplicate or unhashable mapping keys at all levels."""

    def _validate_merge_sources(
        self,
        node: yaml.MappingNode,
        ancestors: Optional[Set[int]] = None,
    ) -> None:
        active = set() if ancestors is None else ancestors
        node_id = id(node)
        if node_id in active:
            raise ProfileLoadError("Invalid cyclic YAML merge in profile payload.")
        active.add(node_id)
        try:
            merge_tag_count = 0
            for key_node, value_node in node.value:
                if key_node.tag != "tag:yaml.org,2002:merge":
                    continue
                merge_tag_count += 1
                if merge_tag_count > 1:
                    raise ProfileLoadError(
                        "Duplicate YAML mapping key detected in profile payload."
                    )
                if isinstance(value_node, yaml.MappingNode):
                    self._construct_unique_mapping(
                        value_node,
                        deep=False,
                        ancestors=active,
                    )
                elif isinstance(value_node, yaml.SequenceNode):
                    merged_keys: Dict[Any, bool] = {}
                    saw_nan = False
                    for subnode in value_node.value:
                        if not isinstance(subnode, yaml.MappingNode):
                            continue
                        sub_map = self._construct_unique_mapping(
                            subnode,
                            deep=False,
                            ancestors=active,
                        )
                        for sub_key in sub_map:
                            if isinstance(sub_key, float) and math.isnan(sub_key):
                                if saw_nan:
                                    raise ProfileLoadError(
                                        "Duplicate YAML mapping key detected in profile payload."
                                    )
                                saw_nan = True
                            elif sub_key in merged_keys:
                                raise ProfileLoadError(
                                    "Duplicate YAML mapping key detected in profile payload."
                                )
                            else:
                                merged_keys[sub_key] = True
        finally:
            active.discard(node_id)

    def _construct_unique_mapping(
        self,
        node: yaml.Node,
        deep: bool = False,
        ancestors: Optional[Set[int]] = None,
    ) -> Dict[Any, Any]:
        if not isinstance(node, yaml.MappingNode):
            raise ProfileLoadError("Invalid YAML syntax in profile payload.")

        self._validate_merge_sources(node, ancestors=ancestors)
        self.flatten_mapping(node)

        mapping: Dict[Any, Any] = {}
        saw_nan_key = False
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            unhashable = False
            is_duplicate = False
            try:
                is_duplicate = key in mapping
            except TypeError:
                unhashable = True
            if unhashable:
                raise ProfileLoadError(
                    "Invalid unhashable YAML key in profile payload."
                ) from None

            if isinstance(key, float) and math.isnan(key):
                if saw_nan_key:
                    raise ProfileLoadError(
                        "Duplicate YAML mapping key detected in profile payload."
                    )
                saw_nan_key = True
            elif is_duplicate:
                raise ProfileLoadError(
                    "Duplicate YAML mapping key detected in profile payload."
                )

            mapping[key] = self.construct_object(value_node, deep=deep)
        return mapping

    def construct_mapping(
        self,
        node: yaml.Node,
        deep: bool = False,
    ) -> Dict[Any, Any]:
        return self._construct_unique_mapping(node, deep=deep)


@dataclass(frozen=True)
class LoadedProfile:
    """Validated Profile paired with the SHA-256 digest of its exact raw YAML bytes."""

    profile: Profile
    sha256: str

    def __post_init__(self) -> None:
        if not isinstance(self.profile, Profile):
            raise TypeError("profile must be an instance of Profile.")
        if not isinstance(self.sha256, str) or not _HEX_SHA256_RE.fullmatch(self.sha256):
            raise ValueError("sha256 must be a 64-character hexadecimal string.")
        object.__setattr__(self, "sha256", self.sha256.lower())


def _format_sanitized_validation_error(exc: ValidationError) -> str:
    parts: List[str] = []
    for err in exc.errors(include_url=False, include_input=False):
        loc = ".".join(str(item) for item in err.get("loc", ()))
        msg = str(err.get("msg", "validation error"))
        parts.append(f"{loc}: {msg}" if loc else msg)
    if parts:
        return f"Profile schema validation failed ({'; '.join(parts)})."
    return "Profile schema validation failed."


def load_profile_from_bytes(raw_bytes: bytes) -> LoadedProfile:
    """Compute raw SHA-256 and parse/validate a YAML profile completely offline."""
    if not isinstance(raw_bytes, bytes):
        raise ProfileLoadError("Profile payload must be raw bytes.")

    digest = hashlib.sha256(raw_bytes).hexdigest()

    decode_err: Optional[ProfileLoadError] = None
    try:
        yaml_text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        decode_err = ProfileLoadError("Profile payload is not valid UTF-8.")
    if decode_err is not None:
        raise decode_err from None

    parse_err: Optional[ProfileLoadError] = None
    try:
        parsed = yaml.load(yaml_text, Loader=_UniqueKeySafeLoader)
    except ProfileLoadError as exc:
        exc.__cause__ = None
        exc.__context__ = None
        parse_err = exc
    except (yaml.YAMLError, ValueError, TypeError, RecursionError):
        parse_err = ProfileLoadError("Invalid YAML syntax in profile payload.")
    if parse_err is not None:
        parse_err.__cause__ = None
        parse_err.__context__ = None
        raise parse_err from None

    if parsed is None:
        raise ProfileValidationError("Profile YAML document is empty.")

    if not isinstance(parsed, dict):
        raise ProfileValidationError("Profile YAML root must be a mapping.")

    val_err: Optional[ProfileValidationError] = None
    try:
        profile = Profile.model_validate(parsed)
    except ValidationError as exc:
        try:
            msg = _format_sanitized_validation_error(exc)
        except RecursionError:
            msg = "Profile payload exceeds maximum nesting depth."
        val_err = ProfileValidationError(msg)
    except RecursionError:
        val_err = ProfileValidationError("Profile payload exceeds maximum nesting depth.")
    if val_err is not None:
        raise val_err from None

    return LoadedProfile(profile=profile, sha256=digest)


def load_profile_from_file(path: Union[Path, str]) -> LoadedProfile:
    """Read raw YAML bytes from disk and validate without leaking filesystem paths."""
    io_err: Optional[ProfileLoadError] = None
    raw_bytes = b""
    try:
        file_path = Path(path)
        if file_path.is_dir():
            raise ProfileLoadError("Target profile resource is not a regular file.")
        raw_bytes = file_path.read_bytes()
    except ProfileLoadError as exc:
        exc.__context__ = None
        raise exc from None
    except (OSError, RuntimeError, ValueError):
        io_err = ProfileLoadError("Unable to read profile file.")
    if io_err is not None:
        raise io_err from None

    return load_profile_from_bytes(raw_bytes)


def _discover_yaml_files(directory: Path) -> List[Path]:
    """Recursively discover *.yaml / *.yml files under directory in deterministic order."""
    discovered: List[Tuple[str, Path]] = []

    def _on_walk_error(_err: OSError) -> None:
        raise ProfileLoadError("Unable to traverse profile directory.") from None

    scan_err: Optional[ProfileLoadError] = None
    try:
        for dirpath, dirnames, filenames in os.walk(directory, onerror=_on_walk_error):
            dirnames.sort()
            filenames.sort()
            current_dir = Path(dirpath)
            for filename in filenames:
                suffix = Path(filename).suffix.lower()
                if suffix not in (".yaml", ".yml"):
                    continue
                candidate = current_dir / filename
                if candidate.is_symlink() and not candidate.exists():
                    raise ProfileLoadError("Broken symbolic link encountered in profile directory.")
                if not candidate.is_file():
                    continue
                rel_key = candidate.relative_to(directory).as_posix()
                discovered.append((rel_key, candidate))
    except ProfileLoadError as exc:
        exc.__context__ = None
        raise exc from None
    except (OSError, RuntimeError, ValueError):
        scan_err = ProfileLoadError("Unable to scan profile directory.")
    if scan_err is not None:
        raise scan_err from None

    discovered.sort(key=lambda item: item[0])
    return [item[1] for item in discovered]


class ProfileRegistry:
    """Deterministic, fail-closed registry of YAML profiles loaded from directories."""

    def __init__(
        self,
        directories: Optional[Iterable[Union[Path, str]]] = None,
    ) -> None:
        self._profiles: Dict[str, LoadedProfile] = {}
        if directories is not None:
            if isinstance(directories, (str, Path)):
                dir_list: List[Union[Path, str]] = [directories]
            else:
                dir_list = list(directories)
            self._load_directories(dir_list)

    @classmethod
    def from_directories(
        cls,
        directories: Iterable[Union[Path, str]],
    ) -> ProfileRegistry:
        return cls(directories=directories)

    def _load_directories(self, directories: List[Union[Path, str]]) -> None:
        seen_resolved_files: Set[Path] = set()

        for raw_dir in directories:
            dir_err: Optional[ProfileLoadError] = None
            resolved_root: Optional[Path] = None
            try:
                dir_path = Path(raw_dir)
                if not dir_path.exists():
                    raise ProfileLoadError("Configured profile directory does not exist.")
                if not dir_path.is_dir():
                    raise ProfileLoadError("Configured profile root is not a directory.")
                resolved_root = dir_path.resolve(strict=True)
            except ProfileLoadError as exc:
                exc.__context__ = None
                raise exc from None
            except (OSError, RuntimeError, ValueError):
                dir_err = ProfileLoadError("Unable to access configured profile directory.")
            if dir_err is not None or resolved_root is None:
                raise (dir_err or ProfileLoadError("Unable to access configured profile directory.")) from None

            candidates = _discover_yaml_files(resolved_root)
            for candidate in candidates:
                resolve_err: Optional[ProfileLoadError] = None
                resolved_file: Optional[Path] = None
                try:
                    resolved_file = candidate.resolve(strict=True)
                except (OSError, RuntimeError, ValueError):
                    resolve_err = ProfileLoadError("Unable to resolve profile file.")
                if resolve_err is not None or resolved_file is None:
                    raise (resolve_err or ProfileLoadError("Unable to resolve profile file.")) from None

                if resolved_file in seen_resolved_files:
                    continue
                seen_resolved_files.add(resolved_file)

                loaded = load_profile_from_file(resolved_file)
                profile_id = loaded.profile.profile_id
                if profile_id in self._profiles:
                    raise DuplicateProfileError(
                        f"Duplicate profile_id '{profile_id}' detected."
                    )
                self._profiles[profile_id] = loaded

    def list_ids(self) -> List[str]:
        return sorted(self._profiles.keys())

    def get(self, profile_id: str) -> LoadedProfile:
        if not isinstance(profile_id, str) or profile_id not in self._profiles:
            raise ProfileNotFoundError("Requested profile was not found in registry.")
        return self._profiles[profile_id]

    def contains(self, profile_id: str) -> bool:
        return isinstance(profile_id, str) and profile_id in self._profiles

    def __contains__(self, profile_id: object) -> bool:
        return isinstance(profile_id, str) and profile_id in self._profiles

    def __len__(self) -> int:
        return len(self._profiles)
