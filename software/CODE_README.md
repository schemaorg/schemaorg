# Schema.org Code

This document contains recommendations for the code of the schema.org project.

## Python

We recommend following the [Google Python Style Guide](https://google.github.io/styleguide/pyguide.html). We recommend the following:

* Use [PEP-484](https://peps.python.org/pep-0484/) style type annotations and check them with `mypy` (installed via `pip install -e "software[dev]"`):
  `MYPYPATH=software mypy --explicit-package-bases software/schemaorg software/scripts software/SchemaExamples software/gcloud software/util`
* Use context managers for file operations and locking.
* Keep the code as platform agnostic as possible, use the relevant Python functionalities for system, terminal interactions.
* Use the `logging` package for diagnostics in library modules (use Rich `Console` or `print` for interactive CLI output).
* Verify changes with `build --no-site` (unit tests + SHACL validation + fresh `data/releases/next/`).
* When possible, use the default Python packages, be mindful when adding new dependencies.


## Style

### File layout

- Have all imports at the beginning of the file.
- Imports grouped into blocks separated by a newline, and each block has its imports lexicographically sorted.
  The groups are in this order:
    1. standard library imports
    2. third-party dependency imports
    3. imports for packages defined in this schemaorg codebase (resolved via `pip install -e software`, without manual `sys.path` edits)
- general blocks in the file (import block, function, etc.) are separated by 2 empty lines.
