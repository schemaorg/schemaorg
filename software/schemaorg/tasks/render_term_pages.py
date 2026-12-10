"""Floating task that renders HTML definition pages for schema.org terms."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
import logging
from pathlib import Path
from typing import Any
import unicodedata

from schemaorg.executor import (
    SEQUENTIAL,
    TaskExecutor,
    shard_sequence,
)
from schemaorg.layout import Domain, OutputLayout
from schemaorg.progress import ProgressReporter
from schemaorg.site_bundle import SiteBundle
from schemaorg.template_renderer import TemplateRenderer


def term_output_path(output_layout: OutputLayout, term_id: str) -> Path:
    """Resolve the destination HTML file path for a term identifier."""
    if not term_id:
        raise ValueError("Empty term_id")
    first = term_id[0]
    if first.islower():
        sub_dir = "properties"
    elif first.isupper() or first.isdigit():
        sub_dir = "types"
    else:
        raise ValueError(f"Invalid term_id: '{term_id}'")
    return output_layout.file(
        Domain.TERMS, f"{sub_dir}/{first}/{term_id}.html"
    )


@dataclass(frozen=True)
class RenderTermPagesTask:
    """Renders term HTML pages from a SiteBundle into an OutputLayout."""

    bundle: SiteBundle
    output_layout: OutputLayout
    build_opts: Sequence[str]
    term_ids: Sequence[str]
    progress: ProgressReporter
    executor: TaskExecutor = SEQUENTIAL

    def _stats_badges(self, uri: str) -> list[dict[str, str]]:
        if not uri:
            return []
        cleaned = unicodedata.normalize("NFC", uri.strip())
        return [
            {
                "provider_name": provider.name,
                "badge": badge,
                "date": provider.date,
                "description": provider.description,
            }
            for provider in self.bundle.stats_providers
            if (badge := provider.stats_map.get(cleaned))
        ]

    def run(self) -> int:
        if not any(self.term_ids):
            return 0
        term_list = (
            [v.id for v in self.bundle.catalog.all_views()]
            if any(t.strip().upper() == "ALL" for t in self.term_ids)
            else list(self.term_ids)
        )
        if not term_list:
            return 0

        workers = self.executor.effective_workers
        shard_count = 1 if workers <= 1 else min(len(term_list), workers * 4)
        shards = shard_sequence(term_list, shard_count)
        renderer = TemplateRenderer(
            self.bundle.input_layout,
            self.bundle.target_version,
            self.build_opts,
        )
        template = renderer.get_template("terms/TermPage.j2")

        def _render_shard(
            shard: tuple[str, ...],
        ) -> tuple[int, int, str, list[str]]:
            shard_written = 0
            missing: list[str] = []

            for term_id in shard:
                term = self.bundle.catalog.get(term_id)
                if term is None:
                    missing.append(term_id)
                    continue

                try:
                    extra_vars: dict[str, Any] = {
                        "title": term.label,
                        "term": term,
                        "jsonldPayload": self.bundle.jsonld_index.render_for(
                            term
                        ),
                        "examples": self.bundle.examples.examplesForTerm(
                            term.id
                        ),
                        "stats_badges": self._stats_badges(term.uri),
                    }
                    html = renderer.render(template, extra_vars)
                    term_output_path(self.output_layout, term.id).write_text(
                        html, encoding="utf-8"
                    )
                    shard_written += 1
                except Exception as exc:
                    exc.add_note(f"While building term_id {term_id}")
                    raise

            return shard_written, len(shard), shard[-1], missing

        written = 0
        with self.progress.task(
            "Rendering term pages",
            total=len(term_list),
            unit="pages",
        ) as p:
            for shard_written, shard_total, last_term, missing in (
                self.executor.map(_render_shard, shards)
            ):
                for missing_id in missing:
                    p.log(f"No such term: {missing_id}", logging.ERROR)
                written += shard_written
                p.step(last_term)
                p.advance(shard_total)

        return written
