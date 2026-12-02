from __future__ import annotations

from collections.abc import Iterable
import re

import markdown2  # type: ignore[import-untyped]

_WIKILINK_RE: re.Pattern[str] = re.compile(r"\[\[([\w0-9_ -]+)\]\]")


class MarkdownTool:
    def __init__(self) -> None:
        self._md: markdown2.Markdown = markdown2.Markdown()

    def parse(
        self, source: str, preservePara: bool = False, wpre: str = "/"
    ) -> str:
        source = source.strip()
        if not source:
            return ""

        source = source.replace("\\n", "\n")
        ret: str = str(self._md.convert(source))

        if not preservePara:
            if len(ret) > 7 and ret.startswith("<p>") and ret.endswith("</p>\n"):
                ret = ret.removeprefix("<p>").removesuffix("</p>\n")

            ret = ret.replace("<p>", "").replace("</p>", "<br/><br/>")
            ret = ret.removesuffix("<br/><br/>")

        return self.parseWiklinks(ret, wpre=wpre)

    def parseLines(
        self, lines: Iterable[str], wpre: str = "/"
    ) -> str:
        return self.parse("".join(lines), wpre=wpre)

    def parseWiklinks(self, source: str, wpre: str = "/") -> str:
        return _WIKILINK_RE.sub(
            lambda m: f'<a class="localLink" href="{wpre}{m.group(1)}">{m.group(1)}</a>',
            source,
        )


Markdown: MarkdownTool = MarkdownTool()
