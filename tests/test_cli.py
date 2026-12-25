import subprocess
import sys
from pathlib import Path

import pytest

import cv
from scripts import ingest_web
from scripts.lib import io
from tests.conftest import make_pdf

PDF = make_pdf([[(50, 700, "Curriculum Vitae"), (50, 680, "Jane Doe")]])


def test_help_needs_no_dependencies():
    script = Path(cv.__file__)
    # -S skips site-packages, -I ignores the environment.
    run = subprocess.run([sys.executable, "-I", "-S", script, "--help"], capture_output=True)
    assert run.returncode == 0 and b"ingest-github" in run.stdout


@pytest.mark.parametrize("extra", [[], ["--webs", " , "]])
def test_at_least_one_source_is_required(root, capsys, extra):
    assert cv.main(["ingest", *extra]) == 2
    assert "at least one source" in capsys.readouterr().err


def test_one_failure_does_not_stop_the_others(root, capsys, monkeypatch):
    seen = []

    def fake_web(url):
        seen.append(url)
        raise io.IngestError("boom \x1b[31m")

    monkeypatch.setattr(ingest_web, "ingest_web", fake_web)
    (root / "cv.pdf").write_bytes(PDF)
    code = cv.main(
        ["ingest", "--candidate", "t", "--docs", str(root / "none.pdf"), str(root / "cv.pdf"),
         "--webs", "https://a.example/?k=SECRET, https://b.example"]
    )  # fmt: skip
    output = capsys.readouterr()
    assert code == 1
    assert seen == ["https://a.example/?k=SECRET", "https://b.example"]
    assert "1 ingested, 3 failed" in output.out
    assert "additional_info.md" in output.err
    assert "none.pdf: the file does not exist" in output.err
    assert "SECRET" not in output.err and "\x1b" not in output.err
    header, body = io.read_raw(root / "candidates/t/raw/doc_cv_pdf.md")
    assert header["origin"] == "cv.pdf" and header["doc_type"] == "cv"
    assert "Jane Doe" in body


def test_unsupported_folder_entries_are_reported(root, capsys):
    (root / "in").mkdir()
    (root / "in" / "cv.pdf").write_bytes(PDF)
    (root / "in" / "diploma.jpg").write_bytes(b"x")
    assert cv.main(["ingest", "--docs", str(root / "in")]) == 0
    output = capsys.readouterr()
    assert "diploma.jpg: not a supported document" in output.err
    assert "additional_info.md" in output.err
    assert "1 ingested, 0 failed, 1 skipped" in output.out


def test_candidate_precedence(root):
    (root / "cv.pdf").write_bytes(PDF)
    command = ["ingest-doc", str(root / "cv.pdf")]
    cv.main(command)
    (root / "config.yaml").write_text("candidate: jane\n")
    cv.main(command)
    cv.main([*command, "--candidate", "flag"])
    assert {p.name for p in (root / "candidates").iterdir()} == {"default", "jane", "flag"}


def test_same_output_name_in_one_run_is_reported(root, capsys):
    for name in ("My CV.pdf", "my-cv.pdf"):
        (root / name).write_bytes(PDF)
    assert cv.main(["ingest", "--docs", str(root)]) == 1
    assert "rename one of them" in capsys.readouterr().err


def test_invalid_candidate_and_config(root, capsys):
    assert cv.main(["ingest-doc", "x.pdf", "--candidate", "../../etc"]) == 2
    (root / "config.yaml").write_text("github: 3")
    assert cv.main(["ingest-doc", "x.pdf"]) == 2
