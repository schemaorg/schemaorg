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

# Matches a YYYY_MM epoch token not adjacent to other digits, e.g.
# "2026_11.json", "stats_2026_09.json", "data_2026_11.csv"; does not match
# "12345_67.json" or "2026-11.json".
_EPOCH_RE: re.Pattern[str] = re.compile(r"(?<!\d)(\d{4}_\d{2})(?!\d)")
# Matches a 4-digit ASCII year directory, e.g. "2026"; does not match "26",
# "20260", or non-ASCII digits such as "\u0662\u0660\u0662\u0666".
_YEAR_DIR_RE: re.Pattern[str] = re.compile(r"[0-9]{4}")
# Matches a 2-digit ASCII month directory, e.g. "09", "11", "13" (calendar
# validity is checked in epochs()); does not match "9", "009", or "\u0660\u0669".
_MONTH_DIR_RE: re.Pattern[str] = re.compile(r"[0-9]{2}")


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
        """Private method to list files in a provider's YYYY/MM directories."""
        provider_dir = self.base_dir / provider
        if not provider_dir.is_dir():
            return []
        return sorted(
            p
            for year_dir in provider_dir.iterdir()
            if _YEAR_DIR_RE.fullmatch(year_dir.name) and year_dir.is_dir()
            for month_dir in year_dir.iterdir()
            if _MONTH_DIR_RE.fullmatch(month_dir.name) and month_dir.is_dir()
            for p in month_dir.iterdir()
            if p.is_file() and (not ext or p.suffix == f".{ext}")
        )

    def epochs(
        self, provider: str, ext: str | None = "json"
    ) -> dict[datetime.datetime, Path]:
        """Provides the stats files found in a provider's YYYY/MM directories."""
        result: dict[datetime.datetime, Path] = {}
        for f in self._list_files(provider, ext):
            if "summary" in f.name:
                continue
            m = _EPOCH_RE.search(f.name)
            if m is None:
                continue
            token = m.group(1)
            try:
                epoch = datetime.datetime.strptime(token, "%Y_%m")
            except ValueError as exc:
                raise ValueError(
                    f"Invalid epoch {token!r} in {f}: {exc}"
                ) from exc
            folder_token = f"{f.parent.parent.name}_{f.parent.name}"
            if token != folder_token:
                raise ValueError(
                    f"Epoch {token!r} does not match directory "
                    f"{f.parent.parent.name}/{f.parent.name} in {f}"
                )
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
            return json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid JSON in {path}: {exc}") from exc

    def _read_csv(self, file_path: Path | str) -> list[dict[str, str]]:
        """Private method to read and parse a CSV file."""
        with Path(file_path).open(encoding="utf-8", newline="") as f:
            return [
                {field.strip(): val for field, val in row.items()}
                for row in csv.DictReader(f)
            ]

    def get_stats(
        self, providers: Sequence[str] | None = None
    ) -> list[StatsProvider]:
        """Returns a list of StatsProvider objects."""
        available = self.providers()
        if not available and self.base_dir.is_dir():
            raise ValueError(f"No stats providers found under {self.base_dir}")
        selected = (
            available
            if providers is None
            else [p for p in available if p in providers]
        )

        result: list[StatsProvider] = []
        for provider in selected:
            epochs = self.epochs(provider)
            if not epochs:
                raise ValueError(
                    f"No JSON epochs found for stats provider {provider!r} "
                    f"under {self.base_dir / provider}"
                )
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
                entry_name = (
                    raw_name.strip() if isinstance(raw_name, str) else ""
                )
                bucket = (
                    raw_bucket.strip() if isinstance(raw_bucket, str) else ""
                )
                if not entry_name or not bucket:
                    raise ValueError(
                        f"Stats entry {idx} in {json_file} must have non-empty "
                        "'Name' and 'Domain Bucket' strings"
                    )
                normalized_name = unicodedata.normalize("NFC", entry_name)
                if normalized_name in stats_map:
                    raise ValueError(
                        f"Duplicate Name {normalized_name!r} in {json_file}"
                    )
                stats_map[normalized_name] = bucket

            display_name = provider.capitalize()
            result.append(
                StatsProvider(
                    provider_id=provider,
                    name=display_name,
                    description=(
                        f"Based on monthly aggregations from {display_name}'s web index."
                    ),
                    date=latest_epoch.strftime("%B %Y"),
                    stats_map=stats_map,
                )
            )

        return result
