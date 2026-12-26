"""Look for the keywords of an offer in the text of the CVs of applications/<id>/.

It reads each PDF as text, as an ATS does, for the original CV (cv.pdf) and for the one revised by
the cv-ats skill (cv_ats.pdf), if it exists. Only literal matches are counted: whether a keyword is
written in another way, or whether the profile supports it, is judged by the skill.

There is no "ATS score": every system works in its own way, so a number would be made up.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from scripts import fit_score
from scripts.lib import io, mdparse

ORIGINAL, REVISED, LETTER = "cv", "cv_ats", "cover_letter"
REPORT = "ats_report.md"
START, END = "<!-- ats:start -->", "<!-- ats:end -->"


class AtsError(Exception):
    """The CV cannot be checked, with a message meant for the user."""


@dataclass
class Version:
    name: str  # of the PDF
    text: str
    pages: int
    found: dict[str, bool] = field(default_factory=dict)  # keyword -> is it there, literally

    @property
    def words(self) -> int:
        return len(self.text.split())


@dataclass
class Result:
    versions: list[Version]
    block: str
    report_filled: bool
    warnings: list[str] = field(default_factory=list)


def _fold(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold()


def contains(text: str, keyword: str) -> bool:
    """Whether the keyword is in the text as a whole word, whatever the case and the line wrapping."""
    text = _fold(re.sub(r"(?<=\w)-\s*\n\s*", "-", text))  # lines only break after a written hyphen
    words = r"\s+".join(re.escape(word) for word in _fold(keyword).split())
    # "C" is not in "C++" nor in "C#", and "Java" is not in "JavaScript".
    return re.search(rf"(?<!\w){words}(?![\w+#])", text) is not None


def _read(directory: Path, stem: str) -> Version:
    """Read a PDF, checking that it holds the text of its .md, complete and in order."""
    import pdfplumber
    from pdfminer.pdfparser import PDFSyntaxError
    from pdfplumber.utils.exceptions import PdfminerException

    source, path = directory / f"{stem}.md", io.pdf_path(directory / f"{stem}.md")
    for file, hint in ((source, "the cv-optimize skill writes it"), (path, "run render-pdf first")):
        if not file.is_file():
            raise AtsError(f"{file.name} does not exist; {hint}")
    try:
        document = mdparse.parse_file(source)
    except mdparse.CvFormatError as exc:
        raise AtsError(f"{source.name} is not valid; run render-pdf to see why") from exc
    try:
        with pdfplumber.open(path) as pdf:
            pages = [page.extract_text() for page in pdf.pages]
    except (PDFSyntaxError, PdfminerException) as exc:
        raise AtsError(f"{path.name} is not a readable PDF; run render-pdf again") from exc

    text = "\n".join(pages)
    expected = "".join(("•" if b.kind == "bullet" else "") + b.text for b in document.blocks)
    if "".join(_fold(text).split()) != "".join(_fold(expected).split()):
        raise AtsError(
            f"the text of {path.name} is not the one of {source.name}, complete and in order; "
            "run render-pdf again"
        )
    return Version(path.name, text, len(pages))


def unsupported(offer: fit_score.Offer) -> dict[str, str]:
    """Words of the offer that only belong to requirements the profile does not meet -> requirement."""
    lacking = [req for req in offer.requirements if req.status in ("missing", "unknown")]
    others = [req for req in offer.requirements if req not in lacking]
    keywords = [text for text, _ in offer.lists["keywords"]]
    found: dict[str, str] = {}
    for req in lacking:
        for word in (req.name, *keywords):
            shared = any(contains(f"{other.name}\n{other.quote}", word) for other in others)
            if contains(f"{req.name}\n{req.quote or ''}", word) and not shared:
                found.setdefault(word, req.name)
    return found


def _letter(directory: Path) -> str:
    """Paragraphs of the letter, or nothing: its subject may name the role, which claims nothing."""
    try:
        document = mdparse.parse_file(directory / f"{LETTER}.md")
    except (FileNotFoundError, mdparse.CvFormatError):
        return ""
    return "\n".join(block.text for block in document.blocks if block.kind == "paragraph")


def _table(rows: list[list[str]]) -> list[str]:
    head, *body = ["| " + " | ".join(row) + " |" for row in rows]
    return [head, "|" + "---|" * len(rows[0]), *body]


def render(versions: list[Version], keywords: list[str]) -> str:
    rows = [["Version", "Pages", "Words", "Keywords found literally"]]
    for v in versions:
        rows.append(
            [v.name, str(v.pages), str(v.words), f"{sum(v.found.values())} of {len(keywords)}"]
        )
    lines = _table(rows)
    if keywords:
        rows = [["Keyword of the offer", *(v.name for v in versions)]]
        for keyword in keywords:
            found = ["yes" if v.found[keyword] else "no" for v in versions]
            rows.append([fit_score.cell(keyword), *found])
        lines += ["", *_table(rows)]
    lines += [
        "",
        "Literal matches only. A keyword that the profile does not support must stay out, so reaching "
        "all of them is not the goal. This is not the score of any ATS.",
    ]
    return "\n".join(lines)


def run(directory: Path, root: Path) -> Result:
    """Check every version of the CV and, if ats_report.md exists, write the result there."""
    checked = fit_score.check(directory, root)
    if checked.errors:
        raise AtsError(f"{fit_score.ASSESSMENT} is not valid; run fit-score to see why")
    keywords = list(dict.fromkeys(text for text, _ in checked.offer.lists["keywords"]))

    versions = [_read(directory, ORIGINAL)]
    if (directory / f"{REVISED}.md").is_file():
        versions.append(_read(directory, REVISED))
    for version in versions:
        version.found = {keyword: contains(version.text, keyword) for keyword in keywords}

    texts = {version.name: version.text for version in versions}
    texts[f"{LETTER}.md"] = _letter(directory)
    warnings = [
        f"{name} says {word!r}, and the profile does not meet {requirement!r}: read that sentence"
        for word, requirement in unsupported(checked.offer).items()
        for name, text in texts.items()
        if contains(text, word)
    ]

    block = render(versions, keywords)
    report = directory / REPORT
    filled = report.is_file()
    if filled:
        fit_score.fill(report, block, START, END)
    return Result(versions, block, filled, warnings)
