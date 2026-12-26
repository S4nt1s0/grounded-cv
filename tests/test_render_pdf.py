import functools
import io
from pathlib import Path

import pdfplumber
import pytest

import cv
from scripts import render_pdf
from scripts.lib import mdparse

EXAMPLE = Path(cv.__file__).parent / "examples" / "cv.example.md"
LETTER = (EXAMPLE.parent / "cover_letter.example.md").read_text(encoding="utf-8")
SPANISH = """---
name: Íñigo Muñoz Agüero
headline: Ingeniero de señales
email: inigo@example.com
phone: "+34 600 000 000"
location: A Coruña, España
links:
  - label: Página
    url: LONG_URL
lang: es
region: us
---
## Perfil profesional
¿Diseño ágil? ¡Sí! Ñandúes, pingüinos y flujos eficientes: «calidad» al 100 % por 5 €.

## Experiencia
### Técnico de I+D — Compañía Ficticia, S. A.
<!-- location: Cádiz | start: 2020-02 | end: present -->
- Reduje un **40 %** la latencia <script>alert(1)</script> & {{ 7 }} <img src="file:///etc/passwd">
- Escribí la [guía de instalación](https://docs.example.com/guia?a=1&b=2) del equipo.

## Formación
### Grado en Informática — Universidad Imaginaria
<!-- start: 2015 | end: 2019 -->
""".replace("LONG_URL", "https://inigo.example.com/" + "wraps-to-the-next-line/" * 6)


@functools.cache  # rendering is slow, and the tests only read the result
def render(text):
    document = mdparse.parse(text)
    data, _ = render_pdf.html_to_pdf(render_pdf.build_html(document))
    return document, pdfplumber.open(io.BytesIO(data))


def squash(text):
    return "".join(text.split())  # line wrapping adds whitespace


@pytest.mark.parametrize(
    "source", [EXAMPLE.read_text(encoding="utf-8"), SPANISH, LETTER], ids=["en", "es", "letter"]
)
def test_pdf_text_is_complete_and_in_order(source):
    document, pdf = render(source)
    text = "\n".join(page.extract_text() for page in pdf.pages)
    expected = [("• " if b.kind == "bullet" else "") + b.text for b in document.blocks]
    assert squash(text) == squash("".join(expected))
    # Words stay separated, and each short block has its own line.
    lines = text.split("\n")
    assert all(line in lines for line in expected if len(line) < 80)

    links = [span.url for block in document.blocks for span in block.spans if span.url]
    found = [link["uri"] for page in pdf.pages for link in page.hyperlinks]
    assert list(dict.fromkeys(found)) == links


def test_pdf_layout(capfd):
    _, pdf = render(SPANISH)
    page = pdf.pages[0]
    assert (page.width, page.height) == (612, 792)
    _, pdf = render(EXAMPLE.read_text(encoding="utf-8"))
    assert 1 <= len(pdf.pages) <= 2
    margin = 18 / 25.4 * 72 - 1
    for page in pdf.pages:
        assert (round(page.width), round(page.height)) == (595, 842)
        assert not page.images and not page.find_tables()
        # Nothing in the header, the footer or the side margins.
        assert min(c["top"] for c in page.chars) >= margin
        assert max(c["bottom"] for c in page.chars) <= page.height - margin
        assert min(c["x0"] for c in page.chars) >= margin
        assert max(c["x1"] for c in page.chars) <= page.width - margin
        # "ABCDEF+" marks an embedded font subset.
        assert all(c["fontname"][6] == "+" for c in page.chars)
    assert pdf.metadata["Title"] == pdf.metadata["Author"] == "Jane Doe"
    assert capfd.readouterr().err == ""  # no WeasyPrint warnings about the stylesheet


def test_letter_fits_in_one_page(capfd):
    _, pdf = render(LETTER)
    assert len(pdf.pages) == 1 and "Hiring Team" in pdf.pages[0].extract_text()
    assert capfd.readouterr().err == ""


def test_content_is_escaped():
    html = render_pdf.build_html(mdparse.parse(SPANISH))
    assert "<script" not in html and "<img" not in html
    assert "&lt;script&gt;" in html and "{{ 7 }}" in html


@pytest.mark.parametrize("url", ["file:///etc/passwd", "https://a.example/x.png", "data:,x"])
@pytest.mark.parametrize("tag", ['<img src="{}">', "<style>@import url({});</style>"])
def test_no_resource_is_loaded(url, tag):
    with pytest.raises(render_pdf.RenderError, match="blocked resource"):
        render_pdf.html_to_pdf(tag.format(url))


# ── Style ────────────────────────────────────────────────────────────────────


STYLES = {
    "small": "font: serif\n  size: 9\n  spacing: compact\n  margins: 10",
    "large": 'size: 12\n  spacing: relaxed\n  header: center\n  accent: "#1F4E8C"',
}


@pytest.mark.parametrize("name", STYLES)
@pytest.mark.parametrize("source", [SPANISH, LETTER], ids=["cv", "letter"])
def test_a_style_changes_the_look_and_not_the_text(source, name):
    plain, before = render(source)
    document, pdf = render(source.replace("lang:", f"style:\n  {STYLES[name]}\nlang:", 1))
    assert document.blocks == plain.blocks
    text, expected = (squash("".join(p.extract_text() for p in x.pages)) for x in (pdf, before))
    assert text == expected
    fonts = {char["fontname"].split("+")[-1] for char in pdf.pages[0].chars}
    assert any("Serif" in font for font in fonts) is (name == "small")
    size, old = (max(c["bottom"] for c in x.pages[0].chars) for x in (pdf, before))
    assert size < old if name == "small" else size > old


def test_without_a_style_nothing_is_added():
    assert render_pdf.style_css({}) == ""


# ── Command line ─────────────────────────────────────────────────────────────


def test_command_writes_next_to_the_source_or_to_out(tmp_path, capsys):
    source = tmp_path / "cv.md"
    source.write_text(SPANISH, encoding="utf-8")
    assert cv.main(["render-pdf", str(source)]) == 0
    assert "(1 page)" in capsys.readouterr().out
    assert cv.main(["render-pdf", str(source), "--out", str(tmp_path / "other.pdf")]) == 0
    assert cv.main(["render-pdf", str(source), "--out", str(tmp_path / "other.pdf")]) == 2
    assert (tmp_path / "cv.pdf").read_bytes().startswith(b"%PDF-")
    assert (tmp_path / "other.pdf").exists()


def test_invalid_cv_reports_lines_and_keeps_the_previous_pdf(tmp_path, capsys):
    source, pdf = tmp_path / "cv.md", tmp_path / "cv.pdf"
    source.write_text(SPANISH.replace("2020-02", "soon"), encoding="utf-8")
    pdf.write_bytes(b"previous")
    assert cv.main(["render-pdf", str(source)]) == 1
    assert f"{source}:18: invalid start date 'soon'" in capsys.readouterr().err
    assert pdf.read_bytes() == b"previous"


def test_command_failures(tmp_path, capsys):
    assert cv.main(["render-pdf", "cv.txt"]) == 2
    assert cv.main(["render-pdf", "cv.md", "--out", "cv.md"]) == 2
    assert cv.main(["render-pdf", str(tmp_path / "none.md")]) == 1
    assert cv.main(["render-pdf", str(EXAMPLE), "--out", str(tmp_path / "no" / "cv.pdf")]) == 1
    assert "No such file or directory" in capsys.readouterr().err


def test_the_pdf_of_an_application_goes_out_of_its_work_folder(tmp_path, monkeypatch):
    work = tmp_path / "applications" / "acme" / "work"
    work.mkdir(parents=True)
    (work / "cv.md").write_text(EXAMPLE.read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.chdir(work)
    assert cv.main(["render-pdf", "cv.md"]) == 0
    assert (work.parent / "cv.pdf").is_file()
    assert not (work / "cv.pdf").exists()
