import re

import pytest

from scripts.lib import mdparse

HEADER = """---
name: Íñigo Muñoz
email: inigo@example.com
lang: en
region: eu
---
"""
BODY = """## Experience
### Dev — Acme
<!-- start: 2020-01 -->
- Did things.
## Education
### BSc — Uni
"""


def errors(text):
    with pytest.raises(mdparse.CvFormatError) as info:
        mdparse.parse(text)
    return [(p.line, p.message) for p in info.value.problems]


def blocks(body, header=HEADER):
    return [(b.kind, b.text) for b in mdparse.parse(header + body).blocks]


def bullet(text):
    """Spans of a bullet with the given Markdown."""
    return mdparse.parse(HEADER + BODY + f"## Skills\n- {text}\n").blocks[-1].spans


def test_blocks_keep_the_order_and_the_final_text():
    header = HEADER.replace(
        "lang: en",
        "headline: Dev\nphone: +34600000000\nlocation: León\n"
        "links:\n  - label: Web\n    url: https://a.example/ñ\nlang: es",
    )
    body = """## Educación
### Grado — Universidad Ficticia
<!-- end: 2018 -->
## Perfil
Primera línea
segunda línea.
## Experiencia
### Dev — Ñandú SL
<!-- end: present | location: A Coruña | start: 2021-03 -->

- Uno
  sigue.
- Dos
### Becario — Otra
## Proyectos
### demo
<!-- url: https://a.example/demo -->
"""
    assert blocks(body, header) == [
        ("name", "Íñigo Muñoz"),
        ("headline", "Dev"),
        ("contact", "inigo@example.com | +34600000000 | León"),
        ("link", "Web: https://a.example/ñ"),
        ("section", "Educación"),
        ("entry", "Grado — Universidad Ficticia"),
        ("meta", "2018"),
        ("section", "Perfil"),
        ("paragraph", "Primera línea segunda línea."),
        ("section", "Experiencia"),
        ("entry", "Dev — Ñandú SL"),
        ("meta", "03/2021 – Actualidad | A Coruña"),
        ("bullet", "Uno sigue."),
        ("bullet", "Dos"),
        ("entry", "Becario — Otra"),
        ("section", "Proyectos"),
        ("entry", "demo"),
        ("meta", "https://a.example/demo"),
    ]


def test_inline_format():
    span = mdparse.Span
    assert bullet("a **b** [c **d**](https://x.example)") == [
        span("a "),
        span("b", bold=True),
        span(" "),
        span("c ", url="https://x.example"),
        span("d", bold=True, url="https://x.example"),
    ]
    assert bullet("**[c](mailto:a@b.example)**") == [span("c", True, "mailto:a@b.example")]


@pytest.mark.parametrize(
    "source, text",
    [
        (r"5 \* 3 \_x\_ \[a\](b) \`c\`", "5 * 3 _x_ [a](b) `c`"),
        ("snake_case C# C++ a[0] C:\\Users ~5 <b>x</b> &amp; {{ 7*7 }}".replace("*", r"\*"),
         "snake_case C# C++ a[0] C:\\Users ~5 <b>x</b> &amp; {{ 7*7 }}"),
    ],
)  # fmt: skip
def test_other_characters_are_literal(source, text):
    assert "".join(s.text for s in bullet(source)) == text


def test_equivalent_input_is_accepted():
    text = HEADER + BODY
    expected = mdparse.parse(text)
    assert mdparse.parse(text.replace("\n", "\r\n")) == expected
    assert mdparse.parse(text.replace("ñ", "n\u0303")) == expected


@pytest.mark.parametrize(
    "old, new, line, message",
    [
        ("---\nname", "name", 1, "must start with"),
        ("eu\n---", "eu", 1, "not closed"),
        ("email: inigo@example.com\n", "", 2, "missing required key 'email'"),
        ("inigo@example.com", "inigo", 3, "invalid email"),
        ("lang: en", "lang: fr", 4, "'lang' must be en or es"),
        ("region: eu", "region:", 5, "'region' is empty"),
        ("lang: en", "phone: null\nlang: en", 4, "'phone' is empty"),
        ("lang: en", "age: 3\nlang: en", 4, "unknown key 'age'"),
        ("lang: en", "name: Other\nlang: en", 4, "repeated key 'name'"),
        ("lang: en", "headline: Dev #1\nlang: en", 4, "ignores the text after ' #'"),
        ("lang: en", "headline: &Co Dev\nlang: en", 4, "need quotes"),
        ("lang: en", "headline: a\n  b\nlang: en", 4, "must be on one line"),
        ("lang: en", 'headline: "a\\u200bb"\nlang: en', 4, "U+200B"),
        ("lang: en", "headline: a: b\nlang: en", 4, "invalid YAML header"),
        ("lang: en", "links: x\nlang: en", 4, "must be a list"),
        ("lang: en", "links:\n  - label: x\nlang: en", 5, "missing required key 'url'"),
        ("lang: en", "links:\n  - label: x\n    url: a.example\nlang: en", 6, "invalid URL"),
    ],
)
def test_header_errors(old, new, line, message):
    assert old in HEADER
    found = errors(HEADER.replace(old, new, 1) + BODY)
    assert any(n == line and message in m for n, m in found), found


@pytest.mark.parametrize(
    "old, new, line, message",
    [
        ("## Experience\n", "text\n## Experience\n", 7, "before the first"),
        ("## Experience", "# Experience", 7, "only '## ' sections"),
        ("## Experience", "##Experience", 7, "content before"),
        ("## Experience", "## Hobbies", 7, "unknown section 'Hobbies'"),
        ("## Experience", "## Experiencia", 7, "not in the CV language; use '## Experience'"),
        ("## Education", "## Experience", 11, "repeated section"),
        ("## Education\n### BSc — Uni\n", "", 11, "missing required section '## Education'"),
        ("### BSc — Uni\n", "", 11, "the section is empty"),
        ("Dev — Acme", "Dev - Acme", 8, "exactly one ' — '"),
        ("Dev — Acme", "Dev — A — B", 8, "exactly one ' — '"),
        ("2020-01", "2020-13", 9, "invalid start date '2020-13'"),
        ("2020-01", "Jan 2020", 9, "invalid start date"),
        ("2020-01", "present", 9, "invalid start date"),
        ("start: 2020-01", "salary: 1", 9, "invalid metadata 'salary: 1'"),
        ("start: 2020-01", "start: 2020 | start: 2021", 9, "repeated key"),
        ("start: 2020-01", "location:", 9, "'location' is empty"),
        (" -->", "", 9, "alone on one line"),
        ("- Did things.", "- Did.\n<!-- end: 2021 -->", 11, "only allowed once per entry"),
        ("- Did things.", "Did things.", 10, "expected a '- ' bullet"),
        ("### Dev — Acme\n<!-- start: 2020-01 -->\n", "", 8, "must follow a '### ' entry"),
        ("- Did things.", "- Did.\n  - Nested", 11, "nested"),
        ("- Did things.", "* Did", 10, "use '-'"),
        ("- Did things.", "1. Did", 10, "numbered lists"),
        ("- Did things.", "| a | b |", 10, "tables"),
        ("- Did things.", "- a\n---", 11, "horizontal rules"),
        ("- Did things.", "> a", 10, "quotes"),
        ("- Did things.", "```", 10, "code blocks"),
        ("- Did things.", "-", 10, "empty bullet"),
        ("- Did things.", "- a\n  *b*", 11, "italics"),
        ("- Did things.", "- _b_", 10, "italics"),
        ("- Did things.", "- `b`", 10, "code"),
        ("- Did things.", "- a\n  b **c", 11, "'**' is not closed"),
        ("- Did things.", "- a ****", 10, "invalid '**'"),
        ("- Did things.", "- a <!-- b -->", 10, "comments are not supported inside text"),
        ("- Did things.", "- ![a](file:///etc/passwd)", 10, "images"),
        ("- Did things.", "- [a](file:///etc/passwd)", 10, "invalid URL"),
        ("- Did things.", "- [a](javascript:x)", 10, "invalid URL"),
        ("- Did things.", "- [a](https://x.example/ y)", 10, "invalid link"),
        ("- Did things.", "- [a [b] c](https://x.example)", 10, "invalid link"),
        ("- Did things.", "- a\u200bb", 10, "U+200B"),
        ("- Did things.", "- a\x07b", 10, "U+0007"),
    ],
)
def test_body_errors(old, new, line, message):
    assert old in BODY
    found = errors(HEADER + BODY.replace(old, new, 1))
    assert any(n == line and message in m for n, m in found), found


def test_summary_is_one_paragraph():
    assert errors(HEADER + "## Summary\nOne.\n\nTwo.\n" + BODY) == [
        (10, "the summary must be one paragraph")
    ]


def test_all_errors_are_reported_in_order():
    found = errors(HEADER.replace("eu", "x") + BODY.replace("2020-01", "x").replace("BSc —", ""))
    assert [line for line, _ in found] == [5, 9, 12]


def test_invalid_encoding_reports_the_line(tmp_path):
    path = tmp_path / "cv.md"
    path.write_bytes(HEADER.encode() + "## Educación".encode("latin-1"))
    with pytest.raises(mdparse.CvFormatError, match=re.escape("line 7: the file is not valid")):
        mdparse.parse_file(path)


# ── Cover letter ─────────────────────────────────────────────────────────────

LETTER = HEADER.replace(
    "lang: en",
    "document: letter\nsubject: Backend\nrecipient: Acme\ndate: 1 May 2026\nlang: en",
)


def test_letter_blocks():
    document = mdparse.parse(LETTER + "\nDear team,\n\nI **cut**\ncosts.\n\nJane\n")
    assert document.kind == "letter" and mdparse.parse(HEADER + BODY).kind == "cv"
    assert [(b.kind, b.text) for b in document.blocks[2:]] == [
        ("date", "1 May 2026"), ("recipient", "Acme"), ("subject", "Backend"),
        ("paragraph", "Dear team,"), ("paragraph", "I cut costs."), ("paragraph", "Jane"),
    ]  # fmt: skip


@pytest.mark.parametrize("line", ["## Hi", "- a", "-", "<!-- a -->", "* a", "1. a", "> a", "| a |"])
def test_letters_only_have_paragraphs(line):
    ((number, _),) = errors(LETTER + f"Dear team,\n{line}\nBye\n")
    assert number == LETTER.count("\n") + 2


def test_letter_errors():
    assert "no text" in errors(LETTER + "\n")[0][1]
    assert "'**' is not closed" in errors(LETTER + "a **b\n")[0][1]
    assert "'document' must be" in errors(LETTER.replace(": letter", ": memo") + "Hi\n")[0][1]
    header = HEADER.replace("lang: en", "date: 1 May 2026\nlang: en")
    assert errors(header + BODY) == [(4, "'date' needs 'document: letter'")]


# ── Look of the PDF, and sections left out ───────────────────────────────────


def styled(lines):
    return HEADER.replace("region: eu\n", f"region: eu\n{lines}")


def test_style_is_optional_and_checked():
    assert mdparse.parse(HEADER + BODY).style == {}
    lines = "style:\n  font: serif\n  size: 9.5\n  margins: 14\n  accent: \"#1F4E8C\"\n"
    document = mdparse.parse(styled(lines) + BODY)
    assert document.style == {"font": "serif", "size": "9.5", "margins": "14", "accent": "#1F4E8C"}
    assert document.blocks == mdparse.parse(HEADER + BODY).blocks


@pytest.mark.parametrize(
    "lines, message",
    [
        ("style: big\n", "must hold 'key: value' lines"),
        ("style:\n  columns: 2\n", "unknown key 'columns'"),
        ("style:\n  font: Comic Sans\n", "'font' must be sans or serif"),
        ("style:\n  size: 6\n", "from 9 to 12"),
        ("style:\n  size: 10pt\n", "from 9 to 12"),
        ("style:\n  margins: 3\n", "from 10 to 25"),
        ("style:\n  accent: \"#FFEE88\"\n", "too light"),
        ("style:\n  accent: \"red; } body { display: none\"\n", "must be a color"),
        ("omit: skills\n", "'omit' only accepts"),
        ("omit: education\n", "the section is in the document"),
    ],
)
def test_invalid_style_and_omissions(lines, message):
    assert any(message in m for _, m in errors(styled(lines) + BODY))


def test_a_required_section_is_left_out_only_if_it_is_said():
    body = BODY.split("## Education")[0]
    assert any("missing required section" in m for _, m in errors(HEADER + body))
    assert mdparse.parse(styled("omit: education\n") + body)
