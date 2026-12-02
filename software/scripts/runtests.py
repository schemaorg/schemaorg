#!/usr/bin/env python3
"""Deprecated shim forwarding to `build --no-schema --no-site --no-validate`."""

from __future__ import annotations

from collections.abc import Sequence
import sys

from scripts import build


def main(argv: Sequence[str] | None = None) -> None:
    print(
        "Note: software/scripts/runtests.py is deprecated and will be removed.\n"
        "Use `build --no-schema --no-site --no-validate` (or `run_tests`).",
        file=sys.stderr,
    )
    build.main_tests(argv)


if __name__ == "__main__":
    main()
