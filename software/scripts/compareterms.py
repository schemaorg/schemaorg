#!/usr/bin/env python3
"""Compare vocabulary terms and triples between two schema.org releases or sources."""

from __future__ import annotations

import argparse
from collections.abc import Sequence
import logging
import sys

from rdflib import Graph, URIRef
from rdflib.term import Node

from schemaorg import constants
from schemaorg.layout import InputLayout
from schemaorg.progress import LogProgressReporter
from schemaorg.tasks.compare_vocabulary import (
    CompareVocabularyTask,
    VocabularyDiffReport,
)

log: logging.Logger = logging.getLogger(__name__)


def _format_predicate(qname_graph: Graph, pred: Node) -> str:
    if not isinstance(pred, URIRef):
        return str(pred)
    try:
        prefix, _, local = qname_graph.namespace_manager.compute_qname(
            pred, generate=False
        )
        return f"{prefix}:{local}" if prefix else local
    except (KeyError, ValueError):
        return str(pred)


def format_diff_report(
    report: VocabularyDiffReport,
    *,
    show_names: bool = False,
    show_triples: bool = False,
) -> str:
    """Render a VocabularyDiffReport as CLI text."""
    lines = [
        f"Current terms count {report.current_count}",
        f"Previous terms Count {report.previous_count}",
        "==========   Terms  ================",
        f"Dropped terms {len(report.dropped)}",
    ]
    if show_names:
        lines.extend(f"   Dropped term {t}" for t in report.dropped)
    lines.append(f"New terms {len(report.added)}")
    if show_names:
        lines.extend(f"   New term {t}" for t in report.added)
    lines.append(f"Changed terms {len(report.changed)}")

    if show_names or show_triples:
        qname_graph: Graph | None = None
        if show_triples:
            qname_graph = Graph(bind_namespaces="none")
            for prefix, ns_uri in report.namespaces:
                qname_graph.bind(prefix, ns_uri, override=True, replace=True)
            # Fallback bindings for prefix-less archive inputs (.nt / .nq).
            for fb_prefix, fb_uri in Graph().namespaces():
                qname_graph.bind(fb_prefix, fb_uri, override=False)
        for entry in report.changed:
            lines.append(f"   Changed term: {entry.term}")
            if qname_graph is not None:
                for s, p, o in entry.added:
                    lines.append(
                        f"       New:     {s} {_format_predicate(qname_graph, p)} {o}"
                    )
                for s, p, o in entry.dropped:
                    lines.append(
                        f"       Dropped: {s} {_format_predicate(qname_graph, p)} {o}"
                    )
    return "\n".join(lines) + "\n"


def _parse_bool_arg(value: str | bool) -> bool:
    if isinstance(value, bool):
        return value
    lowered = value.strip().lower()
    if lowered in ("yes", "true", "1", "y"):
        return True
    if lowered in ("no", "false", "0", "n"):
        return False
    raise argparse.ArgumentTypeError(f"Expected Yes or No, got {value!r}")


def main(argv: Sequence[str] | None = None) -> None:
    logging.basicConfig(level=logging.INFO)

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "-p",
        "--previous",
        help="Previous release version or path (default: latest published release in versions.json)",
    )
    parser.add_argument(
        "-c",
        "--current",
        help="Current release version, 'source', or path (default: working-tree source TTLs)",
    )
    parser.add_argument(
        "-e",
        "--exclude",
        default=[],
        action="extend",
        nargs="*",
        help="Exclude layer(s) [core|extensions|pending|attic|meta|auto|bib|...] (repeatable)",
    )
    parser.add_argument(
        "-i",
        "--include",
        default=[],
        action="extend",
        nargs="*",
        help="Include layer(s), overriding --exclude (repeatable)",
    )
    parser.add_argument(
        "-t",
        "--triples",
        nargs="?",
        const=True,
        default=False,
        type=_parse_bool_arg,
        help="Show triple differences (Yes/No or flag)",
    )
    parser.add_argument(
        "-n",
        "--names",
        nargs="?",
        const=True,
        default=False,
        type=_parse_bool_arg,
        help="List added, dropped, and changed term names (Yes/No or flag)",
    )
    args = parser.parse_args(argv)

    report = CompareVocabularyTask(
        input_layout=InputLayout(constants.PROJECT_ROOT),
        previous_spec=args.previous,
        current_spec=args.current,
        exclude_layers=args.exclude,
        include_layers=args.include,
        progress=LogProgressReporter(logger=log, log_steps=False),
    ).run()
    sys.stdout.write(
        format_diff_report(
            report, show_names=args.names, show_triples=args.triples
        )
    )


if __name__ == "__main__":
    main()
