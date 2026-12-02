from __future__ import annotations

import logging
import sys

import colorama  # type: ignore[import-untyped]


class PrettyLogFormatter(logging.Formatter):
    """Formats log messages with ANSI colors for terminal output."""

    COLORS: dict[str, str] = {
        "WARNING": colorama.Fore.YELLOW,
        "INFO": colorama.Fore.CYAN,
        "DEBUG": colorama.Fore.BLUE,
        "CRITICAL": colorama.Fore.MAGENTA,
        "ERROR": colorama.Fore.RED,
    }

    def __init__(self, use_color: bool = True) -> None:
        super().__init__(fmt="%(levelname)s %(name)s: %(message)s")
        self.use_color: bool = use_color

    @classmethod
    def _computeLevelName(cls, record: logging.LogRecord) -> str:
        msg = record.getMessage().casefold()
        if msg == "done" or msg.startswith("done:"):
            return f"{colorama.Fore.LIGHTGREEN_EX}{record.levelname}{colorama.Fore.RESET}"
        if color := cls.COLORS.get(record.levelname):
            return f"{color}{record.levelname}{colorama.Fore.RESET}"
        return record.levelname

    @classmethod
    def _computeName(cls, record: logging.LogRecord) -> str:
        name = record.name.rsplit(".", 1)[-1]
        return f"{colorama.Style.DIM}{name}{colorama.Style.RESET_ALL}"

    def format(self, record: logging.LogRecord) -> str:
        if not self.use_color:
            return super().format(record)
        orig_levelname = record.levelname
        orig_name = record.name
        try:
            record.levelname = self._computeLevelName(record)
            record.name = self._computeName(record)
            return super().format(record)
        finally:
            record.levelname = orig_levelname
            record.name = orig_name


def MakeRootLogPretty() -> None:
    """Makes the root log pretty if standard output is a terminal."""
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(PrettyLogFormatter(use_color=sys.stdout.isatty()))
    logging.getLogger().handlers = [handler]
