"""Copies of a document before it is changed."""
import pytest

import cv


@pytest.fixture
def work(root):
    directory = root / "applications" / "acme" / "work"
    directory.mkdir(parents=True)
    (directory / "cv.md").write_text("one")
    return directory


def command(*extra, document="cv"):
    return cv.main(["versions", "--application", "acme", "--document", document, *extra])


def test_save_and_undo(work, capsys):
    document = work / "cv.md"
    assert command("--save") == 0
    assert command("--save") == 0  # the same text is not kept twice
    assert [p.name for p in (work / "versions").iterdir()] == ["cv.001.md"]
    document.write_text("two")
    capsys.readouterr()
    assert command("--restore", "1") == 0
    assert "current one as version 2, and restored version 1" in capsys.readouterr().out
    assert document.read_text() == "one"
    assert command("--restore", "2") == 0 and document.read_text() == "two"


def test_versions_that_do_not_exist(work, capsys):
    assert command("--restore", "7") == 1
    assert (work / "cv.md").read_text() == "one" and not (work / "versions").exists()
    assert command("--save", document="cover_letter") == 1
    assert "cover_letter.md does not exist" in capsys.readouterr().err
    assert command() == 0
