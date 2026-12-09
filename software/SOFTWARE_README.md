
Schema.org Software
===================

This document describes the software that underpins Schema.org. Most collaborators will only need to be able to run it.

Recommendations for the code-base can be found in the [CODE_README](CODE_README.md) file.


* see https://github.com/schemaorg/schemaorg/blob/master/LICENSE for open-source license info (Apache2)

Software
========

The site codebase is a simple Python (3.11 or above) application. It is used to create a static image of the Schema.org website to be served locally for testing, or uploading to Google's GCloud for web access.

This repository only contains the vocabulary definition, and examples files, supporting documentation, and Schema.org specific tests and build scripts.

Working with a local version of Schema.org
==========================================

Note: The associated configuration scripts are designed to run in a Linux or similar environment, including MacOS.

**_Note:_** [Build notes](#build-notes) for example environment(s) are available at the end of this document

To work on the vocabulary and run locally firstly clone the repository on a local system:

    git clone https://github.com/schemaorg/schemaorg.git


**_Note:_** The python application only runs under **_Python 3.11 or above_** which should be preinstalled on the local system.

It is recommended that a Python virtual environment is created to avoid conflicts with other python activities on your system. For further information on how to create virtual environments see: https://docs.python.org/3/library/venv.html

    python3 -m venv .venv
    source .venv/bin/activate

**Installing the software**

The project is described by `software/pyproject.toml`, which declares both the
third-party dependencies and the schema.org packages themselves. Install it in
editable mode so that your local edits take effect immediately:

    pip install -e software

The editable install puts the `software` directory on the Python path, which is
what allows the scripts to import `schemaorg`, `SchemaExamples`
and `util` regardless of where you invoke them from.

To also get the development tooling (`mypy`, `pytest`), install the `dev` extra:

    pip install -e "software[dev]"

All commands and scripts should be run from in the root `schemaorg` directory,
with the virtual environment activated.

**Script aliases**

The install also creates a set of command aliases in the virtual environment,
which can be used instead of the script paths:

| Alias             | Equivalent script                     |
| ----------------- | ------------------------------------- |
| `build_site`      | `./software/scripts/buildsite.py`     |
| `build_schema`    | `./software/scripts/buildfiles.py`    |
| `build_term_list` | `./software/scripts/buildtermlist.py` |
| `reorg`           | `./software/scripts/reorg.py`         |
| `run_tests`       | `./software/scripts/runtests.py`      |
| `dev_server`      | `./software/scripts/devserv.py`       |

Both forms are equivalent; the script paths are used throughout the rest of this
document.

**Module Not Found Errors**
If when running local scripts you receive an error of this form:

    ModuleNotFoundError: No module named 'module_name'

There are three common causes. Either your Python environment is not correctly
set to 3.11 or above, or your virtual environment is not activated, or the
install is stale because dependencies or packages have been added or changed.
To confirm you have the correct modules loaded, run again the command:

    pip install -e software

**Initial Build**
Once a local version of the repository has been cloned, in to an appropriate python environment, initially run the following command:

    ./software/scripts/buildsite.py -a

This will create a local working copy of the schema.org website (targeting `next` by default) in `software/site`. Dependent on the configuration of your system, this will take between 5-20 minutes. Note, this full build is only needed initially or when significant changes have been made; prior to deploying a published production release, run `./software/scripts/buildsite.py -a --version latest`. See below for details on how to build individual files and pages.

**buildfiles.py (`build_schema`)**

The checked-in directory `data/releases/next/` tracks the 9 generated `next` schema files (`schemaorg-all-https.ttl`, `schemaorg-current-https.ttl`, JSON-LD context, OWL, HTTP equivalents, ShEx/SHACL shapes, and examples) corresponding to the current `.ttl` definitions, examples, and exporter code (official numbered releases via `--version X.Y` generate all 35 files across protocols and formats). Whenever you modify schema definitions, examples, or renderers, regenerate `data/releases/next/` before committing:

    ./software/scripts/buildfiles.py

CI verifies that running `buildfiles.py` produces zero diff in `data/releases/next/`.

**buildsite.py (`build_site`)**

The `buildsite.py` script creates and manages a local image of the Schema.org website as static HTML pages and `docs/*` supporting files in `software/site` (defaulting to `--version next`; pass `--version latest` or `--version X.Y` to render against a published release). The contents of `software/site` are **not** committed to the repository. The `site` directory image has two main purposes:
    1) It provides a local work-in-progress representation of the website for local testing and debug (see below) and;
    2) It provides an image of the website that is used for deployment to GCloud (`deploy2gcloud.sh` stages `data/releases/` automatically during upload).

Running Locally
===============

To locally serve as a website, run:

    ./software/scripts/devserv.py

This serves `software/site` on `localhost:8080` and maps `/version/<ver>/...` (including `/version/next/...` and `/version/latest/...`) directly to `data/releases/<ver>/...` without copying release archives into `software/site`. Use options `--host` and `--port` to change the bind address.

Open a browser, on the same system, to `localhost:8080` to see the locally served site.


Testing Locally
===============

Locally one can regenerate `data/releases/next/`, run unit tests, and validate all JSON-LD examples against the generated SHACL shapes:

    ./software/scripts/buildfiles.py
    ./software/scripts/runtests.py
    ./software/scripts/validate_examples_shacl.py

To also auto-build the full HTML site and run both test suites in one pass:

    ./software/scripts/buildsite.py -a -r --shacltests


Deploying to GCloud
===================

Run the command:

    ./software/gcloud/deploy2gcloud.sh

This will deploy the local version of the site to an appengine instance.  You will need to supply a valid appengine project name and a version ID (This does not need to be the same as the Schema Version).  Accept the default `other.yaml` yaml file name.

Note: There are specific deployment scripts for webschemas.org & schema.org.

For more information about GCloud appengine see: https://cloud.google.com/appengine

Internals
=========

Internally, the app uses a simple RDF-like graph data model, and has a parser for
the Turtle format (`.ttl`) subset that we use to represent schemas.

See also wiki: https://github.com/schemaorg/schemaorg/wiki/Contributing

`versions.json` records published numbered releases (`schemaversion` and `releaseLog`). Ongoing unreleased edits target `data/releases/next/` by default without modifying `versions.json`. When cutting an official numbered release, record it via `./software/scripts/schemaversion.py --add X.Y --date YYYY-MM-DD` and generate `data/releases/X.Y/` via `./software/scripts/buildfiles.py --version X.Y`.

If the published version has changed and you want `software/site` rendered against that published release:

    ./software/scripts/buildsite.py -a --version latest

Vocabulary Definition and Examples Files
========================================

Definitions of the vocabulary terms are held in `.ttl` files stored either in the `./data` or `./data/ext/*` directories.  The vocabulary produced is the result of combining the contents of all `.ttl` files found in those directories into a single RDF graph. See [CONTRIBUTING.md](CONTRIBUTING.md) (and [how we work](https://schema.org/docs/howwework.html#whenpending)) for where to put new or modified term definitions.

Files containing the examples used on the term pages are held in files of the pattern `*examples.txt` stored either in the `./data` or `./data/ext/*` directories. Every example must start its `TYPES:` line with a globally unique authored `#<id>` token (such as `#eg-NNNN` zero-padded to 4 digits or `#eg-<issue>`); IDs are validated for uniqueness on load, determine lexical ordering per term page, and serve as persistent `#eg-...` anchor deep-links. See `software/SchemaExamples/README.md` for format details.

Building Individual Files Documents and Term Pages
==================================================

During development, it is possible to select individual term pages, dynamic docs pages, static docs pages, or output files (vocabulary definition RDF files, sitemap, jsonldcontext, etc.) for rebuilding in the local `site` directory.
For details see the output of the command `./software/scripts/buildsite.py -h`.  Examples include:

* `./software/scripts/buildsite.py -t Book sameAs`  Would rebuild the *Book* and *sameAs* term pages.
* `./software/scripts/buildsite.py -t All`  Would rebuild all term pages.
* `./software/scripts/buildsite.py -f All` Would rebuild all `docs/*` supporting files (`docs/schemaorg.owl`, `docs/jsonldcontext.jsonld`, `docs/sitemap.xml`, `docs/tree.jsonld`, `docs/jsoncounts.json`).
* `./software/scripts/buildfiles.py` Rebuilds the 9 `next` schema release files in `data/releases/next/` (use `--version X.Y` for all 35 numbered release files).
* `./software/scripts/buildsite.py -s` Would copy any static docs pages, css files etc. into the `site`.
* `./software/scripts/buildsite.py -d PendingHome` Would rebuild the home page for the pending section (`docs/pending.home.html`).
* `./software/scripts/buildsite.py -d All` Would rebuild all dynamically created docs files.

Changes to created pages are immediately reflected in the output of the local `./software/scripts/devserv.py` server, without the need for a restart. You may need to do a full refresh of a page to see changes, because of browser caching.

Whenever any changes or additions are made to `.ttl` files, examples files, documents, or other files in `docs/`, reflect them into `software/site` using `buildsite.py`. Because site builds read vocabulary terms from `data/releases/<version>/schemaorg-all-https.ttl` (default `next`), regenerate `data/releases/next/` first after editing `.ttl` files:

    ./software/scripts/buildfiles.py
    ./software/scripts/buildsite.py -t <Term>

For example-only or wording changes once `data/releases/next/` is up to date, rebuilding just the affected term pages with `./software/scripts/buildsite.py -t <Term>` is sufficient to preview them via `./software/scripts/devserv.py`.

_Note:_ **Remember** to run `./software/scripts/buildsite.py -a --version latest` prior to a production deployment or release (or `./software/scripts/buildsite.py -a` for a `next` preview deployment) so `software/site` reflects all current changes.

Releasing New Production Releases of the Site
=============================================

Once a new candidate release of the site is established and checked/merged into the `main` github branch, there are some steps that need to be taken to prepare that release for deployment, initially to the https://staging.schema.org preview site, then to the http://schema.org site.  These steps are detailed in the [RELEASING.md](RELEASING.md) file.

# Build Notes

## Build Notes for Ubuntu/Debian - using Google/Amazon Cloud-based Virtual Machines
Notes for building the schemaorg development environment on Ubuntu / Debian based systems, with specific focus on utilising cloud-based virtual machines provided by the Google Cloud Platform and Amazon Web Services. The Common Steps below may also be of assistance to those wishing to build the environment on other locally hosted systems.

**Google Compute Engine VM Specific Steps**

From Google Cloud Platform Console - https://console.cloud.google.com/
 * Create a project
 * In Compute Engine section - create a VM instance - https://console.cloud.google.com/compute/instances
   * Select a Debian GNU/Linux Boot disk
 * Create and associate a port 8080 ingress firewall rule associated with VM instance
   * Hint: Duplicate the settings for the 'default-allow-http' rule except for the port number setting
 * Connect to running instance using SSH
    * or 3rd party ssh client using private key file provided by Google

**Amazon AWS EC2 Specific Steps**

From Amazon AWS Management Console - https://console.aws.amazon.com
  * Select EC2 Service
  * Select Launch Instance
  * Choose an Ubuntu Machine Image, configure details and launch
  * In security details for the running instance - Security Group:
    * Add inbound rule for port: 8080 source: 0.0.0.0/0
  * Connect to running instance using EC2 Instance Connect
    * or 3rd party ssh client using private key file provided by AWS

**Common Ubuntu/Debian Steps**

Command line commands:
 * `sudo apt-get update && sudo apt-get upgrade`
 * `sudo apt-get install git python3-pip python3-venv`
 * `git clone https://github.com/schemaorg/schemaorg.git`
 * `cd schemaorg`
 * `python3 -m venv .venv && source .venv/bin/activate`
 * `pip install -e software`
 * `./software/scripts/buildsite.py -a`

 To serve local version of Schema.org site for web access:
 * `./software/scripts/devserv.py --port 8080 --host 0.0.0.0`

Site should be accessible via:

  http://{`public ip of Google/AWS instance`}:8080/

**SHACL Tests**

You can use the `--shacltests` flag to the `buildsite.py` script to run the Python SHACL tests against the examples.


**To enable deployment to a gcloud appengine instance**

This allows wider sharing of a development version of the site replicating the way a production release is deployed to the preview server at https://staging.schema.org and to http://schema.org.
* Create or identify previously created Google Cloud Platform User
  * Download the gcloud SDK - instructions available at: https://cloud.google.com/sdk/docs/install#deb
  * No need for additional components
  * run `gcloud init` command - to identify cloud account and default project (default can be overridden at deployment time)
* `software/gcloud/deploy2gcloud.sh`
