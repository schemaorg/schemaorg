#!/usr/bin/env python3
"""Deprecated shim forwarding to `build --no-site --no-tests --no-validate`."""

from __future__ import annotations

from collections.abc import Sequence
import sys

from scripts import build


def main(argv: Sequence[str] | None = None) -> None:
    print(
        "Note: software/scripts/buildfiles.py is deprecated and will be removed.\n"
        "Use `build --no-site --no-tests --no-validate` (or `build_schema`, "
        "or `build --no-site` to also run tests and SHACL validation).",
        file=sys.stderr,
    )
    build.main_schema(argv)


if __name__ == "__main__":
    main()
