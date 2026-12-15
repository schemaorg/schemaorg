# Releasing Schema.org

This document covers cutting and deploying an official numbered release of
Schema.org. For everyday local builds and CLI aliases, see
[SOFTWARE_README.md](SOFTWARE_README.md).

## Prerequisites

- **Governance:** Steering Group sign-off on the release scope, with no open
  blocking disputes in the Community Group.
- **Clean `main`:** Start from an up-to-date, clean checkout of `main` with
  dependencies synced via `pip install -e software`.
- **Permissions:** GitHub push/tag access to `schemaorg/schemaorg` and Google
  Cloud App Engine deployment permissions (`gcloud` CLI on `PATH`).

## Cutting and Deploying a Release

The `release` command (`./software/scripts/release.py`) orchestrates the entire release lifecycle with explicit confirmation gates before every destructive step. By default it runs in **staging-only mode** (targeting `schemaorg-staging`, editable via `--staging-project` or interactively, with production deploy and git commit/push/tag disabled, leaving uncommitted local edits and a revert hint at exit); pass `--release` to cut an official production release.

```bash
release --dry-run             # Preview staging flow without modifying files, git, or GCloud
release                       # Stage a release candidate (uncommitted local edits; no prod/tag)
release --release --dry-run   # Preview official release plan including git commit/push/tag
release --release             # Cut official release: commit/push, deploy prod, and tag vX.Y
```

Pass `--date YYYY-MM-DD` to override today's release date, `--staging-project PROJECT` to change the default staging GCP project, or `-j N` to cap parallel worker count.

### What `release` Does

1. **Pre-flight & version selection:** Verifies the tracked working tree is clean, prompts for a minor (`X.Y+1`) or major (`X+1.0`) bump from the current version in `versions.json`, and checks that neither git tag `vX.Y` nor `data/releases/X.Y/` already exists.
2. **Changelog brief & `docs/releases.html`:** Collects commits and vocabulary diffs since the previous release, writes an LLM-ready changelog brief to a temporary file (copy/print/edit/skip), opens the starter `<tr>` row in `$VISUAL`/`$EDITOR` (or uses it unedited with a warning if neither is set), and displays a release summary before asking to proceed. Nothing in the repo is modified until you confirm.
3. **Release artifacts, checks & site build:** Updates `versions.json`, `software/pyproject.toml`, and `docs/releases.html`, exports all 35 files under `data/releases/X.Y/`, runs the unit test suite and SHACL example validation against `X.Y`, and builds the static site in `software/site/` targeting `X.Y`. If any check fails, it stops before committing/deploying and prints the `git checkout`/`rm -rf` command to revert the local edits.
4. **Deployment target selection:** Prompts for a single App Engine target for this run (`Prod` is default `[1]` under `--release`; `Staging` is default `[1]` otherwise, or skip GCloud upload).
5. **Git commit & branch push (`--release` only):** Shows the modified files (`versions.json`, `software/pyproject.toml`, `docs/releases.html`, `data/releases/X.Y/`) and asks separately to commit `Release X.Y` locally and push `HEAD` to `origin` (without tagging yet). Declining either stops before deploy and tagging; a failed push keeps the local commit and exits 1.
6. **App Engine deployment:** Stages `data/releases/` automatically and uploads `software/site/` using the dotted version with `-` (e.g. `30-2`) as the App Engine version ID, asking whether to migrate live traffic immediately (no default; enter `y`/`n`).
7. **Post-release tag & GitHub Release (`--release` only):** Only after a migrated production deploy, asks once to create and push annotated tag `vX.Y` to `origin` (triggering `.github/workflows/create-release.yml` to publish the GitHub Release). If production was skipped or not migrated live, tagging is held until traffic is migrated.

## QA and Post-Deploy Notes

- **Two-run staging-then-production flow:** Because each `release` invocation targets a single environment with no mid-run QA pause, first run bare `release` to deploy to **`staging.schema.org`**, inspect `https://staging.schema.org/docs/qa.html` and `https://staging.schema.org/docs/releases.html`, revert the uncommitted staging edits using the printed revert command, and then run `release --release` to commit, push, deploy to `schema.org`, and tag `vX.Y`.
- **Caching delay:** Google Cloud caching can take ~10 minutes after traffic migration before all HTML, CSS, and JavaScript assets serve the new release consistently. Perform a hard reload after waiting before verifying live pages.

## Manual / Personal App Engine Deploys

To deploy a local preview build to a personal Google Cloud App Engine project (outside `staging`/`prod`), run from the `schemaorg/` repository root:

1. Install the [Google Cloud SDK](https://cloud.google.com/sdk/docs/install) and run `gcloud init`.
2. Build the site (`build` for `next`, or `build_site --version latest` for the latest published release).
3. Run `./software/gcloud/deploy2gcloud.sh` (accepting `other.yaml` when prompted).

For manual deploys directly to `staging.schema.org` or `schema.org` outside the `release` wizard, the corresponding wrappers are `./software/gcloud/deploy2staging.schema.org.sh` and `./software/gcloud/deploy2schema.org.sh`. Note that all three scripts shift 100% of live traffic immediately after upload unless `-m` is passed.
