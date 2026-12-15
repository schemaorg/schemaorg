# Schema.org Software

This document explains how to install, build, test, and preview the Schema.org
site locally. Most collaborators only need to run the CLI tools below.

- Coding conventions: [CODE_README.md](CODE_README.md)
- Contributing vocabulary & examples: [CONTRIBUTING.md](CONTRIBUTING.md)
- Cutting and deploying a release: [RELEASING.md](RELEASING.md)
- License: [Apache 2.0](../LICENSE)

## Setup

The toolchain requires **Python 3.11+** in a POSIX environment (Linux, macOS, or
WSL2 on Windows). Run all commands from the repository root (`schemaorg/`) with
a virtual environment active:

```bash
git clone https://github.com/schemaorg/schemaorg.git
cd schemaorg
python3 -m venv .venv
source .venv/bin/activate
pip install -e software
```

To include development linters and type checks (`mypy`, `pytest`):

```bash
pip install -e "software[dev]"
```

If you ever hit `ModuleNotFoundError` after pulling changes, re-run
`pip install -e software` inside the active virtual environment.

## Command Reference

Installing `software` registers console commands in your virtual environment.
Most day-to-day work uses `build`, `dev_server`, and (for maintainers)
`release`. Single-stage aliases invoke `build` with prepopulated flags and
forward any extra options you pass:

| Command             | Equivalent invocation                                    | Purpose                                         |
| ------------------- | -------------------------------------------------------- | ----------------------------------------------- |
| `build`             | `./software/scripts/build.py`                            | Full build: schema, unit tests, SHACL, and site |
| `release`           | `./software/scripts/release.py`                          | Interactive wizard to cut & deploy a release    |
| `dev_server`        | `./software/scripts/devserv.py`                          | Local web server on `http://localhost:8080`     |
| `build_schema`      | `build --no-site --no-tests --no-validate`               | Regenerate `data/releases/<version>/` only      |
| `build_site`        | `build --no-schema --no-tests --no-validate`             | Build static HTML & metadata into site dir only |
| `run_tests`         | `build --no-schema --no-site --no-validate`              | Run unit tests only                             |
| `validate_examples` | `build --no-schema --no-site --no-tests`                 | Validate JSON-LD examples against SHACL only    |
| `reorg`             | `./software/scripts/reorg.py`                            | Lint, merge, or annotate `.ttl` files           |
| `build_term_list`   | `./software/scripts/buildtermlist.py`                    | Export a flat list of vocabulary term IDs       |

Additional standalone scripts under `software/scripts/`:

| Script                                | Purpose                                                                 |
| ------------------------------------- | ----------------------------------------------------------------------- |
| `./software/scripts/compareterms.py`  | Diff vocabulary terms and triples between two releases or sources       |
| `./software/scripts/examples4term.py` | Export a CSV summary of examples linked to one or more terms            |
| `./software/scripts/inputconvert.py`  | Convert RDF vocabulary files across formats (stripping legacy category) |
| `./software/scripts/brokenlinkcheck.py` | Crawl an `http(s)://` URL (e.g. a live site or `dev_server`) to report broken links |

Legacy script paths (`buildfiles.py`, `buildsite.py`, `runtests.py`, `validate_examples_shacl.py`, and `schemaversion.py`) remain temporarily as thin deprecation shims pointing to `build`/`release`.

Run `<command> --help` for full options. Any prepopulated alias flag can be
overridden on the command line (for example, `build_schema --validate`).

## Local Build, Test, and Preview

### Full Build and Checks

To regenerate `data/releases/next/`, run the unit test suite, validate all
JSON-LD examples against SHACL shapes, and render the full static site into
`software/site/`:

```bash
build
```

`software/site/` is **not** committed to git. To preview it locally:

```bash
dev_server
```

Open `http://localhost:8080`. `dev_server` serves `software/site/` and maps
`/version/<ver>/...` (including `/version/next/...` and `/version/latest/...`)
directly to `data/releases/<ver>/...`. Use `--host`, `--port`, `--dir`, or
`--production` to customize the bind address, site directory, or production
handling (`devnote.css` and `sitemap.xml`).

### Iterative Development

After editing `.ttl` definitions, `*examples.txt`, or templates, you can rebuild
only what changed:

```bash
# Regenerate 'next' release artifacts and run unit tests + SHACL checks (recommended for PRs)
build --no-site

# Rebuild only specific term pages without wiping the rest of software/site/
build_site --terms Book sameAs

# Rebuild only specific dynamic docs pages
build_site --pages PendingHome

# Run the test + SHACL validation checks executed in CI
build --no-schema --no-site

# Build into an isolated scratch directory without touching data/releases/
build -o /tmp/sdo-preview
dev_server --dir /tmp/sdo-preview
```

Changes written into `software/site/` appear immediately in `dev_server` without
restarting (do a hard browser refresh if cached).

## Vocabulary, Examples, and Release Snapshots

- **Vocabulary definitions:** Turtle (`.ttl`) files under `data/` and
  `data/ext/*`, merged into a single RDF graph at build time. See
  [CONTRIBUTING.md](CONTRIBUTING.md) (and
  [how we work](https://schema.org/docs/howwework.html#whenpending)) for where
  to put new or modified term definitions.
- **Examples:** `*examples.txt` files under `data/` and `data/ext/*`. Every
  example must declare a globally unique `#<id>` token on its `TYPES:` line —
  see [SchemaExamples/README.md](SchemaExamples/README.md) for ID and format
  rules.
- **Checked-in `next` snapshot:** `data/releases/next/` tracks the 9 generated
  unreleased schema files (`schemaorg-all-https.ttl`,
  `schemaorg-current-https.ttl`, JSON-LD context, OWL, HTTP equivalents,
  ShEx/SHACL shapes, and combined examples). Whenever you edit `.ttl` files,
  examples, or exporters, run `build --no-site` and commit any diff in
  `data/releases/next/` — CI fails if `data/releases/next/` is stale.
- **Published releases:** `versions.json` lists official numbered releases
  (`data/releases/X.Y/`, 35 files each). Pass `--version latest` or
  `--version X.Y` to `build_site` (or `build --no-schema`) to render against a
  published release instead of `next`.

## Releases and Cloud Deployment

For official releases (`staging.schema.org` and `schema.org`) and manual
personal Google Cloud App Engine preview deploys, see
[RELEASING.md](RELEASING.md).

## Cloud VM Quickstart (Ubuntu / Debian)

On a fresh GCE or EC2 Debian/Ubuntu VM with inbound TCP port `8080` open:

```bash
sudo apt-get update && sudo apt-get install -y git python3-pip python3-venv
git clone https://github.com/schemaorg/schemaorg.git
cd schemaorg
python3 -m venv .venv && source .venv/bin/activate
pip install -e software
build
dev_server --host 0.0.0.0 --port 8080
```

The preview site will be available at `http://<vm-public-ip>:8080/`.
