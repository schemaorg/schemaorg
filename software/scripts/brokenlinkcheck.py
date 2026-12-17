#!/usr/bin/env python3
# Based on a CC0 licensed script shared by Gabriel Romualdo <https://xtrp.io/>

# <https://xtrp.io/blog/2019/11/09/a-quick-python-script-to-find-broken-links/>
"""Basic command line tool to find broken links in a website."""

from __future__ import annotations

import argparse
from collections import deque
from collections.abc import Iterator, Sequence
import contextlib
from dataclasses import dataclass
from html.parser import HTMLParser
import sys
from urllib.parse import urldefrag, urljoin, urlparse

import requests

_SKIPPED_EXTENSIONS: tuple[str, ...] = (".png", ".jpg", ".jpeg", ".gif", ".ico")
_HTTP_SCHEMES: frozenset[str] = frozenset({"http", "https"})


class _HrefExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.hrefs: list[str] = []

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        if tag.lower() != "a":
            return
        for name, value in attrs:
            if name.lower() == "href" and value is not None:
                self.hrefs.append(value)
                break


@dataclass(frozen=True)
class BadLink:
    bad_link: str
    source: str
    error: str

    def __str__(self) -> str:
        return f"{self.error}: link {self.bad_link} from {self.source}"


def getLinksFromHTML(html: str) -> Iterator[str]:
    parser = _HrefExtractor()
    parser.feed(html)
    parser.close()
    yield from parser.hrefs


def find_broken_links(
    domain_to_search: str,
    target_url: str,
    parent_url: str = "",
    depth: int = 0,
    targetonly: bool = False,
    timeout: float = 10.0,
    session: requests.Session | None = None,
    searched_links: set[str] | None = None,
) -> tuple[list[BadLink], list[BadLink]]:
    if searched_links is None:
        searched_links = set()

    broken_links: list[BadLink] = []
    error_links: list[BadLink] = []
    seen_finals: set[str] = set()
    pending: deque[tuple[str, str, int]] = deque(
        [(target_url, parent_url, depth)]
    )

    with (
        requests.Session()
        if session is None
        else contextlib.nullcontext(session)
    ) as active_session:
        while pending:
            url, source, cur_depth = pending.popleft()
            url = urldefrag(url.strip()).url
            parsed = urlparse(url)
            if (
                not url
                or url in searched_links
                or url in seen_finals
                or parsed.scheme.lower() not in _HTTP_SCHEMES
                or parsed.path.lower().endswith(_SKIPPED_EXTENSIONS)
            ):
                continue
            searched_links.add(url)
            try:
                response = active_session.get(url, timeout=timeout, stream=True)
                with contextlib.closing(response):
                    if response.status_code >= 400:
                        broken_links.append(
                            BadLink(
                                bad_link=url,
                                source=source,
                                error=f"Broken ({response.status_code})",
                            )
                        )
                    else:
                        final_url = getattr(response, "url", None) or url
                        canon = urldefrag(final_url.strip()).url
                        already_seen = canon in seen_finals or (
                            canon != url and canon in searched_links
                        )
                        seen_finals.add(canon)
                        final_host = urlparse(final_url).netloc
                        if final_host != domain_to_search:
                            if cur_depth == 0 and final_host != parsed.netloc:
                                error_links.append(
                                    BadLink(
                                        bad_link=url,
                                        source=source,
                                        error=f"Redirected to another host ({final_url})",
                                    )
                                )
                        elif (
                            not already_seen
                            and "text/html"
                            in response.headers.get("Content-Type", "").lower()
                            and (not targetonly or cur_depth == 0)
                        ):
                            for link in getLinksFromHTML(response.text):
                                pending.append(
                                    (
                                        urljoin(final_url, link.strip()),
                                        final_url,
                                        cur_depth + 1,
                                    )
                                )
            except requests.RequestException as exc:
                error_links.append(
                    BadLink(bad_link=url, source=source, error=f"Error: {exc}")
                )

    return broken_links, error_links


def run_check(
    target_url: str, targetonly: bool = False, timeout: float = 10.0
) -> int:
    parsed = urlparse(target_url)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        print(
            f"Error: target must be an http(s):// URL, got {target_url!r}",
            file=sys.stderr,
        )
        return 2
    print(f"Looking for broken links in {target_url}")
    searched_links: set[str] = set()
    broken_links, error_links = find_broken_links(
        domain_to_search=parsed.netloc,
        target_url=target_url,
        targetonly=targetonly,
        timeout=timeout,
        searched_links=searched_links,
    )
    print("\n--- DONE! ---\n")
    print("The following links returned errors:")
    for link in error_links:
        print(f"\t{link}")

    print("\nThe following links were broken:")
    for link in broken_links:
        print(f"\t{link}")

    print(
        f"\nLinks Checked: {len(searched_links)}  "
        f"Broken: {len(broken_links)}  Error: {len(error_links)}"
    )
    return 1 if (error_links or broken_links) else 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "-t",
        "--targetonly",
        action="store_true",
        help="Only check links in target URL",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=10.0,
        help="Per-request HTTP timeout in seconds (default: 10)",
    )
    parser.add_argument("target", help="Target URL to check")
    args = parser.parse_args(argv)
    return run_check(
        target_url=args.target,
        targetonly=args.targetonly,
        timeout=args.timeout,
    )


if __name__ == "__main__":
    sys.exit(main())
