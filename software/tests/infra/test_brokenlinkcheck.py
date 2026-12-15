from __future__ import annotations

import contextlib
import io
import unittest
from unittest.mock import patch

import scripts.brokenlinkcheck as brokenlinkcheck


class _FakeResponse:
    def __init__(self, status_code: int, text: str = "") -> None:
        self.status_code = status_code
        self.text = text
        self.headers = {"Content-Type": "text/html; charset=utf-8"}


class _ChainSession:
    """Serves a linear chain of HTML pages ending in a 404."""

    def __init__(self, length: int) -> None:
        self._length = length

    def get(self, url: str, timeout: float = 10.0) -> _FakeResponse:
        idx = int(url.rsplit("/", 1)[-1])
        if idx >= self._length:
            return _FakeResponse(404)
        return _FakeResponse(200, f'<a href="/{idx + 1}">next</a>')


class TestBrokenLinkCheck(unittest.TestCase):
    def test_deep_crawl_does_not_hit_recursion_limit(self) -> None:
        depth = 1200
        searched: set[str] = set()
        broken, errors = brokenlinkcheck.find_broken_links(
            domain_to_search="example.org",
            target_url="https://example.org/0",
            session=_ChainSession(depth),  # type: ignore[arg-type]
            searched_links=searched,
        )
        self.assertEqual(errors, [])
        self.assertEqual(len(searched), depth + 1)
        self.assertEqual(len(broken), 1)
        self.assertEqual(broken[0].bad_link, f"https://example.org/{depth}")

    def test_skips_non_http_schemes_and_clamps_exit_code(self) -> None:
        class _MixedSession:
            def __init__(self) -> None:
                self.seen: list[str] = []

            def get(self, url: str, timeout: float = 10.0) -> _FakeResponse:
                self.seen.append(url)
                return _FakeResponse(
                    200,
                    '<a href="tel:+41-22-555-0100">call</a>'
                    '<a href="mailto:a@example.org">mail</a>'
                    '<a href="javascript:void(0)">js</a>'
                    '<a href="data:text/plain,hi">data</a>',
                )

        session = _MixedSession()
        broken, errors = brokenlinkcheck.find_broken_links(
            domain_to_search="example.org",
            target_url="https://example.org/",
            session=session,  # type: ignore[arg-type]
        )
        self.assertEqual((broken, errors), ([], []))
        self.assertEqual(session.seen, ["https://example.org/"])

        many_broken = [
            brokenlinkcheck.BadLink(f"https://example.org/{i}", "", "Broken (404)")
            for i in range(256)
        ]
        with (
            patch.object(
                brokenlinkcheck, "find_broken_links", return_value=(many_broken, [])
            ),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(brokenlinkcheck.run_check("https://example.org/"), 1)

        for bad_target in ("example.org", "software/site", "ftp://example.org"):
            err_buf = io.StringIO()
            with (
                self.subTest(bad_target=bad_target),
                contextlib.redirect_stderr(err_buf),
            ):
                self.assertEqual(brokenlinkcheck.run_check(bad_target), 2)
            self.assertIn("http(s)://", err_buf.getvalue())


if __name__ == "__main__":
    unittest.main()
