"""Module that handles layout and parsing of dynamic public stats providers."""

from collections.abc import Sequence
import csv
from dataclasses import dataclass
import datetime
import json
import logging
from pathlib import Path
import re
from typing import Any
import unicodedata

from schemaorg.layout.domain import Domain
from schemaorg.layout.input_layout import InputLayout

log: logging.Logger = logging.getLogger(__name__)

# Token-anchored so prefixes like stats_YYYY_MM or data-YYYY_MM still match
# while substrings of longer numeric names (e.g. 12345_67) do not.
_EPOCH_RE: re.Pattern[str] = re.compile(
    r"(?<![A-Za-z0-9])([0-9]{4}_[0-9]{2})(?![A-Za-z0-9])"
)
_UNSAFE_CATEGORIES: frozenset[str] = frozenset({"Cc", "Cf", "Cs", "Zl", "Zp"})


def _has_unsafe_unicode(value: str) -> bool:
    return any(unicodedata.category(ch) in _UNSAFE_CATEGORIES for ch in value)


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError(f"Duplicate JSON object key in {[k for k, _ in pairs]!r}")
    return obj


def _reject_nonstandard_constant(token: str) -> Any:
    raise ValueError(f"Non-standard JSON constant {token!r}")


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

    def providers(self) -> list[str]:
        """Lists the providers (subdirs) present in the stats dir."""
        if not self.base_dir.is_dir():
            return []
        return sorted(
            subdir.name
            for subdir in self.base_dir.iterdir()
            if subdir.is_dir() and not subdir.name.startswith(".")
        )

    def _list_files(
        self, provider: str, ext: str | None = None
    ) -> list[Path]:
        """Private method to list the files in a provider's directory."""
        provider_dir = self.base_dir / provider
        if not provider_dir.is_dir():
            return []
        return sorted(
            p
            for p in provider_dir.iterdir()
            if p.is_file()
            and not p.name.startswith(".")
            and (not ext or p.suffix == f".{ext}")
        )

    def epochs(
        self, provider: str, ext: str | None = "json"
    ) -> dict[datetime.datetime, Path]:
        """Returns non-summary stats files keyed by epoch for a provider."""
        result: dict[datetime.datetime, Path] = {}
        for f in self._list_files(provider, ext):
            if "summary" in f.name.lower():
                continue
            matches = _EPOCH_RE.findall(f.stem)
            if not matches:
                continue
            if len(matches) > 1:
                raise ValueError(f"Ambiguous epoch tokens {matches!r} in {f}")
            token = matches[0]
            try:
                epoch = datetime.datetime.strptime(token, "%Y_%m")
            except ValueError as exc:
                raise ValueError(
                    f"Invalid epoch {token!r} in {f}: {exc}"
                ) from exc
            if epoch in result:
                raise ValueError(
                    f"Duplicate epoch {token} for provider {provider!r}: "
                    f"{result[epoch]} and {f}"
                )
            result[epoch] = f
        return result

    def _read_json(self, file_path: Path | str) -> Any:
        """Private method to read and parse a JSON file."""
        path = Path(file_path)
        try:
            return json.loads(
                path.read_text(encoding="utf-8"),
                object_pairs_hook=_reject_duplicate_keys,
                parse_constant=_reject_nonstandard_constant,
            )
        except (ValueError, RecursionError) as exc:
            raise ValueError(f"Invalid JSON in {path}: {exc}") from exc

    def _read_csv(self, file_path: Path | str) -> list[dict[str, str]]:
        """Private method to read and parse a CSV file."""
        path = Path(file_path)
        try:
            with path.open(encoding="utf-8", newline="") as f:
                reader = csv.reader(f, strict=True)
                header = next(reader, None)
                if not header:
                    raise ValueError(f"Invalid CSV header in {path}: {header!r}")
                stripped_fields = [name.strip() for name in header]
                if any(not name for name in stripped_fields) or len(
                    set(stripped_fields)
                ) != len(stripped_fields):
                    raise ValueError(f"Invalid CSV header in {path}: {header!r}")
                rows: list[dict[str, str]] = []
                for row in reader:
                    if len(row) != len(stripped_fields):
                        raise ValueError(
                            f"Malformed CSV row in {path}: {row!r}"
                        )
                    rows.append(dict(zip(stripped_fields, row)))
                return rows
        except (csv.Error, UnicodeDecodeError) as exc:
            raise ValueError(f"Invalid CSV in {path}: {exc}") from exc

    def get_stats(
        self, providers: Sequence[str] | None = None
    ) -> list[StatsProvider]:
        """Returns a list of StatsProvider objects."""
        available = self.providers()
        if providers is None:
            selected = available
        else:
            if isinstance(providers, str):
                raise TypeError(
                    "providers must be a sequence of provider names, not str"
                )
            available_set = set(available)
            requested = set(providers)
            for missing in dict.fromkeys(providers):
                if missing not in available_set:
                    log.warning(
                        "Requested stats provider %r not found under %s",
                        missing,
                        self.base_dir,
                    )
            selected = [p for p in available if p in requested]

        result: list[StatsProvider] = []
        for provider in selected:
            epochs = self.epochs(provider)
            if not epochs:
                log.warning(
                    "Skipping stats provider %r: no JSON epochs found under %s",
                    provider,
                    self.base_dir / provider,
                )
                continue
            latest_epoch = max(epochs)
            json_file = epochs[latest_epoch]

            data = self._read_json(json_file)
            if not isinstance(data, list) or not data:
                raise ValueError(
                    f"Stats file {json_file} must be a non-empty JSON array"
                )

            stats_map: dict[str, str] = {}
            for idx, entry in enumerate(data):
                if not isinstance(entry, dict):
                    raise ValueError(
                        f"Stats entry {idx} in {json_file} must be an object"
                    )
                raw_name = entry.get("Name")
                raw_bucket = entry.get("Domain Bucket")
                if not isinstance(raw_name, str) or not raw_name.strip():
                    raise ValueError(
                        f"Stats entry {idx} in {json_file} has missing or empty 'Name'"
                    )
                if not isinstance(raw_bucket, str) or not raw_bucket.strip():
                    raise ValueError(
                        f"Stats entry {idx} in {json_file} has missing or empty "
                        "'Domain Bucket'"
                    )
                stripped_name = raw_name.strip()
                stripped_bucket = raw_bucket.strip()
                if _has_unsafe_unicode(stripped_name):
                    raise ValueError(
                        f"Stats entry {idx} in {json_file} has unsafe unicode in 'Name'"
                    )
                if _has_unsafe_unicode(stripped_bucket):
                    raise ValueError(
                        f"Stats entry {idx} in {json_file} has unsafe unicode in "
                        "'Domain Bucket'"
                    )
                normalized_name = unicodedata.normalize("NFC", stripped_name)
                if normalized_name in stats_map:
                    raise ValueError(
                        f"Duplicate Name {normalized_name!r} in {json_file}"
                    )
                stats_map[normalized_name] = stripped_bucket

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
