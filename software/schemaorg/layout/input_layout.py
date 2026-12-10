"""Input layout management for schema.org sources."""

from collections.abc import Sequence
import os
from pathlib import Path
import sys

from schemaorg import constants
from schemaorg.layout.domain import Domain
from schemaorg.version import Version


class InputLayout:
    """Floating layout resolving paths in the schema.org source tree."""

    def __init__(self, root_dir: Path) -> None:
        self.root_dir: Path = root_dir.resolve()

    def dir(self, domain: Domain) -> Path:
        """Return the directory path corresponding to the given Domain."""
        if domain == Domain.RELEASE:
            return self.root_dir / Domain.DATA.value / domain.value
        return self.root_dir / domain.value

    def file(self, domain: Domain, filename: str) -> Path:
        """Return the path to a specific file within a Domain."""
        return self.dir(domain) / filename

    def version(self) -> Version:
        """Load the Version registry from this layout's versions.json."""
        return Version(self.file(Domain.ROOT, constants.VERSIONS_FILE))

    def files(
        self, domain: Domain, patterns: str | Sequence[str]
    ) -> list[Path]:
        """Return matching files for glob patterns in Domain, sorted per pattern."""
        if isinstance(patterns, str):
            patterns = (patterns,)
        base = self.dir(domain)
        # Sort per pattern to preserve caller pattern order (e.g. core before ext
        # in schemaorg-all-examples.txt); global sort splices subdirs mid-list.
        return [
            f
            for pattern in patterns
            for f in sorted(base.glob(pattern))
            if not f.name.startswith(".")
        ]

    def relative_file(self, path: Path | str) -> Path:
        """Return a path relative to the root directory."""
        target = Path(path)
        try:
            return target.relative_to(self.root_dir)
        except ValueError:
            return target.resolve().relative_to(self.root_dir)

    def _is_complete(self) -> bool:
        """Check that root_dir contains all required data directories and files.

        Raises:
            FileNotFoundError: If any required paths are missing.

        Returns:
            True if all required paths exist.
        """
        required = (Domain.DOCS, Domain.GCLOUD, Domain.DATA, Domain.TEMPLATES)
        missing = [
            self.dir(dom) for dom in required if not self.dir(dom).is_dir()
        ]
        versions_file = self.file(Domain.ROOT, constants.VERSIONS_FILE)
        if not versions_file.is_file():
            missing.append(versions_file)
        if missing:
            raise FileNotFoundError(
                f"Required paths not found: {', '.join(str(d) for d in missing)}"
            )
        return True


def checkDataDirectories() -> bool:
    """Legacy helper checking that PROJECT_ROOT contains required directories."""
    layout = InputLayout(constants.PROJECT_ROOT)
    try:
        return layout._is_complete()
    except FileNotFoundError as e:
        sys.stderr.write(str(e))
        sys.exit(os.EX_CONFIG)
