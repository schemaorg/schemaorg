# Releasing Schema.org

This document covers cutting and deploying an official numbered release of Schema.org, as well as standalone Google Cloud App Engine preview deploys. For everyday local builds and CLI aliases, see [SOFTWARE_README.md](SOFTWARE_README.md).

## Prerequisites

- **Governance:** Steering Group sign-off on the release scope, with no open blocking disputes in the Community Group.
- **Clean `main`:** Start from an up-to-date, clean checkout of `main` with dependencies synced via `pip install -e software`.
- **Permissions:** GitHub push/tag access to `schemaorg/schemaorg` and Google Cloud App Engine deployment permissions (`gcloud` CLI on `PATH`).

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

1. **Pre-flight & version selection:** Verifies the working tree is clean (including no leftover untracked directories under `data/releases/`, and that `HEAD` is on `main` under `--release`), calls `gcloud.deploy.preflight` to verify `gcloud` authentication, project access, and App Engine YAML config (offering retry/continue/abort if auth needs refreshing), and runs the `next` unit test suite, SHACL validation, and a temporary-directory site render (reusing checked-in `data/releases/next/`) before asking the first question (skipped under `--dry-run`). It then prompts for a minor (`X.Y+1`) or major (`X+1.0`) bump from the current version in `versions.json`, and checks that neither git tag `vX.Y` nor `data/releases/X.Y/` already exists.
2. **Changelog brief & `docs/releases.html`:** Collects commits and vocabulary diffs since the previous release, lets you copy/print/edit/skip the LLM-ready changelog brief, opens the starter `<tr>` row in `$VISUAL`/`$EDITOR` (or uses it unedited with a warning if neither is set), and displays a release summary before asking to proceed. Nothing in the repo is modified until you confirm.
3. **Release artifacts, checks & site build:** Updates `versions.json`, `software/pyproject.toml`, and `docs/releases.html`, exports all 35 files under `data/releases/X.Y/`, re-runs the unit test suite and SHACL example validation against `X.Y` (suppressing duplicate preflight warnings while surfacing any errors), and builds the static site in `software/site/` targeting `X.Y`. If any check fails, it stops before committing/deploying and prints recovery commands.
4. **Deployment target selection:** Prompts for a single App Engine target for this run (`Prod` is default `[1]` under `--release`; `Staging` is default `[1]` otherwise, or skip GCloud upload).
5. **Git commit & branch push (`--release` only):** Shows the modified files (`versions.json`, `software/pyproject.toml`, `docs/releases.html`, `data/releases/X.Y/`) and asks separately to commit `Release X.Y` locally and push `main` to `origin` (without tagging yet). Declining either stops before deploy and tagging; a failed push keeps the local commit and exits 1.
6. **App Engine deployment:** Delegates to `gcloud.deploy` (`software/gcloud/deploy.py`), staging the rendered App Engine YAML configs and hardlinking `data/releases/` into `software/site/`, checking for live version conflicts, running `gcloud app deploy --no-promote` with the dotted version converted to `-` (e.g. `30-2`), optionally routing the target URL to the new version (no default; enter `y`/`n`), and cleaning up staged files afterward. If an upload fails (for example, expired auth), it offers to retry in place or prints the standalone `gcloud_deploy` command so you can upload without rebuilding.
7. **Post-release tag & GitHub Release (`--release` only):** Only after a migrated production deploy, asks once to create and push annotated tag `vX.Y` to `origin` (triggering `.github/workflows/create-release.yml` to publish the GitHub Release). If production was skipped or not migrated live, tagging is held until traffic is migrated.

## QA and Post-Deploy Notes

- **Two-run staging-then-production flow:** Because each `release` invocation targets a single environment with no mid-run QA pause, first run bare `release` to deploy to **`staging.schema.org`**, inspect `https://staging.schema.org/docs/qa.html` and `https://staging.schema.org/docs/releases.html`, revert the uncommitted staging edits using the printed revert command, and then run `release --release` to commit, push, deploy to `schema.org`, and tag `vX.Y`.
- **Caching delay:** Google Cloud caching can take ~10 minutes after traffic migration before all HTML, CSS, and JavaScript assets serve the new release consistently. Perform a hard reload after waiting before verifying live pages.

## Manual / Personal App Engine Deploys

To deploy an already-built `software/site/` to Google Cloud App Engine outside the `release` wizard (for example, to preview a branch on a personal GCP project or redeploy `staging`/`prod` without bumping the release version), run from the `schemaorg/` repository root:

1. Install the [Google Cloud SDK](https://cloud.google.com/sdk/docs/install) and run `gcloud init`.
2. Build the site (`build` for `next`, or `build_site --version latest` for the latest published release).
3. Run `gcloud_deploy` (also runnable as `python -m gcloud.deploy`):

```bash
# Interactive staging/personal project prompt (safe: prod blocked without --prod)
gcloud_deploy

# Deploy a preview version to a personal project (automatically uses other.yaml)
gcloud_deploy -p my-personal-project -v preview-1 --no-migrate

# Deploy directly to staging.schema.org (uses stagingschemaorg.yaml)
gcloud_deploy -p schemaorg-staging

# Deploy directly to schema.org production (uses schemaorg.yaml)
gcloud_deploy --prod
```

Pass `--no-migrate` to upload with `--no-promote` without migrating live traffic, `-v VERSION` to override the App Engine version ID (defaults to the current version in `versions.json`), or `-y FILE.yaml` to override the App Engine YAML config under `software/gcloud/`.
