#!/usr/bin/env python3
"""Deprecated shim forwarding to `release`."""

from __future__ import annotations

from collections.abc import Sequence
import sys

from scripts import release


def main(argv: Sequence[str] | None = None) -> None:
    print(
        "Note: software/scripts/schemaversion.py is deprecated and will be removed.\n"
        "Use `release` to cut and record a new release in versions.json "
        "(or read versions.json directly).",
        file=sys.stderr,
    )
    release.main(argv)


if __name__ == "__main__":
    main()
