"""Schema.org example models, repository index, and text-format parser."""

from schemaorg.examples.schema_example_parser import SchemaExampleParser
from schemaorg.examples.schema_examples import (
    IDPREFIX,
    NO_JSON_REGEXPS,
    Example,
    SchemaExamples,
    ldscript_match,
)

__all__ = [
    "Example",
    "IDPREFIX",
    "NO_JSON_REGEXPS",
    "SchemaExampleParser",
    "SchemaExamples",
    "ldscript_match",
]
