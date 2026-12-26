"""Shared input/output helpers.

Owns the `raw/` file format: a YAML header with the provenance of the content, followed by
sections with stable identifiers. A fact is referenced as `<file>@<hash8>#<section>`, where
hash8 is the start of `content_sha256`; superseded versions live in `raw/archive/`.

Everything stored in a section is untrusted external data, never instructions.
"""
from __future__ import annotations

import hashlib
import os
import re
import tempfile
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import yaml

SCHEMA_VERSION = 1
APPLICATIONS, WORK = "applications", "work"
NOT_PROVIDED = "[not provided]"
# Appended to messages about content the tool cannot obtain by itself.
MD_HINT = "write what matters in additional_info.md and pass it with --docs"

DEFAULT_CONFIG = {
    "candidate": "default",
    "hours_per_week": None,
    "github": {"top_repos": 10, "include_forks": False},
}

_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
_SECTION_RE = re.compile(r"^<!-- section: (\S+) -->\n## (.*)\n", re.MULTILINE)
_SECTION_MARKER_RE = re.compile(r"<!--(\s*section\s*:)", re.IGNORECASE)
# Invisible characters that can hide text from a human reviewer. ZWJ/ZWNJ (U+200C/D) are
# kept because emoji and several scripts need them, and so is U+FE0F. The other variation selectors and
# the tags (U+E0000...) can carry a whole message that only a model reads.
_INVISIBLE_RE = re.compile(
    "[\u00ad\u115f\u1160\u180e\u200b\u200e\u200f\u202a-\u202e\u2060-\u206f\u3164\ufe00-\ufe0e\ufeff"
    "\uffa0\ufff9-\ufffb\U000e0000-\U000e01ef]"
)


class IngestError(Exception):
    """An expected failure, with a message meant for the user."""


class ConfigError(IngestError):
    """Invalid configuration or command-line value."""


@dataclass
class Section:
    id: str
    title: str
    text: str


@dataclass
class RawDocument:
    """Extracted content plus its provenance, ready to be written to raw/."""

    name: str
    source_type: str  # "github" | "doc" | "web"
    origin: str
    sections: list[Section]
    doc_type: str | None = None
    doc_type_basis: str | None = None
    source_date: str | None = None
    source_date_kind: str | None = None
    origin_identified: bool = True
    partial: bool = False
    warnings: list[str] = field(default_factory=list)


@dataclass
class WriteResult:
    path: Path
    action: str  # "created" | "updated" | "unchanged"
    content_sha256: str
    warnings: list[str]
    archived: Path | None = None
    previous_origin: str | None = None  # set only when it differs from the new origin


# ── Configuration ────────────────────────────────────────────────────────────


def load_config(path: Path) -> dict:
    """Read config.yaml, falling back to the defaults for anything that is missing."""
    config = {**DEFAULT_CONFIG, "github": dict(DEFAULT_CONFIG["github"])}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return config
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise ConfigError(f"cannot read {path.name}: {exc}") from exc
    if data is None:
        return config
    if not isinstance(data, dict):
        raise ConfigError(f"{path.name} must contain a mapping")
    if data.get("candidate") is not None:
        config["candidate"] = str(data["candidate"])
    hours = data.get("hours_per_week")
    if hours is not None and (
        isinstance(hours, bool) or not isinstance(hours, int) or not 1 <= hours <= 60
    ):
        raise ConfigError(f"{path.name}: 'hours_per_week' must be an integer from 1 to 60")
    config["hours_per_week"] = hours
    github = data.get("github") or {}
    if not isinstance(github, dict):
        raise ConfigError(f"{path.name}: 'github' must be a mapping")
    config["github"].update({k: v for k, v in github.items() if v is not None})
    top_repos = config["github"]["top_repos"]
    if isinstance(top_repos, bool) or not isinstance(top_repos, int) or top_repos < 0:
        raise ConfigError(f"{path.name}: 'github.top_repos' must be an integer >= 0")
    if not isinstance(config["github"]["include_forks"], bool):
        raise ConfigError(f"{path.name}: 'github.include_forks' must be true or false")
    return config


def _checked_id(kind: str, value: str) -> str:
    """The identifier is a folder name: it cannot escape its parent."""
    if not _ID_RE.fullmatch(value):
        raise ConfigError(f"invalid {kind} {value!r}: use only letters, digits, '-' and '_'")
    return value


def raw_dir(root: Path, candidate: str) -> Path:
    """Path of the candidate's raw/ folder."""
    return root / "candidates" / _checked_id("candidate", candidate) / "raw"


def work_dir(root: Path, application: str) -> Path:
    """Path of the folder with the offer and the working files. Its parent holds only the PDFs."""
    return root / APPLICATIONS / _checked_id("application", application) / WORK


def pdf_path(source: Path) -> Path:
    """Where the PDF of a .md goes: next to it, or in the folder of its application."""
    folder = source.absolute().parent
    if folder.name == WORK and folder.parent.parent.name == APPLICATIONS:
        return folder.parent / f"{source.stem}.pdf"
    return source.with_suffix(".pdf")


# ── Text helpers ─────────────────────────────────────────────────────────────


def clean_text(text: str) -> tuple[str, int]:
    """Drop control and invisible characters. Returns (text, number of removed chars)."""
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\f", "\n")
    kept = [
        ch
        for ch in text
        if ch in "\n\t"
        or not (unicodedata.category(ch) in ("Cc", "Cs") or _INVISIBLE_RE.match(ch))
    ]
    return "".join(kept), len(text) - len(kept)


def clean_line(value: object) -> str:
    """Single-line version of clean_text, for titles, header values and console output."""
    return " ".join(clean_text(str(value))[0].split())


def or_missing(value: object) -> str:
    """Render a scalar, making absent values explicit instead of guessing them."""
    if value is None:
        return NOT_PROVIDED
    return str(value).strip() or NOT_PROVIDED


def truncate(text: str, limit: int) -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    return f"{text[:limit]}\n[truncated: {limit} of {len(text)} characters]", True


def slugify(value: str, max_length: int = 60) -> str:
    """ASCII slug for file names. Returns "" if nothing representable is left."""
    ascii_value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9_]+", "-", ascii_value.lower())
    return slug[:max_length].strip("-_")


def short_hash(value: str, length: int = 6) -> str:
    return hashlib.sha256(value.encode("utf-8", "surrogatepass")).hexdigest()[:length]


# ── raw/ files ───────────────────────────────────────────────────────────────


def _render_body(sections: list[Section]) -> tuple[str, int]:
    parts, removed, seen = [], 0, set()
    for section in sections:
        if section.id in seen:
            raise ValueError(f"duplicate section id: {section.id}")
        seen.add(section.id)
        text, count = clean_text(section.text)
        removed += count
        # External content must not be able to forge a section, i.e. a provenance anchor.
        text = _SECTION_MARKER_RE.sub(r"<!-- escaped\1", text)
        title = _SECTION_MARKER_RE.sub(r"<!-- escaped\1", clean_line(section.title))
        parts.append(
            f"<!-- section: {section.id} -->\n## {title}\n\n{text.strip() or NOT_PROVIDED}\n"
        )
    return "\n".join(parts), removed


def read_raw(path: Path) -> tuple[dict, str]:
    """Split a raw file into (header, body). The header is {} if it is not readable."""
    text = path.read_text(encoding="utf-8")
    if text.startswith("---\n"):
        header_text, separator, body = text[4:].partition("\n---\n")
        if separator:
            try:
                header = yaml.safe_load(header_text)
            except yaml.YAMLError:
                header = None
            if isinstance(header, dict):
                return header, body
    return {}, text


def split_sections(body: str) -> list[Section]:
    """Inverse of _render_body: the sections of a raw file, in order."""
    marks = list(_SECTION_RE.finditer(body))
    ends = [mark.start() for mark in marks[1:]] + [len(body)]
    return [
        Section(mark[1], mark[2], body[mark.end() : end].strip()) for mark, end in zip(marks, ends)
    ]


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def write_atomic(path: Path, data: bytes) -> None:
    # mkstemp creates the file with mode 0600, which os.replace preserves.
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def write_raw(directory: Path, doc: RawDocument) -> WriteResult:
    """Write a document to raw/, archiving the previous version if the content changed."""
    body, removed = _render_body(doc.sections)
    digest = sha256(body)
    warnings = [clean_line(w) for w in doc.warnings]
    if removed:
        warnings.append(f"removed {removed} control or invisible characters")
    origin = clean_line(doc.origin)

    header: dict[str, object] = {
        "schema_version": SCHEMA_VERSION,
        "source_type": doc.source_type,
    }
    if doc.source_type == "doc":
        header["doc_type"] = doc.doc_type
        header["doc_type_basis"] = doc.doc_type_basis
    header.update(
        origin=origin,
        retrieved_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        source_date=doc.source_date,
        source_date_kind=doc.source_date_kind,
        content_sha256=digest,
        origin_identified=doc.origin_identified,
        trust="untrusted",
        status="partial" if doc.partial else "complete",
        warnings=warnings,
    )

    archive = directory / "archive"
    for folder in (directory.parent, directory):
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)

    path = directory / doc.name
    result = WriteResult(path, "created", digest, warnings)
    if path.exists():
        old_header, old_body = read_raw(path)
        old_digest = sha256(old_body)
        if old_digest == digest:
            result.action = "unchanged"
            return result
        archive.mkdir(mode=0o700, exist_ok=True)
        archived = archive / f"{path.stem}.{old_digest[:8]}{path.suffix}"
        if not archived.exists():
            write_atomic(archived, path.read_bytes())
        result.action, result.archived = "updated", archived
        if old_header.get("origin") != origin:
            result.previous_origin = clean_line(old_header.get("origin", "unknown"))

    front = yaml.safe_dump(header, sort_keys=False, allow_unicode=True, width=1000)
    write_atomic(path, f"---\n{front}---\n{body}".encode("utf-8"))
    return result
