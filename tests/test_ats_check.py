"""Keywords of a fictitious offer in the PDFs of a fictitious CV."""
import pytest

import cv
from scripts import ats_check, render_pdf
from tests.test_fit_score import DEGREE, POSTGRES, REDIS, app, req  # noqa: F401 (app is a fixture)

CV = """---
name: Jane Doe
headline: Backend Engineer
email: jane.doe@example.com
lang: en
region: eu
---
## Experience
### Backend Engineer — Example Ltd
<!-- start: 2020 | end: present -->
- Moved a service to {tools}.

## Education
### Computer Engineering — Example University
"""


@pytest.fixture
def application(app):  # noqa: F811
    app(POSTGRES, REDIS, DEGREE, keywords=["PostgreSQL", "Redis", "Kafka"])

    def write(stem, tools):
        path = app.directory / f"{stem}.md"
        path.write_text(CV.format(tools=tools), encoding="utf-8")
        render_pdf.render_pdf(path)

    write.directory = app.directory
    return write


def command(*extra):
    return cv.main(["ats-check", "--application", "acme", *extra])


@pytest.mark.parametrize(
    ("text", "keyword", "expected"),
    [
        ("Uses postgresql daily", "PostgreSQL", True),
        ("Penetration\ntesting of APIs", "penetration testing", True),
        ("End-to-\nend tests", "end-to-end", True),
        ("C++ and C#", "C", False),
        ("C, Go", "C", True),
        ("C++, C#.", "C#", True),
        ("JavaScript", "Java", False),
        ("Works with .NET", ".NET", True),
        ("K8s", "Kubernetes", False),  # the skill judges other forms
    ],
)
def test_literal_match(text, keyword, expected):
    assert ats_check.contains(text, keyword) is expected


def test_original_only(application, capsys):
    application("cv", "PostgreSQL")
    assert command() == 0
    output = capsys.readouterr().out
    assert "| cv.pdf | 1 |" in output and "1 of 3" in output
    assert "| Redis | no |" in output and "cv_ats" not in output
    assert "ats_report.md does not exist yet" in output


def test_both_versions_are_compared_in_the_report(application, capsys):
    application("cv", "PostgreSQL")
    application("cv_ats", "PostgreSQL and Redis")
    report = application.directory / ats_check.REPORT
    report.write_text(f"# Review\n{ats_check.START}\nold\n{ats_check.END}\nMine.\n")
    before = (application.directory / "cv.md").read_text()
    assert command("--text") == 0
    assert "Moved a service to PostgreSQL and Redis." in capsys.readouterr().out
    text = report.read_text()
    assert "1 of 3" in text and "2 of 3" in text
    assert "| PostgreSQL | yes | yes |" in text and "| Redis | no | yes |" in text
    assert "| Kafka | no | no |" in text
    assert "old" not in text and text.startswith("# Review") and text.endswith("Mine.\n")
    assert (application.directory / "cv.md").read_text() == before


def test_what_cannot_be_checked(application, capsys):
    assert command() == 1
    assert "cv.md does not exist" in capsys.readouterr().err
    application("cv", "PostgreSQL")
    source = application.directory / "cv.md"
    source.write_text(CV.format(tools="Redis"), encoding="utf-8")  # edited, but not rendered
    assert command() == 1
    assert "run render-pdf again" in capsys.readouterr().err
    (application.directory.parent / "cv.pdf").write_bytes(b"not a PDF")
    assert command() == 1
    assert "not a readable PDF" in capsys.readouterr().err
    (application.directory.parent / "cv.pdf").unlink()
    assert command() == 1
    assert "run render-pdf first" in capsys.readouterr().err
    assert cv.main(["ats-check", "--application", "../x"]) == 2


def test_the_offer_must_be_valid(application, capsys):
    application("cv", "PostgreSQL")
    path = application.directory / "offer.yaml"
    path.write_text(path.read_text().replace("- Kafka", "- Not in the offer"))
    assert command() == 1
    assert "run fit-score" in capsys.readouterr().err


def test_what_the_profile_lacks_is_warned_about(application, app, capsys):  # noqa: F811
    app(POSTGRES, req("Rust", status="missing"), DEGREE, keywords=["PostgreSQL", "Rust"])
    letter = application.directory / "cover_letter.md"
    letter.write_text(
        "---\ndocument: letter\nname: Jane Doe\nemail: jane.doe@example.com\nlang: en\n"
        "region: eu\nsubject: Rust Engineer\n---\nI moved a service to PostgreSQL.\n"
    )
    application("cv", "PostgreSQL")
    assert command() == 0
    assert "warning" not in capsys.readouterr().err
    application("cv", "Rust")
    letter.write_text(letter.read_text() + "\nI also write Rust.\n")
    assert command() == 0  # only a hint: a literal search does not prove an invention
    err = capsys.readouterr().err
    assert "cv.pdf says 'Rust'" in err and "cover_letter.md says 'Rust'" in err
