"""Local document (PDF, DOCX, Markdown or LinkedIn export ZIP) -> raw/doc_<name>_<ext>.md.

LinkedIn is never contacted: the input is the official data export or the profile PDF.
"""
from __future__ import annotations

import csv
import io
import multiprocessing
import re
import unicodedata
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from scripts.lib.io import (
    MD_HINT,
    IngestError,
    RawDocument,
    Section,
    or_missing,
    short_hash,
    slugify,
)

SUPPORTED = {".pdf", ".docx", ".md", ".zip"}
MAX_FILE_BYTES = 25 * 1024 * 1024
MAX_EXPANDED_BYTES = 100 * 1024 * 1024
MAX_ZIP_MEMBERS = 5000
MAX_CSV_BYTES = 5 * 1024 * 1024
MAX_PDF_PAGES = 50
PDF_SECONDS = 60
PDF_MEMORY = 2 * 1024**3
TINY_POINTS = 2  # smaller text cannot be read by a person

# The only files read from a LinkedIn export. Everything else (messages, connections...)
# holds third-party or unrelated data and is never opened.
LINKEDIN_FILES = {
    "profile.csv": "profile",
    "positions.csv": "positions",
    "education.csv": "education",
    "skills.csv": "skills",
    "certifications.csv": "certifications",
    "languages.csv": "languages",
    "projects.csv": "projects",
    "email addresses.csv": "email-addresses",
    "phonenumbers.csv": "phone-numbers",
}

# Words that say nothing about the content of a Markdown file named after them.
_GENERIC_NAMES = {
    "data", "datos", "doc", "document", "documento", "file", "fichero", "archivo", "info",
    "informacion", "misc", "new", "nota", "notas", "note", "notes", "nuevo", "readme", "sin",
    "temp", "test", "text", "texto", "titulo", "tmp", "untitled", "varios",
}  # fmt: skip

# File where the user states what the tool could not read. Its facts are the user's own word,
# so they never get low confidence. The single-d spelling is accepted on purpose.
_ADDITIONAL_INFO_RE = re.compile(r"add?itional[ _-]?info", re.IGNORECASE)

# Matched against lowercase text without accents. It never crosses a line: with \W, which includes
# the line break, a document with thousands of blank lines took minutes.
_CV_HEADING_RE = re.compile(
    r"^[^\w\n]*(?:(?:work |professional )?experience|education|(?:technical )?skills|languages|"
    r"employment history|experiencia(?: laboral| profesional)?|educacion|"
    r"formacion(?: academica)?|habilidades|competencias|idiomas)[^\w\n]*$",
    re.MULTILINE,
)
_CERTIFICATE_RE = re.compile(
    r"certificate of|certif(?:y|ies) that|certifica(?:mos)? que|certificado de|"
    r"diploma (?:de|in|of)|has successfully completed|ha (?:completado|superado)"
)
_CONTEXT_RE = re.compile(
    r"\b(?:curso (?:de|en|sobre)|formacion (?:de|en)|master (?:en|in|of)|grado en|"
    r"course (?:in|on)|training (?:in|on)|degree in|bachelor|certificad|certificat|"
    r"certified|experience|experiencia|worked (?:as|at)|trabaj(?:e|o) (?:como|en))"
)


def raw_name(path: Path) -> str:
    stem = slugify(path.stem) or f"file-{short_hash(path.stem)}"
    return f"doc_{stem}_{path.suffix.lower().lstrip('.')}.md"


def expand_paths(paths: list[str]) -> tuple[list[Path], list[Path]]:
    """Expand folders (one level). Returns (files to ingest, skipped folder entries).

    Paths named explicitly are always returned, so that a wrong one ends in an error.
    """
    files: list[Path] = []
    skipped: list[Path] = []
    for path in map(Path, paths):
        if not path.is_dir():
            files.append(path)
            continue
        for entry in sorted(path.iterdir()):
            if entry.name.startswith("."):
                continue
            usable = entry.is_file() and not entry.is_symlink()
            supported = entry.suffix.lower() in SUPPORTED
            (files if usable and supported else skipped).append(entry)
    unique = {path.resolve(): path for path in reversed(files)}
    return list(reversed(unique.values())), skipped


# ── Classification ───────────────────────────────────────────────────────────


def _fold(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text.lower())
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def classify(filename: str, text: str) -> tuple[str, str]:
    """Return (doc_type, basis). It never guesses: without a signal the type is unknown."""
    name, body = _fold(filename), _fold(text)
    if "(linkedin)" in body and re.search(r"^page \d+ of \d+$", body, re.MULTILINE):
        return "linkedin", "content"
    if "linkedin" in name:
        return "linkedin", "filename"
    headings = {re.sub(r"\W+", " ", h).strip() for h in _CV_HEADING_RE.findall(body)}
    if len(headings) >= 2 or re.search(r"\bcurriculum vitae\b", body):
        return "cv", "content"
    if _CERTIFICATE_RE.search(body):
        return "certificate", "content"
    if re.search(r"(?<![a-z])(?:cv|resume|curriculum)(?![a-z])", name):
        return "cv", "filename"
    if re.search(r"certif|diploma", name):
        return "certificate", "filename"
    return "unknown", "none"


def _images_warning(count: int) -> str:
    return f"{count} images not processed; if they hold relevant information, {MD_HINT}"


# ── PDF ──────────────────────────────────────────────────────────────────────


def _pdf_date(metadata: dict) -> tuple[str | None, str | None]:
    for key, kind in (("ModDate", "pdf_modified"), ("CreationDate", "pdf_created")):
        match = re.match(r"D:(\d{4})(\d{2})(\d{2})", str(metadata.get(key) or ""))
        if match:
            try:
                return datetime(*map(int, match.groups())).date().isoformat(), kind
            except ValueError:
                continue
    return None, None


def _find_gutter(page) -> float | None:
    """Find a blank vertical band separating a left column, ignoring the page footer."""
    words = [w for w in page.extract_words() if w["bottom"] < page.height * 0.94]
    low, high = page.width * 0.2, page.width * 0.5
    edge = 0.0
    best: tuple[float, float] | None = None
    for word in sorted(words, key=lambda w: w["x0"]):
        gap = word["x0"] - edge
        middle = edge + gap / 2
        if edge and gap >= 8 and low <= middle <= high and (best is None or gap > best[0]):
            best = (gap, middle)
        edge = max(edge, word["x1"])
    if best is None:
        return None
    left = sum(w["x1"] <= best[1] for w in words)
    return best[1] if min(left, len(words) - left) >= 5 else None


def _split_columns(page, x: float) -> str:
    def side(left: bool) -> str:
        return page.filter(
            lambda obj: obj["object_type"] != "char"
            or ((obj["x0"] + obj["x1"]) / 2 < x) == left
        ).extract_text()

    return f"{side(True)}\n\n{side(False)}"


def _is_white(color) -> bool:
    if not isinstance(color, (tuple, list)) or not all(isinstance(c, (int, float)) for c in color):
        return False
    if len(color) == 4:  # CMYK
        return max(color) <= 0.03
    return len(color) in (1, 3) and min(color) >= 0.97


def _count_unseen(page) -> int:
    """Characters that a person would not see: tiny, outside the page, or white on nothing darker."""
    areas = [r for r in page.rects + page.curves if r.get("fill") and not _is_white(r["non_stroking_color"])]
    areas += page.images

    def unseen(char) -> bool:
        x, y = (char["x0"] + char["x1"]) / 2, (char["top"] + char["bottom"]) / 2
        if char["size"] < TINY_POINTS or not (0 <= x <= page.width and 0 <= y <= page.height):
            return True
        return _is_white(char["non_stroking_color"]) and not any(
            a["x0"] <= x <= a["x1"] and a["top"] <= y <= a["bottom"] for a in areas
        )

    return sum(unseen(char) for char in page.chars if char["text"].strip())


def _is_password_error(exc: BaseException | None) -> bool:
    from pdfminer.pdfdocument import PDFPasswordIncorrect

    while exc is not None:
        if isinstance(exc, PDFPasswordIncorrect) or any(
            isinstance(arg, PDFPasswordIncorrect) for arg in exc.args
        ):
            return True
        exc = exc.__cause__ or exc.__context__
    return False


def _read_pdf(path: Path) -> RawDocument:
    import pdfplumber

    if b"%PDF-" not in path.read_bytes()[:1024]:
        raise IngestError("the file is not a valid PDF")
    warnings: list[str] = []
    partial = False
    images = 0
    pages: list[tuple[str, str | None]] = []  # (plain text, text split by columns)
    problems: dict[int, str] = {}
    links: dict[str, None] = {}
    try:
        with pdfplumber.open(path) as pdf:
            metadata, total = pdf.metadata, len(pdf.pages)
            for number, page in enumerate(pdf.pages[:MAX_PDF_PAGES], 1):
                try:
                    text = page.extract_text()
                    images += len(page.images)
                    if unseen := _count_unseen(page):
                        warnings.append(
                            f"page {number}: {unseen} characters that a person may not see (white, tiny or "
                            "outside the page) are in the text; compare it with the document"
                        )
                    gutter = _find_gutter(page)
                    pages.append((text, _split_columns(page, gutter) if gutter else None))
                    if not text.strip() and page.images:
                        problems[number] = "[unreadable: no extractable text, probably scanned]"
                    links.update({str(h["uri"]): None for h in page.hyperlinks if h.get("uri")})
                except Exception as exc:  # damaged pages fail in many different ways
                    pages.append(("", None))
                    problems[number] = f"[unreadable: {type(exc).__name__}]"
                page.close()
    except Exception as exc:  # pdfminer raises unrelated types for corrupt files
        if _is_password_error(exc):
            raise IngestError("the PDF is password-protected; save an unprotected copy") from None
        raise IngestError(f"the PDF cannot be read ({type(exc).__name__})") from None
    if not any(text.strip() for text, _ in pages):
        raise IngestError("the PDF has no extractable text, probably scanned images")

    plain = "\n".join(text for text, _ in pages)
    doc_type, basis = classify(path.name, plain)
    sections = []
    for number, (text, split) in enumerate(pages, 1):
        if number in problems:
            partial = True
            text = problems[number]
            warnings.append(f"page {number}: {text.strip('[]')}; {MD_HINT}")
        elif not text.strip():
            text = "[no text on this page]"
        elif split and doc_type == "linkedin":
            text = split
            warnings.append(f"page {number}: two columns detected and separated; review the order")
        elif split:
            warnings.append(f"page {number}: possible two-column layout; lines may be interleaved")
        elif doc_type == "linkedin" and number == 1:
            warnings.append("page 1: LinkedIn columns not detected; lines may be interleaved")
        if "(cid:" in text:
            partial = True
            warnings.append(f"page {number}: some characters could not be decoded")
        sections.append(Section(f"page-{number}", f"Page {number}", text))
    if images:
        warnings.append(_images_warning(images))
    if total > MAX_PDF_PAGES:
        partial = True
        warnings.append(f"only the first {MAX_PDF_PAGES} of {total} pages were read")
        sections.append(
            Section("truncated", "Omitted pages", f"[truncated: {MAX_PDF_PAGES} of {total} pages]")
        )
    if doc_type == "linkedin":
        warnings.append("the LinkedIn data export (ZIP) is more reliable than the profile PDF")
    if links:
        sections.append(Section("links", "Embedded links", "\n".join(f"- {u}" for u in links)))
    date, kind = _pdf_date(metadata or {})
    return RawDocument(
        name="",
        source_type="doc",
        origin="",
        sections=sections,
        doc_type=doc_type,
        doc_type_basis=basis,
        source_date=date,
        source_date_kind=kind,
        partial=partial,
        warnings=warnings,
    )


def _pdf_worker(path: Path, connection) -> None:
    try:
        import resource

        resource.setrlimit(resource.RLIMIT_AS, (PDF_MEMORY, PDF_MEMORY))
    except (ImportError, OSError, ValueError):
        pass  # not available in this system: the time limit still applies
    try:
        connection.send(_read_pdf(path))
    except IngestError as exc:
        connection.send(str(exc))


def _read_pdf_limited(path: Path) -> RawDocument:
    """Read it in another process: a small PDF can expand to fill the memory, or never end."""
    context = multiprocessing.get_context("fork")
    receiver, sender = context.Pipe(duplex=False)
    worker = context.Process(target=_pdf_worker, args=(path, sender), daemon=True)
    worker.start()
    sender.close()
    try:
        if not receiver.poll(PDF_SECONDS):
            raise IngestError(f"the PDF took longer than {PDF_SECONDS} seconds to read")
        result = receiver.recv()
    except EOFError:
        raise IngestError("the PDF could not be read within the memory limit") from None
    finally:
        worker.kill()
        worker.join()
        receiver.close()
    if isinstance(result, str):
        raise IngestError(result)
    return result


# ── DOCX ─────────────────────────────────────────────────────────────────────

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_FALLBACK = "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback"
# Wrappers python-docx skips: content controls (common in CV templates), tracked insertions.
_WRAPPERS = {_W + t for t in ("sdt", "sdtContent", "ins", "customXml", "smartTag", "moveTo")}
_BREAKS = {_W + "tab": "\t", _W + "br": "\n", _W + "cr": "\n", _W + "noBreakHyphen": "-"}


def _paragraph_text(element) -> str:
    parts = []
    for child in element:
        if child.tag == _W + "t":
            parts.append(child.text or "")
        elif child.tag in _BREAKS:
            parts.append(_BREAKS[child.tag])
        # Text boxes are extracted apart; w:pPr holds tab definitions, not text.
        elif child.tag not in (_W + "txbxContent", _W + "pPr", _FALLBACK):
            parts.append(_paragraph_text(child))
    return "".join(parts)


def _unwrap(element, tag: str):
    for child in element:
        if child.tag == _W + tag:
            yield child
        elif child.tag in _WRAPPERS:
            yield from _unwrap(child, tag)


def _block_lines(element):
    for child in element:
        if child.tag == _W + "p":
            yield _paragraph_text(child)
        elif child.tag == _W + "tbl":
            for row in _unwrap(child, "tr"):
                cells = (
                    " / ".join(filter(None, map(str.strip, _block_lines(cell))))
                    for cell in _unwrap(row, "tc")
                )
                yield " | ".join(cells)
        elif child.tag in _WRAPPERS:
            yield from _block_lines(child)


def _text_boxes(element) -> list[str]:
    # Word stores each box twice; the mc:Fallback copy is ignored.
    return [
        "\n".join(_block_lines(box))
        for box in element.iter(_W + "txbxContent")
        if next(box.iterancestors(_FALLBACK), None) is None
    ]


def _read_docx(path: Path) -> RawDocument:
    import docx

    try:
        with zipfile.ZipFile(path) as archive:
            members = archive.infolist()
            if (
                len(members) > MAX_ZIP_MEMBERS
                or sum(m.file_size for m in members) > MAX_EXPANDED_BYTES
            ):
                raise IngestError("the DOCX expands to an unreasonable size; refused")
            has_core = "docProps/core.xml" in archive.namelist()
        document = docx.Document(str(path))
        body = "\n".join(_block_lines(document.element.body))
        boxes = _text_boxes(document.element.body)
        margins: dict[str, list[str]] = {"header": [], "footer": []}
        for section in document.sections:
            for kind, texts in margins.items():
                for variant in ("", "first_page_", "even_page_"):
                    part = getattr(section, f"{variant}{kind}")
                    if part.is_linked_to_previous:
                        continue
                    text = "\n".join(_block_lines(part._element)).strip()
                    if text and text not in texts:
                        texts.append(text)
                    boxes += _text_boxes(part._element)
        links = dict.fromkeys(
            rel.target_ref
            for rel in document.part.rels.values()
            if rel.is_external and rel.reltype.endswith("/hyperlink")
        )
        images = sum(rel.reltype.endswith("/image") for rel in document.part.rels.values())
    except IngestError:
        raise
    except Exception as exc:  # python-docx and lxml raise unrelated types for corrupt files
        raise IngestError(f"the DOCX cannot be read ({type(exc).__name__})") from None

    # python-docx invents a modification date when the file has no core properties.
    modified = None
    if has_core:
        try:
            modified = document.core_properties.modified
        except ValueError:
            pass

    candidates = [
        ("header", "Page header", "\n".join(margins["header"])),
        ("body", "Document body", body),
        ("text-boxes", "Text boxes", "\n\n".join(boxes)),
        ("footer", "Page footer", "\n".join(margins["footer"])),
    ]
    sections = [Section(i, t, text) for i, t, text in candidates if text.strip()]
    if not sections:
        raise IngestError("the DOCX has no extractable text")
    doc_type, basis = classify(path.name, "\n".join(s.text for s in sections))
    if links:
        sections.append(Section("links", "Embedded links", "\n".join(f"- {u}" for u in links)))
    return RawDocument(
        name="",
        source_type="doc",
        origin="",
        sections=sections,
        doc_type=doc_type,
        doc_type_basis=basis,
        source_date=modified.date().isoformat() if modified else None,
        source_date_kind="docx_modified" if modified else None,
        warnings=[_images_warning(images)] if images else [],
    )


# ── Markdown ─────────────────────────────────────────────────────────────────


def _read_md(path: Path) -> RawDocument:
    """Read notes written by the user for what the tool cannot obtain by itself."""
    try:
        text = path.read_bytes().decode("utf-8-sig")
    except UnicodeDecodeError:
        raise IngestError("the file is not UTF-8 text; save it as UTF-8") from None
    if "\0" in text:
        raise IngestError("the file is not a text file")
    if not text.strip():
        raise IngestError("the file is empty")
    doc_type, basis = classify(path.name, text)
    identified = True
    if _ADDITIONAL_INFO_RE.fullmatch(path.stem):
        doc_type, basis = "additional-info", "filename"
    elif doc_type == "unknown":
        words = set(re.findall(r"[a-z]{3,}", _fold(path.stem)))
        identified = bool(words - _GENERIC_NAMES)
        doc_type, basis = "notes", "format"
    modified = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
    return RawDocument(
        name="",
        source_type="doc",
        origin="",
        sections=[Section("content", "Content", text)],
        doc_type=doc_type,
        doc_type_basis=basis,
        source_date=modified.date().isoformat(),
        source_date_kind="file_modified",
        origin_identified=identified,
    )


# ── LinkedIn export ──────────────────────────────────────────────────────────


def _read_csv(data: bytes) -> tuple[list[str], bool]:
    """Render each row as labelled lines. Returns (rows, whether some bytes were invalid)."""
    try:
        text, damaged = data.decode("utf-8-sig"), False
    except UnicodeDecodeError:
        text, damaged = data.decode("utf-8-sig", errors="replace"), True
    rows = []
    for row in csv.DictReader(io.StringIO(text, newline=""), restkey="(extra)", restval=""):
        lines = []
        for key, value in row.items():
            value = ", ".join(value) if isinstance(value, list) else value
            lines.append(f"- {or_missing(key)}: {or_missing(value)}")
        rows.append("\n".join(lines))
    return rows, damaged


def _read_linkedin_zip(path: Path) -> RawDocument:
    warnings: list[str] = []
    sections: list[Section] = []
    partial = False
    found: dict[str, zipfile.ZipInfo] = {}
    try:
        with zipfile.ZipFile(path) as archive:
            members = [m for m in archive.infolist() if not m.is_dir()]
            if len(members) > MAX_ZIP_MEMBERS:
                raise IngestError("the ZIP has too many files; refused")
            for member in members:
                key = LINKEDIN_FILES.get(member.filename.rpartition("/")[2].lower())
                if key and key not in found:
                    found[key] = member
            if not found:
                raise IngestError("the ZIP is not a LinkedIn data export (no known CSV files)")
            for key in LINKEDIN_FILES.values():
                member = found.get(key)
                if member is None:
                    continue
                title = member.filename.rpartition("/")[2]
                try:
                    if member.file_size > MAX_CSV_BYTES:
                        raise ValueError("file too large")
                    rows, damaged = _read_csv(archive.read(member))
                except (
                    ValueError, csv.Error, RuntimeError, NotImplementedError, zipfile.BadZipFile,
                ) as exc:  # fmt: skip
                    partial = True
                    reason = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
                    warnings.append(f"{title}: could not be read ({reason})")
                    sections.append(Section(key, title, f"[unreadable: {reason}]"))
                    continue
                if damaged:
                    partial = True
                    warnings.append(f"{title}: some characters could not be decoded")
                if not rows:
                    sections.append(Section(key, title, ""))
                sections += [
                    Section(f"{key}-{n}", f"{title}, row {n}", row) for n, row in enumerate(rows, 1)
                ]
    except zipfile.BadZipFile:
        raise IngestError("the ZIP is corrupt") from None

    missing = [name for name, key in LINKEDIN_FILES.items() if key not in found]
    if missing:
        warnings.append(f"not present in the export: {', '.join(missing)}")
    omitted = len(members) - len(found)
    if omitted:
        warnings.append(f"{omitted} other files in the export were not opened")
    newest = max(member.date_time for member in found.values())
    has_date = newest[0] > 1980  # 1980 is the ZIP placeholder for "no date"
    return RawDocument(
        name="",
        source_type="doc",
        origin="",
        sections=sections,
        doc_type="linkedin",
        doc_type_basis="structure",
        source_date="{:04d}-{:02d}-{:02d}".format(*newest[:3]) if has_date else None,
        source_date_kind="zip_entry_date" if has_date else None,
        partial=partial,
        warnings=warnings,
    )


def ingest_doc(path: Path, root: Path) -> RawDocument:
    """Extract a document. `root` only shortens the recorded path when it is inside it."""
    if not path.exists():
        raise IngestError("the file does not exist")
    if not path.is_file():
        raise IngestError("not a regular file")
    suffix = path.suffix.lower()
    if suffix not in SUPPORTED:
        raise IngestError(
            f"unsupported format {suffix or '(no extension)'!r}; convert it to PDF, DOCX or Markdown"
        )
    readers = {".pdf": _read_pdf_limited, ".docx": _read_docx, ".md": _read_md, ".zip": _read_linkedin_zip}
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            raise IngestError(f"larger than {MAX_FILE_BYTES // 1024 // 1024} MB")
        doc = readers[suffix](path)
    except OSError as exc:
        raise IngestError(f"cannot read the file: {exc.strerror or type(exc).__name__}") from None

    resolved = path.resolve()
    inside = resolved.is_relative_to(root.resolve())
    doc.name = raw_name(path)
    doc.origin = str(resolved.relative_to(root.resolve()) if inside else resolved)
    if doc.doc_type == "unknown" or not doc.origin_identified:
        text = _fold("\n".join(section.text for section in doc.sections))
        doc.origin_identified = bool(_CONTEXT_RE.search(text))
        if not doc.origin_identified:
            doc.warnings.append(
                "origin not identified: the document does not say where its information comes "
                "from, so it will weigh less than other sources"
            )
    return doc
