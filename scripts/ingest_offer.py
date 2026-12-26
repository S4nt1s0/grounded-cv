"""One job offer -> applications/<id>/work/offer.md, in the raw/ file format.

The offer comes from a public page (with every protection of ingest_web), from a document, or from
text that the user pasted. It is untrusted data, like everything in raw/.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from scripts import ingest_doc, ingest_web
from scripts.lib import io
from scripts.lib.io import IngestError, RawDocument, Section

OFFER = "offer.md"
PASTED = "pasted.txt"  # where the skill leaves the text that the user pasted
PASTE_HINT = "paste the text of the offer instead"
FORMATS = (".pdf", ".docx", ".md", ".txt")
_LINKEDIN = ("linkedin.com", "lnkd.in")


def _reject_linkedin(url: str) -> None:
    host = (ingest_web.parse_url(url).hostname or "").rstrip(".").lower()
    if any(host == name or host.endswith(f".{name}") for name in _LINKEDIN):
        raise IngestError(f"LinkedIn pages are never read; {PASTE_HINT}")


def _from_web(url: str) -> RawDocument:
    _reject_linkedin(url)
    document = ingest_web.ingest_web(url)
    _reject_linkedin(document.origin)  # it may have been a redirect
    return document


def _from_text(path: Path) -> RawDocument:
    try:
        if path.stat().st_size > ingest_doc.MAX_FILE_BYTES:
            raise IngestError("the file is too large")
        text = path.read_bytes().decode("utf-8-sig")
    except UnicodeDecodeError:
        raise IngestError("the file is not UTF-8 text; save it as UTF-8") from None
    except OSError as exc:
        raise IngestError(f"cannot read the file: {exc.strerror}") from None
    if "\0" in text:
        raise IngestError("the file is not a text file")
    if not text.strip():
        raise IngestError("the file is empty")
    modified = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
    return RawDocument(
        name=OFFER,
        source_type="file",
        origin=str(path),
        sections=[Section("content", "Content", text)],
        source_date=modified.date().isoformat(),
        source_date_kind="file_modified",
    )


def _from_file(path: Path, root: Path) -> RawDocument:
    if path.suffix.lower() not in FORMATS:
        raise IngestError(f"unsupported format; use {', '.join(FORMATS)}, or {PASTE_HINT}")
    if not path.is_file():
        raise IngestError("the file does not exist")
    if path.suffix.lower() in (".md", ".txt"):
        document = _from_text(path)
    else:
        document = ingest_doc.ingest_doc(path, root)
        # Whether a document says who wrote it matters for a profile, not for an offer.
        document.warnings = [w for w in document.warnings if "origin not identified" not in w]
        document.origin_identified = True
    document.source_type = "file"
    resolved, base = path.resolve(), root.resolve()
    document.origin = str(resolved.relative_to(base) if resolved.is_relative_to(base) else resolved)
    return document


def ingest_offer(
    directory: Path, root: Path, file: Path | None = None, url: str | None = None
) -> io.WriteResult:
    """Save the offer. With both a file and a URL, the URL is only recorded, not visited."""
    if file is None:
        if url is None:
            raise IngestError("give a file or a URL")
        document = _from_web(url)
    else:
        document = _from_file(file, root)
        if file.resolve() == (directory / PASTED).resolve():
            document.source_type, document.origin = "pasted", "pasted by the user"
            document.source_date = document.source_date_kind = None
        if url is not None:
            document.origin += f" (address given: {ingest_web.parse_url(url).geturl()})"
    document.name = OFFER
    document.warnings = [w.replace(io.MD_HINT, PASTE_HINT) for w in document.warnings]
    return io.write_raw(directory, document)
