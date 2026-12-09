#!/usr/bin/env python3
"""Deprecated shim printing the current version from versions.json."""

from __future__ import annotations

from collections.abc import Sequence
import sys

from schemaorg import constants
from schemaorg.layout import InputLayout


def main(argv: Sequence[str] | None = None) -> None:
    args = list(sys.argv[1:] if argv is None else argv)
    print(
        "Note: software/scripts/schemaversion.py is deprecated and will be removed.\n"
        "Use `release` to cut and record a new release in versions.json "
        "(or read versions.json directly).",
        file=sys.stderr,
    )
    if args:
        print(
            "Error: flags are no longer supported by schemaversion.py; use `release` instead.",
            file=sys.stderr,
        )
        sys.exit(2)
    print(InputLayout(constants.PROJECT_ROOT).version().current().number())


if __name__ == "__main__":
    main()
