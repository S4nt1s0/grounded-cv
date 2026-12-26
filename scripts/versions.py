"""Copies of cv.md, cv_ats.md and cover_letter.md before they are changed, in work/versions/.

They are numbered (cv.001.md) and never replaced or deleted, so any change can be undone.
"""
from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

from scripts.lib import io

DOCUMENTS = ("cv", "cv_ats", "cover_letter")
FOLDER = "versions"


class VersionError(Exception):
    """An expected failure, with a message meant for the user."""


def _saved(directory: Path, document: str) -> dict[int, Path]:
    pattern = re.compile(rf"{re.escape(document)}\.([0-9]{{3,}})\.md")
    folder = directory / FOLDER
    files = sorted(folder.iterdir()) if folder.is_dir() else []
    return {int(match[1]): path for path in files if (match := pattern.fullmatch(path.name))}


def save(directory: Path, document: str) -> int:
    """Copy the current document, unless that text is already kept. Returns its number."""
    source = directory / f"{document}.md"
    if not source.is_file():
        raise VersionError(f"{source.name} does not exist")
    data, saved = source.read_bytes(), _saved(directory, document)
    for number, path in saved.items():
        if path.read_bytes() == data:
            return number
    number = max(saved, default=0) + 1
    (directory / FOLDER).mkdir(mode=0o700, exist_ok=True)
    io.write_atomic(directory / FOLDER / f"{document}.{number:03}.md", data)
    return number


def restore(directory: Path, document: str, number: int) -> tuple[int, int]:
    """Put a version back, keeping the current one first. Returns both numbers."""
    saved = _saved(directory, document)
    if number not in saved:
        raise VersionError(f"there is no version {number} of {document}.md")
    current = save(directory, document)
    io.write_atomic(directory / f"{document}.md", saved[number].read_bytes())
    return current, number


def listing(directory: Path, document: str) -> list[tuple[int, str]]:
    return [
        (number, datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d %H:%M"))
        for number, path in sorted(_saved(directory, document).items())
    ]
