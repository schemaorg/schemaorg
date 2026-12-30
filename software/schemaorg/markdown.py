from __future__ import annotations

from collections.abc import Iterable
import random
import re

import markdown2  # type: ignore[import-untyped]

_WIKILINK_RE: re.Pattern[str] = re.compile(r"\[\[([\w0-9_ -]+)\]\]")
_EMAIL_OBFUSCATION_SEED: int = 42


def render_document(source: str) -> str:
    """Convert Markdown to HTML with deterministic email obfuscation."""
    rng_state = random.getstate()
    try:
        random.seed(_EMAIL_OBFUSCATION_SEED)
        return str(markdown2.markdown(source))
    finally:
        random.setstate(rng_state)


class MarkdownTool:
    def parse(self, source: str, wpre: str = "/") -> str:
        source = source.strip()
        if not source:
            return ""

        source = source.replace("\\n", "\n")
        ret: str = render_document(source)

        if len(ret) > 7 and ret.startswith("<p>") and ret.endswith("</p>\n"):
            ret = ret.removeprefix("<p>").removesuffix("</p>\n")

        ret = ret.replace("<p>", "").replace("</p>", "<br/><br/>")
        ret = ret.removesuffix("<br/><br/>")

        return self.parseWiklinks(ret, wpre=wpre)

    def parseLines(
        self, lines: Iterable[str], wpre: str = "/"
    ) -> str:
        return self.parse("\n".join(lines), wpre=wpre)

    def parseWiklinks(self, source: str, wpre: str = "/") -> str:
        return _WIKILINK_RE.sub(
            lambda m: f'<a class="localLink" href="{wpre}{m.group(1)}">{m.group(1)}</a>',
            source,
        )


Markdown: MarkdownTool = MarkdownTool()
