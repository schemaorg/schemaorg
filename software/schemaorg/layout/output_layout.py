"""Output layout management for generated schema.org website files."""

from pathlib import Path

from schemaorg.layout.domain import Domain


class OutputLayout:
    """Floating layout resolving output paths for generated schema.org files.

    The layout is version-agnostic: ``Domain.RELEASE`` is the directory
    holding *all* releases. Picking a version inside it is ``Releases``' job.
    """

    def __init__(self, output_dir: Path) -> None:
        self.raw_output_dir: Path = output_dir
        self.output_dir: Path = output_dir.resolve()

    def dir(self, domain: Domain) -> Path:
        """Return directory for the given Domain."""
        if domain == Domain.GCLOUD:
            return self.output_dir / Domain.GCLOUD_SITE.value
        return self.output_dir / domain.value

    def file(self, domain: Domain, filename: str) -> Path:
        """Return file path in Domain."""
        return self.dir(domain) / filename

