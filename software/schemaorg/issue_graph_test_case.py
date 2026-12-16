"""TestCase base class running each check_* method once per TTL issue."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
import re
from typing import Any
import unittest

import rdflib

from schemaorg import constants
from schemaorg.graph_loader import GraphLoader
from schemaorg.layout import BASE_SCHEMA, InputLayout, Issues
from schemaorg.testing import load_base_graph


class IssueGraphTestCase(unittest.TestCase):
    """Base TestCase that runs every check_* method once per TTL issue."""

    _issues: Issues | None = None
    base_graph: rdflib.Graph

    @classmethod
    def setUpClass(cls) -> None:
        cls.base_graph = (
            GraphLoader.load(cls._issues.get_ttl_files([BASE_SCHEMA]))
            if cls._issues is not None
            else load_base_graph()
        )

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        checks = [
            (name, fn)
            for name, fn in cls.__dict__.items()
            if name.startswith("check_") and callable(fn)
        ]
        if not checks:
            return
        issues = (
            cls._issues
            if cls._issues is not None
            else Issues(InputLayout(constants.PROJECT_ROOT))
        )
        ttl_issues: list[tuple[str, tuple[Path, ...]]] = []
        for issue_id in issues.get_issue_numbers():
            if issue_id in (BASE_SCHEMA, "*"):
                raise ValueError(
                    f"Reserved issue selector token used as issue ID: {issue_id!r}"
                )
            files = tuple(issues.get_ttl_files([issue_id]))
            if files:
                ttl_issues.append((issue_id, files))
        for check_name, check_fn in checks:
            suffix = check_name.removeprefix("check_")
            for issue_id, issue_files in ttl_issues:
                safe_id = re.sub(r"[^0-9A-Za-z_]", "_", issue_id)
                test_name = f"test_{suffix}_issue_{safe_id}"
                if test_name in cls.__dict__:
                    raise ValueError(
                        f"Duplicate generated test name {test_name!r} for issue {issue_id!r}"
                    )

                def _make_test(
                    fn: Callable[[Any, str, rdflib.Graph, rdflib.Graph], None],
                    iid: str,
                    files: tuple[Path, ...],
                    name: str,
                ) -> Callable[[Any], None]:
                    def _test(self: IssueGraphTestCase) -> None:
                        fn(self, iid, self.base_graph, GraphLoader.load(files))

                    _test.__name__ = name
                    return _test

                setattr(
                    cls,
                    test_name,
                    _make_test(check_fn, issue_id, issue_files, test_name),
                )
