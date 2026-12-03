from __future__ import annotations

import unittest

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


if __name__ == "__main__":
    unittest.main()
