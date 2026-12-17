#!/usr/bin/env python3
"""Local Flask development server for a built Schema.org site."""

from __future__ import annotations

import argparse
from collections.abc import Sequence
import logging
import mimetypes
from pathlib import Path

from flask import Flask, Response, abort, after_this_request, send_from_directory

from schemaorg import constants
from schemaorg.layout import (
    Domain,
    InputLayout,
    LATEST_RELEASE,
    OutputLayout,
    Releases,
)
from schemaorg.tasks.render_term_pages import term_output_path

for _mime, _ext in (
    ("application/rdf+xml", ".owl"),
    ("text/turtle", ".shacl"),
    ("application/json+shexschema", ".shexj"),
    ("text/html", ".rdfa"),
):
    mimetypes.add_type(_mime, _ext)

log: logging.Logger = logging.getLogger(__name__)

app: Flask = Flask(
    __name__,
    static_folder=str(constants.PROJECT_ROOT / "software/site"),
    static_url_path="",
)


def _site_layout() -> OutputLayout:
    assert app.static_folder is not None
    return OutputLayout(Path(app.static_folder), create=False)


def _send_static(rel_path: Path | str) -> Response:
    log.info("Serving file: %s", rel_path)
    return app.send_static_file(str(rel_path))


def _send_site_file(path: Path) -> Response:
    return _send_static(path.relative_to(_site_layout().output_dir))


@app.route("/")
def serve_home() -> Response:
    @after_this_request
    def add_headers(response: Response) -> Response:
        response.headers["Access-Control-Allow-Credentials"] = "true"
        response.headers["Access-Control-Allow-Headers"] = "Accept"
        response.headers["Access-Control-Allow-Origin"] = "*"
        response.headers["Access-Control-Allow-Methods"] = "GET"
        response.headers["Access-Control-Expose-Headers"] = "Link"
        response.headers["link"] = (
            f"</{Domain.DOCS}/jsonldcontext.jsonld>; "
            'rel="alternate"; type="application/ld+json"'
        )
        return response

    return _send_site_file(_site_layout().file(Domain.DOCS, "home.html"))


@app.route("/favicon.ico")
def serve_favicon() -> Response:
    return _send_site_file(_site_layout().file(Domain.DOCS, "favicon.ico"))


@app.route("/robots.txt")
def serve_robots() -> Response:
    filename = (
        "robots.txt"
        if app.config.get("PRODUCTION", False)
        else "robots-blockall.txt"
    )
    return _send_site_file(_site_layout().file(Domain.DOCS, filename))


@app.route(f"/{Domain.DOCS}/devnote.css")
def serve_devnote() -> Response:
    filename = (
        "devnotehide.css"
        if app.config.get("PRODUCTION", False)
        else "devnoteshow.css"
    )
    return _send_site_file(_site_layout().file(Domain.DOCS, filename))


@app.route("/sitemap.xml")
@app.route(f"/{Domain.DOCS}/sitemap.xml")
def serve_sitemap() -> Response:
    filename = (
        "sitemap.xml"
        if app.config.get("PRODUCTION", False)
        else "sitemap.xml_no_serve"
    )
    return _send_site_file(_site_layout().file(Domain.DOCS, filename))


@app.route("/<path>")
def serve_terms(path: str) -> Response:
    stem = path.removesuffix(".html")
    try:
        return _send_site_file(term_output_path(_site_layout(), stem))
    except ValueError:
        return _send_static(path)


@app.route("/version/<ver>")
@app.route("/version/<ver>/")
@app.route("/version/<ver>/<path:path>")
def serve_downloads(ver: str, path: str = "") -> Response:
    releases = Releases(InputLayout(constants.PROJECT_ROOT))
    try:
        resolved = releases.resolve(ver)
    except ValueError:
        abort(404)
    site = _site_layout()
    overlay_dir = Releases(site, releases.version).dir(resolved)
    release_dir = overlay_dir if overlay_dir.is_dir() else releases.dir(resolved)
    if not path:
        if ver != LATEST_RELEASE and (release_dir / "schema-all.html").is_file():
            log.info("Serving release file: %s", release_dir / "schema-all.html")
            return send_from_directory(release_dir, "schema-all.html")
        return _send_site_file(site.file(Domain.DOCS, "fullrelease.html"))

    log.info("Serving release file: %s", release_dir / path)
    return send_from_directory(release_dir, path)


def configure_app(site_dir: Path, production: bool = False) -> None:
    """Configure static folder and production mode for Flask."""
    app.config["PRODUCTION"] = production
    app.static_folder = str(site_dir.resolve())


def main(argv: Sequence[str] | None = None) -> None:
    logging.basicConfig(level=logging.INFO)
    parser = argparse.ArgumentParser(
        description=f"Local dev server for {constants.SITENAME}."
    )
    parser.add_argument("--host", default="localhost", help="Host (default: %(default)s)")
    parser.add_argument("--port", type=int, default=8080, help="Port (default: %(default)s)")
    parser.add_argument(
        "--dir",
        type=Path,
        default=constants.PROJECT_ROOT / "software/site",
        help="Site directory to serve (default: %(default)s)",
    )
    parser.add_argument(
        "--production",
        action="store_true",
        help="Production settings",
    )
    args_parsed = parser.parse_args(argv)

    configure_app(site_dir=args_parsed.dir, production=args_parsed.production)

    version = InputLayout(constants.PROJECT_ROOT).version()
    log.info(
        "Local dev server for %s (default: 'next', latest release: %s)",
        constants.SITENAME,
        version.current().number(),
    )
    log.info("Serving files from %s", app.static_folder)
    if args_parsed.production:
        log.info("Running with Production settings")
    else:
        log.info("Running with Development settings")

    debug = not args_parsed.production and args_parsed.host in (
        "localhost",
        "127.0.0.1",
        "::1",
    )
    app.run(host=args_parsed.host, port=args_parsed.port, debug=debug)


if __name__ == "__main__":
    main()
