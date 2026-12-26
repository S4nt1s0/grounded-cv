"""Strict parser for cv.md and cover_letter.md. Their format is documented in docs/CV_FORMAT.md.

Turns the file into a flat, ordered list of blocks that already hold their final text, so a
renderer only has to draw them. Nothing is dropped or repaired: whatever the format does not
support is reported with its line number.
"""
from __future__ import annotations

import re
import string
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

import yaml

from scripts.lib import io

DOCUMENTS = ("cv", "letter")
LETTER_KEYS = ("date", "recipient", "subject")  # printed in this order, before the text
LANGS = ("en", "es")
REGIONS = ("eu", "us")
# Optional look of the PDF: a closed list, so that the text always stays readable and in one column.
STYLE_CHOICES = {
    "font": ("sans", "serif"),
    "spacing": ("compact", "normal", "relaxed"),
    "header": ("left", "center"),
}
STYLE_RANGES = {"size": (9, 12, "points"), "margins": (10, 25, "millimeters")}
STYLE_KEYS = (*STYLE_CHOICES, *STYLE_RANGES, "accent")
DASH = " — "

SECTION_TITLES = {
    "summary": {
        "en": ("Summary", "Professional Summary"),
        "es": ("Resumen", "Resumen profesional", "Perfil", "Perfil profesional"),
    },
    "experience": {
        "en": ("Experience", "Work Experience", "Professional Experience"),
        "es": ("Experiencia", "Experiencia profesional", "Experiencia laboral"),
    },
    "education": {
        "en": ("Education",),
        "es": ("Educación", "Formación", "Formación académica"),
    },
    "skills": {
        "en": ("Skills", "Technical Skills"),
        "es": ("Habilidades", "Competencias", "Aptitudes"),
    },
    "projects": {"en": ("Projects",), "es": ("Proyectos",)},
    "certifications": {"en": ("Certifications",), "es": ("Certificaciones",)},
    "languages": {"en": ("Languages",), "es": ("Idiomas",)},
}
REQUIRED_SECTIONS = ("experience", "education")
# Sections made of "###" entries, with the metadata keys each one accepts.
ENTRY_KEYS = {
    "experience": ("location", "start", "end"),
    "education": ("location", "start", "end"),
    "projects": ("url",),
}
PRESENT = {"en": "Present", "es": "Actualidad"}

# Also used by profile.py, so that both files accept the same dates, emails and URLs.
DATE_RE = re.compile(r"([0-9]{4})(?:-(0[1-9]|1[0-2]))?")
EMAIL_RE = re.compile(r"[^\s@<>|]+@[^\s@<>|]+\.[^\s@<>|]+")

_NUMBER_RE = re.compile(r"[0-9]{1,2}(?:\.[0-9])?")
_COLOR_RE = re.compile(r"#[0-9A-Fa-f]{6}")
_HEADING_RE = re.compile(r"(#{1,6})[ \t]+(.+)")
_LINK_TEXT_RE = re.compile(r"\[((?:\\.|[^\[\]\\])*)\]\(", re.DOTALL)
_LINK_URL_RE = re.compile(r"([^\s()]*)\)")
_UNDERSCORE_EMPHASIS_RE = re.compile(r"(?<!\w)(_{1,3})(?=[^\s_]).*?(?<=[^\s_])\1(?!\w)", re.DOTALL)
# Block-level Markdown that the format does not support.
_UNSUPPORTED = (
    (re.compile(r"[*+][ \t]"), "use '-' for bullets (or write '\\' before the character)"),
    (
        re.compile(r"[0-9]{1,9}[.)](?:[ \t]|$)"),
        "numbered lists are not supported; use '-' bullets, or write '\\' before the '.' or ')'",
    ),
    (re.compile(r"\|"), "tables are not supported"),
    (re.compile(r">"), "quotes are not supported; write '\\>' for a literal '>'"),
    (re.compile(r"~~~|```"), "code blocks are not supported"),
    (
        re.compile(r"(?=.*(?:--|==|\*\*\*|___|- -))[-=*_:| \t]+$"),
        "horizontal rules, underlined headings and tables are not supported",
    ),
    (re.compile(r"#{2,}"), "invalid heading: write '## Title' or '### Title'"),
)


@dataclass(frozen=True)
class Span:
    text: str
    bold: bool = False
    url: str | None = None


@dataclass
class Block:
    # name | headline | contact | link | section | entry | meta | paragraph | bullet, and in a
    # letter also date | recipient | subject
    kind: str
    spans: list[Span]

    @property
    def text(self) -> str:
        return "".join(span.text for span in self.spans)


@dataclass
class CvDocument:
    name: str
    lang: str
    region: str
    blocks: list[Block]
    kind: str = "cv"  # one of DOCUMENTS
    style: dict[str, str] = field(default_factory=dict)  # checked values of STYLE_KEYS


@dataclass(frozen=True, order=True)
class Problem:
    line: int
    message: str


class CvFormatError(Exception):
    """The document is not valid. Holds every problem found, in line order."""

    def __init__(self, problems: list[Problem]):
        self.problems = sorted(set(problems))
        super().__init__("; ".join(f"line {p.line}: {p.message}" for p in self.problems))


def parse_file(path: Path) -> CvDocument:
    data = path.read_bytes()
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        line = data.count(b"\n", 0, exc.start) + 1
        raise CvFormatError([Problem(line, "the file is not valid UTF-8 text")]) from exc
    return parse(text)


def parse(text: str) -> CvDocument:
    """Parse the content of a document, or raise CvFormatError listing all the problems."""
    return _Parser(text).run()


# ── Helpers ──────────────────────────────────────────────────────────────────


def hidden_character(text: str) -> str | None:
    for ch in text:
        if ch in "\f\u2028\u2029" or io.clean_text(ch)[1]:
            return f"U+{ord(ch):04X}"
    return None


def url_problem(url: str, schemes: tuple[str, ...]) -> str | None:
    try:
        parts = urlsplit(url)
        valid = parts.scheme in schemes and bool(
            EMAIL_RE.fullmatch(parts.path) if parts.scheme == "mailto" else parts.hostname
        )
    except ValueError:
        valid = False
    if not valid or re.search(r"[\s<>\"\\]", url):
        return f"invalid URL {url!r}: it must be complete and start with {' or '.join(schemes)}"
    return None


def lossy_yaml(text: str) -> Iterator[tuple[int, str]]:
    """Find valid YAML that would make part of a value disappear. Yields (line index, message)."""
    lines = text.split("\n")
    for token in yaml.scan(text, Loader=yaml.SafeLoader):
        if isinstance(token, (yaml.AnchorToken, yaml.AliasToken, yaml.TagToken)):
            yield token.start_mark.line, "values that start with '&', '*' or '!' need quotes"
        end = token.end_mark
        if end.line < len(lines):
            before, after = lines[end.line][: end.column], lines[end.line][end.column :]
            if before.strip() and after.lstrip().startswith("#"):
                yield (
                    end.line,
                    "YAML ignores the text after ' #': quote the value, or move the "
                    "comment to its own line",
                )


def _contrast_with_white(color: str) -> float:
    """Contrast ratio of a #RRGGBB color with the page, as WCAG defines it."""
    channels = [int(color[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 1.05 / (0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2] + 0.05)


@dataclass
class _OpenBlock:
    """A paragraph or bullet that the following lines may continue."""

    block: Block
    line: int
    lines: list[str] = field(default_factory=list)


class _Parser:
    def __init__(self, text: str):
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        # Canonically equivalent; an ATS would not match "n" + combining tilde against "ñ".
        self.lines = unicodedata.normalize("NFC", text).split("\n")
        self.problems: list[Problem] = []
        self.blocks: list[Block] = []
        self.name = self.lang = self.region = ""
        self.kind = "cv"
        self.style: dict[str, str] = {}
        self.omitted: tuple[str, ...] = ()

    def error(self, line: int, message: str) -> None:
        self.problems.append(Problem(line, message))

    def run(self) -> CvDocument:
        for number, line in enumerate(self.lines, 1):
            if code := hidden_character(line):
                self.error(number, f"control or invisible character {code}; remove it")
        if self.problems:  # they would only cause misleading errors further on
            raise CvFormatError(self.problems)

        if self.lines[0].rstrip() != "---":
            raise CvFormatError([Problem(1, "the file must start with a '---' YAML header")])
        end = next((i for i, x in enumerate(self.lines[1:], 1) if x.rstrip() == "---"), None)
        if end is None:
            raise CvFormatError([Problem(1, "the YAML header is not closed with '---'")])
        self._header(self.lines[1:end])
        if self.kind == "letter":
            self._letter(end + 1)
        else:
            self._body(end + 1)
        if self.problems:
            raise CvFormatError(self.problems)
        return CvDocument(self.name, self.lang, self.region, self.blocks, self.kind, self.style)

    # ── YAML header ──────────────────────────────────────────────────────────

    def _header(self, lines: list[str]) -> None:
        text = "\n".join(lines) + "\n"
        try:
            for index, message in lossy_yaml(text):
                self.error(index + 2, message)
            # Nodes keep the text as written: loading the values would turn an unquoted
            # +34600000000 into a number and silently keep the last of two repeated keys.
            root = yaml.compose(text, Loader=yaml.SafeLoader)
        except yaml.YAMLError as exc:
            mark = getattr(exc, "problem_mark", None)
            problem = getattr(exc, "problem", None) or "cannot be read"
            self.error(mark.line + 2 if mark else 1, f"invalid YAML header: {problem}")
            return
        if not isinstance(root, yaml.MappingNode):
            self.error(1, "the YAML header must contain 'key: value' lines")
            return

        fields = self._mapping(
            root,
            required=("name", "email", "lang", "region"),
            optional=("document", "headline", "phone", "location", "links", "style", "omit",
                      *LETTER_KEYS),
        )
        values = {k: self._scalar(k, node) for k, node in fields.items() if k not in ("links", "style")}
        if "style" in fields:
            self._style(fields["style"])
        for key, allowed in (("document", DOCUMENTS), ("lang", LANGS), ("region", REGIONS)):
            if values.get(key) and values[key] not in allowed:
                self.error(self._line(fields[key]), f"'{key}' must be {' or '.join(allowed)}")
                values[key] = None
        email = values.get("email")
        if email and not EMAIL_RE.fullmatch(email):
            self.error(self._line(fields["email"]), f"invalid email {email!r}")

        self.kind = values.get("document") or "cv"
        if self.kind != "letter":
            for key in LETTER_KEYS:
                if key in fields:
                    self.error(self._line(fields[key]), f"'{key}' needs 'document: letter'")
        if values.get("omit"):
            self._omit(values["omit"], self._line(fields["omit"]))

        self.name = values.get("name") or ""
        self.lang = values.get("lang") or ""
        self.region = values.get("region") or ""
        self.blocks.append(Block("name", [Span(self.name)]))
        if values.get("headline"):
            self.blocks.append(Block("headline", [Span(values["headline"])]))
        contact = [Span(email or "", url=f"mailto:{email}")]
        for key in ("phone", "location"):
            if values.get(key):
                contact += [Span(" | "), Span(values[key])]
        self.blocks.append(Block("contact", contact))
        if "links" in fields:
            self._links(fields["links"])
        for key in LETTER_KEYS:
            if values.get(key):
                self.blocks.append(Block(key, [Span(values[key])]))

    @staticmethod
    def _line(node: yaml.Node) -> int:
        return node.start_mark.line + 2  # the header starts on the second line of the file

    def _mapping(
        self, node: yaml.MappingNode, required: tuple[str, ...], optional: tuple[str, ...] = ()
    ) -> dict[str, yaml.Node]:
        fields: dict[str, yaml.Node] = {}
        for key_node, value in node.value:
            key = key_node.value if isinstance(key_node, yaml.ScalarNode) else "?"
            if key not in required + optional:
                self.error(self._line(key_node), f"unknown key '{key}'")
            elif key in fields:
                self.error(self._line(key_node), f"repeated key '{key}'")
            else:
                fields[key] = value
        for key in required:
            if key not in fields:
                self.error(self._line(node), f"missing required key '{key}'")
        return fields

    def _scalar(self, key: str, node: yaml.Node) -> str | None:
        line = self._line(node)
        if not isinstance(node, yaml.ScalarNode):
            self.error(line, f"'{key}' must be a single value")
        elif node.tag == "tag:yaml.org,2002:null" or not node.value.strip():
            self.error(line, f"'{key}' is empty; write a value or remove the key")
        elif node.start_mark.line != node.end_mark.line or "\n" in node.value:
            self.error(line, f"'{key}' must be on one line")
        elif code := hidden_character(node.value):
            self.error(line, f"control or invisible character {code}; remove it")
        else:
            return re.sub(r"[ \t]+", " ", unicodedata.normalize("NFC", node.value)).strip()
        return None

    def _style(self, node: yaml.Node) -> None:
        if not isinstance(node, yaml.MappingNode):
            self.error(self._line(node), "'style' must hold 'key: value' lines")
            return
        for key, child in self._mapping(node, required=(), optional=STYLE_KEYS).items():
            value = self._scalar(key, child)
            if value is None:
                continue
            message = None
            if key in STYLE_CHOICES:
                if value not in STYLE_CHOICES[key]:
                    message = f"'{key}' must be {' or '.join(STYLE_CHOICES[key])}"
            elif key in STYLE_RANGES:
                low, high, unit = STYLE_RANGES[key]
                if not _NUMBER_RE.fullmatch(value) or not low <= float(value) <= high:
                    message = f"'{key}' must be a number from {low} to {high} ({unit})"
            elif not _COLOR_RE.fullmatch(value):
                message = "'accent' must be a color in quotes, e.g. \"#1F4E8C\""
            elif _contrast_with_white(value) < 4.5:
                message = f"'accent' {value} is too light to be read on white; use a darker color"
            if message:
                self.error(self._line(child), message)
            else:
                self.style[key] = value

    def _omit(self, value: str, line: int) -> None:
        """Required sections that the candidate decided to leave out."""
        names = tuple(name.strip() for name in value.split(","))
        if self.kind == "letter":
            self.error(line, "'omit' is only for a CV")
        elif any(name not in REQUIRED_SECTIONS for name in names):
            self.error(line, f"'omit' only accepts {' and '.join(REQUIRED_SECTIONS)}")
        else:
            self.omitted = names

    def _links(self, node: yaml.Node) -> None:
        if not isinstance(node, yaml.SequenceNode) or not node.value:
            self.error(self._line(node), "'links' must be a list; remove the key if there are none")
            return
        for item in node.value:
            if not isinstance(item, yaml.MappingNode):
                self.error(self._line(item), "each link needs a 'label' and a 'url'")
                continue
            fields = self._mapping(item, required=("label", "url"))
            values = {key: self._scalar(key, value) for key, value in fields.items()}
            label, url = values.get("label"), values.get("url")
            if url and (problem := url_problem(url, ("https", "http"))):
                self.error(self._line(fields["url"]), problem)
            elif label and url:
                self.blocks.append(Block("link", [Span(f"{label}: "), Span(url, url=url)]))

    # ── Body of a letter ─────────────────────────────────────────────────────

    def _letter(self, start: int) -> None:
        """Only paragraphs, separated by blank lines."""
        self.open: _OpenBlock | None = None
        self.has_content = False
        for number, raw in enumerate(self.lines[start:], start + 1):
            text = re.sub(r"[ \t]+", " ", raw).strip(" ")
            problem = None
            if _HEADING_RE.fullmatch(text) or text == "-" or text.startswith(("- ", "<!--")):
                problem = "a letter only has paragraphs: no headings, bullets or comments"
            else:
                problem = next((m for pattern, m in _UNSUPPORTED if pattern.match(text)), None)
            if problem:
                self.error(number, problem)
            if problem or not text:
                self._close()
            elif self.open:
                self.open.lines.append(text)
            else:
                self._open("paragraph", number, text)
        self._close()
        if not self.has_content:
            self.error(len(self.lines), "the letter has no text")

    # ── Body of a CV ─────────────────────────────────────────────────────────

    def _body(self, start: int) -> None:
        self.section: str | None = None  # "" while inside a section that is not valid
        self.section_line = 0
        self.has_content = True
        self.in_entry = False
        self.meta_allowed = False
        self.seen: set[str] = set()
        self.open: _OpenBlock | None = None
        for number, line in enumerate(self.lines[start:], start + 1):
            self._body_line(number, line)
        self._close()
        self._check_section_content()
        for key in REQUIRED_SECTIONS:
            if key in self.omitted:
                if key in self.seen:
                    self.error(1, f"'omit' has '{key}', and the section is in the document")
            elif key not in self.seen:
                titles = SECTION_TITLES[key]
                expected = titles.get(self.lang) or titles["en"]
                self.error(len(self.lines), f"missing required section '## {expected[0]}'")

    def _body_line(self, number: int, raw: str) -> None:
        text = re.sub(r"[ \t]+", " ", raw).strip(" ")
        if not text:
            self._close()
            return
        indented = raw[0] in " \t"
        if not indented and (match := _HEADING_RE.fullmatch(text)):
            self._close()
            self._heading(number, len(match[1]), match[2])
            return
        if self.section == "":
            return
        if self.section is None:
            self.error(number, "there is content before the first '## ' section")
            return
        if text.startswith("<!--"):
            self._close()
            self._metadata(number, text)
            return
        if text == "-" or text.startswith("- "):
            if indented:
                self.error(number, "nested or indented bullets are not supported")
                self._close()
            elif not text[1:].strip():
                self.error(number, "empty bullet")
            else:
                self._bullet(number, text[2:])
            return
        for pattern, message in _UNSUPPORTED:
            if pattern.match(text):
                self.error(number, message)
                self._close()
                return
        if self.open:
            self.open.lines.append(text)
        else:
            self._paragraph(number, text)

    def _heading(self, number: int, level: int, title: str) -> None:
        if level == 2:
            self._section(number, title)
        elif level != 3:
            self.error(number, "only '## ' sections and '### ' entries are supported")
        elif self.section is None:
            self.error(number, "there is content before the first '## ' section")
        elif self.section:
            self._entry(number, title)

    def _section(self, number: int, title: str) -> None:
        self._check_section_content()
        self.in_entry = self.meta_allowed = False
        self.section_line = number
        wanted = title.casefold()
        found = None
        for key, titles in SECTION_TITLES.items():
            for lang, names in titles.items():
                if wanted in (name.casefold() for name in names):
                    found = (key, lang)
        if found is None:
            self.section = ""
            names = [n for t in SECTION_TITLES.values() for n in t.get(self.lang, ())]
            hint = f"; use one of: {', '.join(names)}" if names else ""
            self.error(number, f"unknown section '{title}'{hint}")
            return
        self.section, lang = found
        self.has_content = False
        if self.lang and lang != self.lang:
            expected = SECTION_TITLES[self.section][self.lang][0]
            self.error(
                number, f"section '{title}' is not in the CV language; use '## {expected}'"
            )
        if self.section in self.seen:
            self.error(number, f"repeated section '{title}'")
        self.seen.add(self.section)
        self.blocks.append(Block("section", [Span(title)]))

    def _check_section_content(self) -> None:
        if self.section and not self.has_content:
            self.error(self.section_line, "the section is empty; remove it or add its content")

    def _entry(self, number: int, title: str) -> None:
        if self.section not in ENTRY_KEYS:
            self.error(number, "'###' entries are not supported in this section")
            return
        self.has_content = self.in_entry = self.meta_allowed = True
        spans = self._inline(title, number)
        if self.section != "projects":
            sides = "".join(span.text for span in spans).split(DASH)
            if len(sides) != 2 or not all(side.strip() for side in sides):
                left, right = (
                    ("Role", "Company") if self.section == "experience" else ("Degree", "Institution")
                )
                self.error(
                    number, f"expected '### {left}{DASH}{right}', with exactly one '{DASH}'"
                )
        self.blocks.append(Block("entry", spans))

    def _bullet(self, number: int, text: str) -> None:
        if self.section == "summary":
            self.error(number, "the summary must be one paragraph, without bullets")
        elif self.section in ENTRY_KEYS and not self.in_entry:
            self.error(number, "in this section, bullets must follow a '### ' entry")
        self._open("bullet", number, text)

    def _paragraph(self, number: int, text: str) -> None:
        if self.section != "summary":
            self.error(number, "expected a '- ' bullet; paragraphs are only for the summary")
        elif self.has_content:
            self.error(number, "the summary must be one paragraph")
        self._open("paragraph", number, text)

    def _open(self, kind: str, number: int, text: str) -> None:
        self._close()
        self.has_content = True
        self.meta_allowed = False
        block = Block(kind, [])
        self.blocks.append(block)
        self.open = _OpenBlock(block, number, [text])

    def _close(self) -> None:
        if self.open:
            self.open.block.spans = self._inline("\n".join(self.open.lines), self.open.line)
            self.open = None

    # ── Entry metadata ───────────────────────────────────────────────────────

    def _metadata(self, number: int, text: str) -> None:
        content = text[4:-3]
        if len(text) < 7 or not text.endswith("-->") or "-->" in content or "<!--" in content:
            self.error(number, "a comment must be alone on one line: '<!-- key: value -->'")
            return
        if not self.meta_allowed:
            self.error(
                number, "comments are only allowed once per entry, right after its '### ' line"
            )
            return
        self.meta_allowed = False
        allowed = ENTRY_KEYS[self.section]
        values: dict[str, str] = {}
        for part in content.split("|"):
            key, separator, value = (piece.strip() for piece in part.partition(":"))
            if not separator or key not in allowed:
                self.error(
                    number, f"invalid metadata '{part.strip()}'; allowed keys: {', '.join(allowed)}"
                )
            elif key in values:
                self.error(number, f"repeated key '{key}'")
            elif not value:
                self.error(number, f"'{key}' is empty; write a value or remove the key")
            else:
                values[key] = value

        if url := values.get("url"):
            if problem := url_problem(url, ("https", "http")):
                self.error(number, problem)
            self.blocks.append(Block("meta", [Span(url, url=url)]))
            return
        dates = [self._date(number, key, values[key]) for key in ("start", "end") if key in values]
        parts = [" – ".join(dates)] if dates else []
        if "location" in values:
            parts.append(values["location"])
        if parts:
            self.blocks.append(Block("meta", [Span(" | ".join(parts))]))

    def _date(self, number: int, key: str, value: str) -> str:
        if key == "end" and value == "present":
            return PRESENT.get(self.lang, value)
        match = DATE_RE.fullmatch(value)
        if not match:
            extra = ", or 'present'" if key == "end" else ""
            self.error(number, f"invalid {key} date '{value}'; use YYYY-MM or YYYY{extra}")
            return value
        year, month = match.groups()
        return f"{month}/{year}" if month else year

    # ── Inline text ──────────────────────────────────────────────────────────

    def _inline(self, text: str, first_line: int, url: str | None = None) -> list[Span]:
        """Resolve bold, links and escapes. Any other character is literal."""
        spans: list[Span] = []
        buffer: list[str] = []
        bold_from: int | None = None
        i = 0

        def fail(message: str, position: int) -> None:
            self.error(first_line + text.count("\n", 0, position), message)

        def flush() -> None:
            if buffer:
                spans.append(Span("".join(buffer), bold_from is not None, url))
                buffer.clear()

        while i < len(text):
            ch, rest = text[i], text[i : i + 4]
            if ch == "\\" and text[i + 1 : i + 2] and text[i + 1] in string.punctuation:
                buffer.append(text[i + 1])
                i += 2
            elif rest.startswith("**"):
                flush()
                if bold_from is None:
                    if text[i + 2 : i + 3].strip(" \n*") == "":
                        fail("invalid '**': bold is written **text**", i)
                    bold_from = i
                else:
                    if i == bold_from + 2 or text[i - 1] in " \n":
                        fail("invalid '**': bold is written **text**", i)
                    bold_from = None
                i += 2
            elif ch == "*" or (ch == "_" and _UNDERSCORE_EMPHASIS_RE.match(text, i)):
                fail(f"italics are not supported; write '\\{ch}' for a literal '{ch}'", i)
                return spans
            elif ch == "`" or rest.startswith("~~"):
                fail(f"code and strikethrough are not supported; use '\\{ch}' for a literal", i)
                return spans
            elif rest == "<!--":
                fail("comments are not supported inside text", i)
                return spans
            elif ch == "!" and _LINK_TEXT_RE.match(text, i + 1):
                fail("images are not supported", i)
                return spans
            elif ch == "[" and (label := _LINK_TEXT_RE.match(text, i)):
                target = _LINK_URL_RE.match(text, label.end())
                if url or not target or not label[1].strip():
                    fail("invalid link: write [text](https://...), with ( ) as %28 %29", i)
                    return spans
                if problem := url_problem(target[1], ("https", "http", "mailto")):
                    fail(problem, i)
                flush()
                line = first_line + text.count("\n", 0, i)
                for span in self._inline(label[1], line, target[1]):
                    spans.append(Span(span.text, span.bold or bold_from is not None, span.url))
                i = target.end()
            elif rest.startswith("]("):
                fail("invalid link: write [text](https://...), without [ ] inside the text", i)
                return spans
            else:
                buffer.append(" " if ch == "\n" else ch)
                i += 1
        if bold_from is not None:
            fail("'**' is not closed", bold_from)
        flush()
        return spans
