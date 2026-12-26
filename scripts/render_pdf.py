"""Render cv.md or cover_letter.md to a single-column PDF with selectable text (WeasyPrint + Jinja2)."""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import jinja2
from markupsafe import Markup
from weasyprint import HTML
from weasyprint.urls import FatalURLFetchingError, URLFetcher

from scripts.lib import io, mdparse

TEMPLATES = Path(__file__).resolve().parent.parent / "templates"
PAGE_SIZES = {"eu": "A4", "us": "Letter"}
FONTS = {
    "sans": '"Liberation Sans", Arial, Helvetica, sans-serif',
    "serif": '"Liberation Serif", "Times New Roman", Times, serif',
}
# Of cv_ats.css, to scale them: font sizes in points, and vertical space around each element.
BASE_SIZE = 10.5
SIZES = {
    "body": BASE_SIZE, "h1": 20, "h2": 13, "h3": 11, ".headline": 12, ".contact, .link, .meta": 10,
}  # fmt: skip
SPACING = {"compact": (0.65, 1.2), "relaxed": (1.4, 1.5)}  # factor of the space, line height
SPACES = {
    "h2": "margin-top: {12}pt; margin-bottom: {5}pt",
    "h3": "margin-top: {8}pt",
    "ul": "margin-top: {2}pt",
    "li": "margin-bottom: {2}pt",
    ".letter .paragraph": "margin-top: {10}pt",
}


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


def style_css(style: dict[str, str]) -> str:
    """Rules that go after cv_ats.css. The values were checked by mdparse. Empty without a style."""
    rules = []
    if margins := style.get("margins"):
        rules.append(f"@page {{ margin: {margins}mm; }}")
    if font := style.get("font"):
        rules.append(f"body {{ font-family: {FONTS[font]}; }}")
    if size := style.get("size"):
        scale = float(size) / BASE_SIZE
        rules += [f"{name} {{ font-size: {pt * scale:.2f}pt; }}" for name, pt in SIZES.items()]
    if style.get("spacing") in SPACING:
        factor, line_height = SPACING[style["spacing"]]
        rules.append(f"body {{ line-height: {line_height}; }}")
        for name, space in SPACES.items():
            text = re.sub(r"\{(\d+)\}", lambda m: f"{int(m[1]) * factor:.2f}", space)
            rules.append(f"{name} {{ {text}; }}")
    if style.get("header") == "center":
        rules.append(".name, .headline, .contact, .link { text-align: center; }")
    if accent := style.get("accent"):
        rules.append(f"h1, h2 {{ color: {accent}; }} h2 {{ border-color: {accent}; }}")
    return "\n".join(rules)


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
        cv=document, page_size=PAGE_SIZES[document.region], css=Markup(css),
        style=Markup(style_css(document.style)),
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
