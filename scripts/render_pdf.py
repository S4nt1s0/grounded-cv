"""Render cv.md or cover_letter.md to a single-column PDF with selectable text (WeasyPrint + Jinja2)."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import jinja2
from markupsafe import Markup
from weasyprint import HTML
from weasyprint.urls import FatalURLFetchingError, URLFetcher

from scripts.lib import io, mdparse

TEMPLATES = Path(__file__).resolve().parent.parent / "templates"
PAGE_SIZES = {"eu": "A4", "us": "Letter"}


class RenderError(Exception):
    """An expected failure, with a message meant for the user."""


class _NoResources(URLFetcher):
    """The document is self-contained: loading anything, remote or local, is an error."""

    def fetch(self, url, headers=None):
        raise FatalURLFetchingError(f"blocked resource: {url}")


@dataclass
class RenderResult:
    path: Path
    pages: int


def build_html(document: mdparse.CvDocument) -> str:
    environment = jinja2.Environment(
        loader=jinja2.FileSystemLoader(TEMPLATES),
        autoescape=True,
        undefined=jinja2.StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    css = (TEMPLATES / "cv_ats.css").read_text(encoding="utf-8")
    return environment.get_template("cv_ats.html").render(
        cv=document, page_size=PAGE_SIZES[document.region], css=Markup(css)
    )


def html_to_pdf(html: str) -> tuple[bytes, int]:
    """Returns (PDF, number of pages)."""
    try:
        rendered = HTML(string=html, url_fetcher=_NoResources()).render(pdf_tags=True)
        return rendered.write_pdf(pdf_tags=True), len(rendered.pages)
    except FatalURLFetchingError as exc:  # a BaseException in WeasyPrint
        raise RenderError(str(exc)) from exc


def render_pdf(source: Path, out: Path | None = None) -> RenderResult:
    """Render `source` to `out`, or to its default place (`io.pdf_path`). Nothing is written if it is not valid."""
    out = out or io.pdf_path(source)
    data, pages = html_to_pdf(build_html(mdparse.parse_file(source)))
    io.write_atomic(out, data)
    return RenderResult(out, pages)
