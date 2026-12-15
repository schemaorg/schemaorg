#!/usr/bin/env python3
"""Deprecated shim forwarding to `build --no-schema --no-tests --no-validate`."""

from __future__ import annotations

from collections.abc import Sequence
import sys

from scripts import build


def main(argv: Sequence[str] | None = None) -> None:
    print(
        "Note: software/scripts/buildsite.py is deprecated and will be removed.\n"
        "Use `build --no-schema --no-tests --no-validate` (or `build_site`) "
        "for site-only builds, or `build` for a full schema + tests + SHACL + site build.",
        file=sys.stderr,
    )
    args = list(sys.argv[1:] if argv is None else argv)
    build.main_site(["--no-clean", *args])


if __name__ == "__main__":
    main()
