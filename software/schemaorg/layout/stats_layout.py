"""Module that handles layout and parsing of dynamic public stats providers."""

from collections.abc import Sequence
import csv
from dataclasses import dataclass
import datetime
import json
from pathlib import Path
import re
from typing import Any
import unicodedata

from schemaorg.layout.domain import Domain
from schemaorg.layout.input_layout import InputLayout

_PROVIDER_RE: re.Pattern[str] = re.compile(r"[a-z](?:[a-z0-9-]*[a-z0-9])?")
_DETAIL_FILE_RE: re.Pattern[str] = re.compile(
    r"(?:(?:stats|data)_)?([0-9]{4}_[0-9]{2})\.(csv|json)"
)
_SUMMARY_FILE_RE: re.Pattern[str] = re.compile(
    r"summary_([0-9]{4}_[0-9]{2})\.json"
)
_MIN_EPOCH_YEAR = 2000
_MAX_EPOCH_YEAR = 2100
_ALLOWED_EXTS: frozenset[str] = frozenset({"csv", "json"})
_ALLOWED_ENTRY_KEYS: frozenset[str] = frozenset({"Class", "Name", "Domain Bucket"})
_ALLOWED_CLASSES: frozenset[str] = frozenset({"Itemtype", "Predicate"})


def _fmt_path(path: Path) -> str:
    # Escape any surrogate bytes from odd filesystem names so errors stay UTF-8 safe.
    return str(path).encode("utf-8", "backslashreplace").decode("utf-8")


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError(f"Duplicate JSON object key in {[k for k, _ in pairs]!r}")
    return obj


def _reject_nonstandard_constant(token: str) -> Any:
    raise ValueError(f"Non-standard JSON constant {token!r}")


def _parse_epoch(token: str, path: Path) -> datetime.datetime:
    try:
        epoch = datetime.datetime.strptime(token, "%Y_%m")
    except ValueError as exc:
        raise ValueError(
            f"Invalid epoch {token!r} in {_fmt_path(path)}: {exc}"
        ) from exc
    if not (_MIN_EPOCH_YEAR <= epoch.year <= _MAX_EPOCH_YEAR):
        raise ValueError(
            f"Epoch year {epoch.year:04d} out of supported range "
            f"{_MIN_EPOCH_YEAR}..{_MAX_EPOCH_YEAR} in {_fmt_path(path)}"
        )
    return epoch


@dataclass
class StatsProvider:
    provider_id: str
    name: str
    description: str
    date: str
    stats_map: dict[str, str]


class StatsLayout:
    """Handles layout and file discovery for public statistics."""

    def __init__(self, layout: InputLayout) -> None:
        self.base_dir: Path = layout.dir(Domain.PUBLIC_STATS)

    def _base_exists(self) -> bool:
        for candidate in (self.base_dir.parent, self.base_dir):
            if candidate.is_symlink():
                raise ValueError(
                    f"Symlink not allowed in public stats path: {_fmt_path(candidate)}"
                )
        if self.base_dir.parent.exists() and not self.base_dir.parent.is_dir():
            raise ValueError(
                f"Public stats parent is not a directory: {_fmt_path(self.base_dir.parent)}"
            )
        if not self.base_dir.exists():
            return False
        if not self.base_dir.is_dir():
            raise ValueError(
                f"Public stats path is not a directory: {_fmt_path(self.base_dir)}"
            )
        return True

    def _validate_provider_name(self, provider: Any) -> None:
        if not isinstance(provider, str) or _PROVIDER_RE.fullmatch(provider) is None:
            raise ValueError(f"Invalid stats provider name: {provider!r}")

    def providers(self) -> list[str]:
        """Lists validated provider subdirs present in the stats dir."""
        if not self._base_exists():
            return []
        result: list[str] = []
        for entry in sorted(self.base_dir.iterdir()):
            if entry.is_symlink():
                raise ValueError(
                    f"Symlink not allowed under public stats: {_fmt_path(entry)}"
                )
            if entry.name.startswith("."):
                continue
            if entry.is_dir():
                if _PROVIDER_RE.fullmatch(entry.name) is None:
                    raise ValueError(
                        f"Invalid stats provider directory {entry.name!r} "
                        f"under {_fmt_path(self.base_dir)}"
                    )
                result.append(entry.name)
            elif entry.is_file() and entry.name == "README.md":
                continue
            else:
                raise ValueError(
                    f"Unexpected entry under public stats: {_fmt_path(entry)}"
                )
        return result

    def _scan_provider(
        self, provider: str
    ) -> tuple[
        dict[str, dict[datetime.datetime, Path]],
        dict[datetime.datetime, Path],
    ]:
        self._validate_provider_name(provider)
        detail: dict[str, dict[datetime.datetime, Path]] = {"csv": {}, "json": {}}
        summaries: dict[datetime.datetime, Path] = {}
        if not self._base_exists():
            return detail, summaries
        provider_dir = self.base_dir / provider
        if provider_dir.is_symlink():
            raise ValueError(
                f"Symlink not allowed under public stats: {_fmt_path(provider_dir)}"
            )
        if not provider_dir.exists():
            return detail, summaries
        if not provider_dir.is_dir():
            raise ValueError(
                f"Stats provider path is not a directory: {_fmt_path(provider_dir)}"
            )
        for entry in sorted(provider_dir.iterdir()):
            if entry.is_symlink():
                raise ValueError(
                    f"Symlink not allowed in provider {provider!r}: {_fmt_path(entry)}"
                )
            if entry.name.startswith("."):
                continue
            if entry.is_dir():
                raise ValueError(
                    f"Unexpected subdirectory {_fmt_path(entry)} in provider "
                    f"{provider!r}; nested layouts are not supported"
                )
            if not entry.is_file():
                raise ValueError(
                    f"Unexpected non-file entry in provider {provider!r}: "
                    f"{_fmt_path(entry)}"
                )
            summary_match = _SUMMARY_FILE_RE.fullmatch(entry.name)
            if summary_match is not None:
                epoch = _parse_epoch(summary_match.group(1), entry)
                summaries[epoch] = entry
                continue
            detail_match = _DETAIL_FILE_RE.fullmatch(entry.name)
            if detail_match is None:
                raise ValueError(
                    f"Unrecognized stats file in provider {provider!r}: "
                    f"{_fmt_path(entry)}"
                )
            token, file_ext = detail_match.group(1), detail_match.group(2)
            epoch = _parse_epoch(token, entry)
            bucket = detail[file_ext]
            if epoch in bucket:
                raise ValueError(
                    f"Duplicate epoch {token} for provider {provider!r}: "
                    f"{_fmt_path(bucket[epoch])} and {_fmt_path(entry)}"
                )
            bucket[epoch] = entry
        return detail, summaries

    def _list_files(
        self, provider: str, ext: str | None = None
    ) -> list[Path]:
        """Private method to list validated stats files in a provider's directory."""
        if ext is not None and (not isinstance(ext, str) or ext not in _ALLOWED_EXTS):
            raise ValueError(f"Unsupported stats extension {ext!r}")
        detail, summaries = self._scan_provider(provider)
        files: list[Path] = []
        for file_ext in ("csv", "json"):
            if ext is None or ext == file_ext:
                files.extend(detail[file_ext].values())
        if ext is None or ext == "json":
            files.extend(summaries.values())
        return sorted(files)

    def epochs(
        self, provider: str, ext: str | None = "json"
    ) -> dict[datetime.datetime, Path]:
        """Returns non-summary stats files keyed by epoch for a provider."""
        if ext is not None and (not isinstance(ext, str) or ext not in _ALLOWED_EXTS):
            raise ValueError(f"Unsupported stats extension {ext!r}")
        detail, _ = self._scan_provider(provider)
        if ext is not None:
            return dict(detail[ext])
        overlap = set(detail["csv"]) & set(detail["json"])
        if overlap:
            first = min(overlap)
            raise ValueError(
                f"Duplicate epoch {first.year:04d}_{first.month:02d} for provider "
                f"{provider!r}: {_fmt_path(detail['csv'][first])} and "
                f"{_fmt_path(detail['json'][first])}"
            )
        merged = {**detail["csv"], **detail["json"]}
        return dict(sorted(merged.items(), key=lambda kv: kv[1]))

    def _check_read_path(self, path: Path) -> None:
        if ".." in path.parts:
            raise ValueError(
                f"Parent traversal not allowed in stats path: {_fmt_path(path)}"
            )
        try:
            rel = path.relative_to(self.base_dir)
        except ValueError as exc:
            raise ValueError(
                f"Stats path {_fmt_path(path)} is not under "
                f"{_fmt_path(self.base_dir)}"
            ) from exc
        if not rel.parts:
            raise ValueError(
                f"Stats path {_fmt_path(path)} must name a file under "
                f"{_fmt_path(self.base_dir)}"
            )
        for candidate in (self.base_dir.parent, self.base_dir):
            if candidate.is_symlink():
                raise ValueError(
                    f"Symlink not allowed in public stats path: {_fmt_path(candidate)}"
                )
        cur = self.base_dir
        for part in rel.parts:
            cur = cur / part
            if cur.is_symlink():
                raise ValueError(
                    f"Symlink not allowed for stats file: {_fmt_path(cur)}"
                )

    def _read_json(self, file_path: Path | str) -> Any:
        """Private method to read and parse a JSON file."""
        path = Path(file_path)
        self._check_read_path(path)
        try:
            return json.loads(
                path.read_text(encoding="utf-8"),
                object_pairs_hook=_reject_duplicate_keys,
                parse_constant=_reject_nonstandard_constant,
            )
        except (ValueError, RecursionError) as exc:
            raise ValueError(f"Invalid JSON in {_fmt_path(path)}: {exc}") from exc

    def _read_csv(self, file_path: Path | str) -> list[dict[str, str]]:
        """Private method to read and parse a CSV file."""
        path = Path(file_path)
        self._check_read_path(path)
        try:
            with path.open(encoding="utf-8", newline="") as f:
                reader = csv.reader(f, strict=True)
                header = next(reader, None)
                if not header:
                    raise ValueError(
                        f"Invalid CSV header in {_fmt_path(path)}: {header!r}"
                    )
                stripped_fields = [name.strip() for name in header]
                if any(not name for name in stripped_fields) or len(
                    set(stripped_fields)
                ) != len(stripped_fields):
                    raise ValueError(
                        f"Invalid CSV header in {_fmt_path(path)}: {header!r}"
                    )
                rows: list[dict[str, str]] = []
                for row in reader:
                    if len(row) != len(stripped_fields):
                        raise ValueError(
                            f"Malformed CSV row in {_fmt_path(path)}: {row!r}"
                        )
                    rows.append(dict(zip(stripped_fields, row)))
                return rows
        except (csv.Error, UnicodeDecodeError) as exc:
            raise ValueError(f"Invalid CSV in {_fmt_path(path)}: {exc}") from exc

    def get_stats(
        self, providers: Sequence[str] | None = None
    ) -> list[StatsProvider]:
        """Returns a list of StatsProvider objects."""
        if isinstance(providers, (str, bytes, bytearray)):
            raise TypeError(
                "providers must be a sequence of provider names, not str/bytes"
            )
        available = self.providers()
        if not available and self.base_dir.is_dir():
            raise ValueError(
                f"No stats providers found under {_fmt_path(self.base_dir)}"
            )
        if providers is None:
            selected = available
        else:
            available_set = set(available)
            requested: dict[str, None] = {}
            for name in providers:
                self._validate_provider_name(name)
                if name not in available_set:
                    raise ValueError(
                        f"Requested stats provider {name!r} not found under "
                        f"{_fmt_path(self.base_dir)}"
                    )
                requested[name] = None
            selected = [p for p in available if p in requested]

        result: list[StatsProvider] = []
        for provider in selected:
            detail, summaries = self._scan_provider(provider)
            json_epochs = detail["json"]
            if not json_epochs:
                raise ValueError(
                    f"No JSON epochs found for stats provider {provider!r} "
                    f"under {_fmt_path(self.base_dir / provider)}"
                )
            dangling_csv = sorted(set(detail["csv"]) - set(json_epochs))
            if dangling_csv:
                raise ValueError(
                    f"CSV stats missing paired JSON for provider {provider!r}: "
                    f"{[_fmt_path(detail['csv'][e]) for e in dangling_csv]!r}"
                )
            dangling_summary = sorted(set(summaries) - set(json_epochs))
            if dangling_summary:
                raise ValueError(
                    f"Summary stats missing paired JSON for provider {provider!r}: "
                    f"{[_fmt_path(summaries[e]) for e in dangling_summary]!r}"
                )
            latest_epoch = max(json_epochs)
            json_file = json_epochs[latest_epoch]

            data = self._read_json(json_file)
            if not isinstance(data, list) or not data:
                raise ValueError(
                    f"Stats file {_fmt_path(json_file)} must be a non-empty JSON array"
                )

            stats_map: dict[str, str] = {}
            for idx, entry in enumerate(data):
                if not isinstance(entry, dict):
                    raise ValueError(
                        f"Stats entry {idx} in {_fmt_path(json_file)} must be an object"
                    )
                extra_keys = set(entry) - _ALLOWED_ENTRY_KEYS
                if extra_keys:
                    raise ValueError(
                        f"Stats entry {idx} in {_fmt_path(json_file)} has unexpected "
                        f"keys {sorted(extra_keys)!r}"
                    )
                if "Class" in entry:
                    raw_class = entry["Class"]
                    if not isinstance(raw_class, str) or raw_class not in _ALLOWED_CLASSES:
                        raise ValueError(
                            f"Stats entry {idx} in {_fmt_path(json_file)} has invalid "
                            "'Class'"
                        )
                raw_name = entry.get("Name")
                raw_bucket = entry.get("Domain Bucket")
                if (
                    not isinstance(raw_name, str)
                    or not raw_name
                    or raw_name != raw_name.strip()
                    or not raw_name.isprintable()
                ):
                    raise ValueError(
                        f"Stats entry {idx} in {_fmt_path(json_file)} has invalid 'Name'"
                    )
                if (
                    not isinstance(raw_bucket, str)
                    or not raw_bucket
                    or raw_bucket != raw_bucket.strip()
                    or not raw_bucket.isprintable()
                ):
                    raise ValueError(
                        f"Stats entry {idx} in {_fmt_path(json_file)} has invalid "
                        "'Domain Bucket'"
                    )
                normalized_name = unicodedata.normalize("NFC", raw_name)
                if normalized_name in stats_map:
                    raise ValueError(
                        f"Duplicate Name {normalized_name!r} in {_fmt_path(json_file)}"
                    )
                stats_map[normalized_name] = raw_bucket

            display_name = provider.capitalize()
            result.append(
                StatsProvider(
                    provider_id=provider,
                    name=display_name,
                    description=(
                        f"Based on monthly aggregations from {display_name}'s web index."
                    ),
                    date=f"{latest_epoch:%B} {latest_epoch.year:04d}",
                    stats_map=stats_map,
                )
            )

        return result
