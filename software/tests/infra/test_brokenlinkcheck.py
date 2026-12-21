from __future__ import annotations

import contextlib
import io
import unittest
from unittest.mock import patch

import scripts.brokenlinkcheck as brokenlinkcheck


class _FakeResponse:
    def __init__(
        self,
        status_code: int,
        text: str = "",
        *,
        url: str = "",
        content_type: str = "text/html; charset=utf-8",
        forbid_body: bool = False,
    ) -> None:
        self.status_code = status_code
        self._text = text
        self.url = url
        self.headers = {"Content-Type": content_type}
        self._forbid_body = forbid_body
        self.closed = False

    @property
    def text(self) -> str:
        if self._forbid_body:
            raise AssertionError("Non-HTML response body should not be read")
        return self._text

    def close(self) -> None:
        self.closed = True


class _ChainSession:
    """Serves a linear chain of HTML pages ending in a 404."""

    def __init__(self, length: int) -> None:
        self._length = length

    def get(
        self, url: str, timeout: float = 10.0, stream: bool = False
    ) -> _FakeResponse:
        idx = int(url.rsplit("/", 1)[-1])
        if idx >= self._length:
            return _FakeResponse(404, url=url)
        return _FakeResponse(200, f'<a href="/{idx + 1}">next</a>', url=url)


class _RoutingSession:
    def __init__(self, responses: dict[str, _FakeResponse]) -> None:
        self._responses = responses
        self.requested: list[str] = []

    def get(
        self, url: str, timeout: float = 10.0, stream: bool = False
    ) -> _FakeResponse:
        self.requested.append(url)
        return self._responses.get(url, _FakeResponse(404, url=url))


class TestBrokenLinkCheck(unittest.TestCase):
    def test_deep_crawl_does_not_hit_recursion_limit(self) -> None:
        depth = 1200
        result = brokenlinkcheck.find_broken_links(
            domain_to_search="example.org",
            target_url="https://example.org/0",
            session=_ChainSession(depth),  # type: ignore[arg-type]
        )
        self.assertEqual(result.errors, ())
        self.assertEqual(len(result.searched), depth + 1)
        self.assertEqual(len(result.broken), 1)
        self.assertEqual(
            result.broken[0].bad_link, f"https://example.org/{depth}"
        )

    def test_redirects_non_http_schemes_streaming_and_exit_code_256(
        self,
    ) -> None:
        dump_resp = _FakeResponse(
            200,
            url="https://example.org/docs/dump.ttl",
            content_type="text/turtle",
            forbid_body=True,
        )
        session = _RoutingSession({
            "https://example.org/docs": _FakeResponse(
                200,
                '<a href="page.html">page</a>'
                '<a href="dump.ttl">dump</a>'
                '<a href="MAILTO:hi@example.org">mail</a>'
                '<a href="tel:+1234">tel</a>'
                '<a href="javascript:void(0)">js</a>'
                '<a href="data:text/plain,hi">data</a>',
                url="https://example.org/docs/",
            ),
            "https://example.org/docs/page.html": _FakeResponse(
                200, "ok", url="https://example.org/docs/page.html"
            ),
            "https://example.org/docs/dump.ttl": dump_resp,
        })
        result = brokenlinkcheck.find_broken_links(
            domain_to_search="example.org",
            target_url="https://example.org/docs",
            session=session,  # type: ignore[arg-type]
        )
        self.assertEqual(result.broken, ())
        self.assertEqual(result.errors, ())
        self.assertEqual(
            session.requested,
            [
                "https://example.org/docs",
                "https://example.org/docs/page.html",
                "https://example.org/docs/dump.ttl",
            ],
        )
        self.assertTrue(dump_resp.closed)

        many_broken = [
            brokenlinkcheck.BadLink(f"https://example.org/{i}", "", "Broken (404)")
            for i in range(256)
        ]
        with (
            patch.object(
                brokenlinkcheck,
                "find_broken_links",
                return_value=brokenlinkcheck.CrawlResult(
                    tuple(many_broken), (), frozenset()
                ),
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

        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(brokenlinkcheck.main(["ftp://example.org"]), 2)

    def test_cross_host_target_redirect_reports_error(self) -> None:
        resp = _FakeResponse(
            200,
            '<a href="/missing">missing</a>',
            url="https://schema.org/",
            forbid_body=True,
        )
        for targetonly in (False, True):
            with self.subTest(targetonly=targetonly):
                session = _RoutingSession({"https://www.schema.org/": resp})
                result = brokenlinkcheck.find_broken_links(
                    domain_to_search="www.schema.org",
                    target_url="https://www.schema.org/",
                    targetonly=targetonly,
                    session=session,  # type: ignore[arg-type]
                )
                self.assertEqual(result.broken, ())
                self.assertEqual(len(result.errors), 1)
                self.assertEqual(
                    result.errors[0].bad_link, "https://www.schema.org/"
                )
                self.assertIn("https://schema.org/", result.errors[0].error)

    def test_redirect_targets_are_deduplicated_in_both_orders(self) -> None:
        # Redirect first: self-links on the final URL must not trigger a refetch.
        for targetonly in (False, True):
            with self.subTest(order="redirect_first", targetonly=targetonly):
                session = _RoutingSession({
                    "https://example.org/docs": _FakeResponse(
                        200,
                        '<a href="#top">top</a><a href="">self</a>'
                        '<a href="./">dir</a><a href="/docs/">abs</a>',
                        url="https://example.org/docs/",
                    ),
                    "https://example.org/docs/": _FakeResponse(
                        200, "should not fetch", url="https://example.org/docs/"
                    ),
                })
                result = brokenlinkcheck.find_broken_links(
                    domain_to_search="example.org",
                    target_url="https://example.org/docs",
                    targetonly=targetonly,
                    session=session,  # type: ignore[arg-type]
                )
                self.assertEqual((result.broken, result.errors), ((), ()))
                self.assertEqual(session.requested, ["https://example.org/docs"])
                self.assertEqual(result.searched, {"https://example.org/docs"})

        # Canonical URL first: later redirect to it must not read response.text.
        redirect_resp = _FakeResponse(
            200,
            url="https://example.org/docs/",
            forbid_body=True,
        )
        session = _RoutingSession({
            "https://example.org/docs/": _FakeResponse(
                200,
                '<a href="/docs">alias</a>',
                url="https://example.org/docs/",
            ),
            "https://example.org/docs": redirect_resp,
        })
        result = brokenlinkcheck.find_broken_links(
            domain_to_search="example.org",
            target_url="https://example.org/docs/",
            session=session,  # type: ignore[arg-type]
        )
        self.assertEqual((result.broken, result.errors), ((), ()))
        self.assertEqual(
            session.requested,
            ["https://example.org/docs/", "https://example.org/docs"],
        )
        self.assertEqual(
            result.searched,
            {"https://example.org/docs/", "https://example.org/docs"},
        )
        self.assertTrue(redirect_resp.closed)


if __name__ == "__main__":
    unittest.main()
