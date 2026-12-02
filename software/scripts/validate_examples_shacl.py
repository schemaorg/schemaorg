#!/usr/bin/env python3
"""Deprecated shim forwarding to `build --no-schema --no-site --no-tests`."""

from __future__ import annotations

from collections.abc import Sequence
import sys

from scripts import build


def main(argv: Sequence[str] | None = None) -> None:
    print(
        "Note: software/scripts/validate_examples_shacl.py is deprecated and will be removed.\n"
        "Use `build --no-schema --no-site --no-tests` (or `validate_examples`).",
        file=sys.stderr,
    )
    build.main_validate(argv)


if __name__ == "__main__":
    main()
