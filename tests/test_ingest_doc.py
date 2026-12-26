import struct
import time
import zipfile
import zlib

import docx
import pytest
from docx.oxml import parse_xml

from scripts.ingest_doc import classify, expand_paths, ingest_doc
from scripts.lib.io import IngestError
from tests.conftest import make_pdf

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


def write(path, data):
    path.write_bytes(data)
    return path


def text_of(doc):
    return "\n".join(s.text for s in doc.sections)


def section(doc, section_id):
    return next(s.text for s in doc.sections if s.id == section_id)


# ── PDF ──────────────────────────────────────────────────────────────────────


def test_pdf_text_type_and_date(tmp_path):
    pages = [[(50, 700, "Experience"), (50, 680, "Acme Corp"), (50, 660, "Skills")], []]
    pdf = make_pdf(pages, info="<< /ModDate (D:20240301120000Z) >>")
    doc = ingest_doc(write(tmp_path / "Mi CV.pdf", pdf), tmp_path)
    assert doc.name == "doc_mi-cv_pdf.md"
    assert doc.origin == "Mi CV.pdf"
    assert (doc.doc_type, doc.doc_type_basis) == ("cv", "content")
    assert (doc.source_date, doc.source_date_kind) == ("2024-03-01", "pdf_modified")
    assert "Acme Corp" in section(doc, "page-1")
    assert section(doc, "page-2") == "[no text on this page]"


def test_pdf_without_text_is_an_error(tmp_path):
    with pytest.raises(IngestError, match="no extractable text"):
        ingest_doc(write(tmp_path / "scan.pdf", make_pdf([[]])), tmp_path)


def test_encrypted_pdf(tmp_path):
    key = "<" + "00" * 32 + ">"
    trailer = (
        f" /ID [<00><00>] /Encrypt << /Filter /Standard /V 1 /R 2 /O {key} /U {key} /P -4 >>"
    )
    with pytest.raises(IngestError, match="password-protected"):
        ingest_doc(write(tmp_path / "a.pdf", make_pdf([[(5, 5, "x")]], trailer)), tmp_path)


def two_columns():
    left = [(30, 700 - 20 * i, f"left{i}") for i in range(6)]
    right = [(250, 700 - 20 * i, f"right{i} text") for i in range(6)]
    return left + right


def test_linkedin_pdf_columns_are_separated(tmp_path):
    items = two_columns() + [(280, 20, "Page 1 of 1"), (30, 500, "\\(LinkedIn\\)")]
    doc = ingest_doc(write(tmp_path / "Profile.pdf", make_pdf([items])), tmp_path)
    assert (doc.doc_type, doc.doc_type_basis) == ("linkedin", "content")
    text = section(doc, "page-1")
    assert text.index("left5") < text.index("right0")
    assert "Page 1 of 1" in text
    assert any("two columns detected" in w for w in doc.warnings)


def test_other_two_column_pdf_only_warns(tmp_path):
    doc = ingest_doc(write(tmp_path / "cv.pdf", make_pdf([two_columns()])), tmp_path)
    assert "left0 right0" in section(doc, "page-1")
    assert any("possible two-column" in w for w in doc.warnings)


@pytest.mark.parametrize("data", [b"not a pdf", b"%PDF-1.4 garbage", b""])
def test_corrupt_pdf(tmp_path, data):
    with pytest.raises(IngestError):
        ingest_doc(write(tmp_path / "a.pdf", data), tmp_path)


# ── DOCX ─────────────────────────────────────────────────────────────────────


def test_docx_extracts_every_container(tmp_path):
    document = docx.Document()
    document.add_paragraph("Formación")
    document.add_paragraph("Experiencia")
    table = document.add_table(1, 2)
    table.cell(0, 0).text, table.cell(0, 1).text = "Python", "5 years"
    document.sections[0].header.paragraphs[0].text = "jane@example.com"
    body = document.element.body
    body.insert(0, parse_xml(
        f"<w:sdt {W}><w:sdtContent><w:p><w:r><w:t>In control</w:t></w:r></w:p></w:sdtContent></w:sdt>"
    ))  # fmt: skip
    body.insert(1, parse_xml(
        f"<w:p {W}><w:ins w:id='1' w:author='x'><w:r><w:t>Inserted</w:t></w:r></w:ins>"
        "<w:del w:id='2' w:author='x'><w:r><w:delText>Deleted</w:delText></w:r></w:del>"
        "<w:r><w:pict><w:txbxContent><w:p><w:r><w:t>In box</w:t></w:r></w:p></w:txbxContent>"
        "</w:pict></w:r></w:p>"
    ))  # fmt: skip
    path = tmp_path / "cv.docx"
    document.save(path)
    doc = ingest_doc(path, tmp_path)
    assert (doc.doc_type, doc.doc_type_basis) == ("cv", "content")
    assert section(doc, "header") == "jane@example.com"
    assert section(doc, "text-boxes") == "In box"
    text = section(doc, "body")
    assert "In control" in text and "Inserted" in text and "Python | 5 years" in text
    assert "Deleted" not in text_of(doc) and "In box" not in text
    assert doc.source_date_kind == "docx_modified"


def test_docx_images_are_reported(tmp_path):
    def chunk(kind, data):
        checksum = zlib.crc32(kind + data)
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", checksum)

    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 0, 0, 0, 0))
    png += chunk(b"IDAT", zlib.compress(b"\0\0")) + chunk(b"IEND", b"")
    document = docx.Document()
    document.add_paragraph("Text")
    document.add_picture(str(write(tmp_path / "a.png", png)))
    document.save(tmp_path / "cv.docx")
    doc = ingest_doc(tmp_path / "cv.docx", tmp_path)
    assert doc.warnings[0].startswith("1 images not processed")


def test_empty_or_corrupt_docx(tmp_path):
    path = tmp_path / "a.docx"
    docx.Document().save(path)
    with pytest.raises(IngestError, match="no extractable text"):
        ingest_doc(path, tmp_path)
    with pytest.raises(IngestError, match="cannot be read"):
        ingest_doc(write(path, b"nope"), tmp_path)


def test_docx_bomb_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr("scripts.ingest_doc.MAX_EXPANDED_BYTES", 1000)
    path = tmp_path / "a.docx"
    docx.Document().save(path)
    with pytest.raises(IngestError, match="unreasonable size"):
        ingest_doc(path, tmp_path)


# ── LinkedIn export ──────────────────────────────────────────────────────────


def export(tmp_path, files):
    path = tmp_path / "export.zip"
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return path


def test_linkedin_zip_reads_only_the_allowlist(tmp_path, monkeypatch):
    opened = []
    real_read = zipfile.ZipFile.read

    def read(self, member, *args):
        opened.append(getattr(member, "filename", member))
        return real_read(self, member, *args)

    monkeypatch.setattr(zipfile.ZipFile, "read", read)
    path = export(tmp_path, {
        "Positions.csv": "\ufeffCompany Name,Title,Started On,Finished On\n"
                         "Acme,Engineer,Mar 2021,\nFoo,Intern,2019,2020\n",
        "Skills.csv": "Name\n",
        "messages.csv": "FROM,CONTENT\nBob,private words\n",
        "Connections.csv": "First Name\nAlice\n",
    })  # fmt: skip
    doc = ingest_doc(path, tmp_path)
    assert opened == ["Positions.csv", "Skills.csv"]
    assert [s.id for s in doc.sections] == ["positions-1", "positions-2", "skills"]
    assert "- Finished On: [not provided]" in section(doc, "positions-1")
    assert "private words" not in text_of(doc) and "Alice" not in text_of(doc)
    assert (doc.doc_type, doc.doc_type_basis) == ("linkedin", "structure")
    assert "2 other files in the export were not opened" in doc.warnings
    assert any("profile.csv" in w for w in doc.warnings)


def test_linkedin_zip_marks_unreadable_files(tmp_path, monkeypatch):
    monkeypatch.setattr("scripts.ingest_doc.MAX_CSV_BYTES", 30)
    path = export(tmp_path, {"Skills.csv": "Name\nPython\n", "Projects.csv": "Title\n" + "x" * 50})
    doc = ingest_doc(path, tmp_path)
    assert doc.partial
    assert section(doc, "projects") == "[unreadable: file too large]"
    assert "Python" in section(doc, "skills-1")


def test_other_zip_files_are_rejected(tmp_path):
    with pytest.raises(IngestError, match="not a LinkedIn data export"):
        ingest_doc(export(tmp_path, {"photo.txt": "x"}), tmp_path)
    with pytest.raises(IngestError, match="corrupt"):
        ingest_doc(write(tmp_path / "b.zip", b"nope"), tmp_path)


# ── Classification and input checks ──────────────────────────────────────────


@pytest.mark.parametrize(
    ("name", "text", "expected"),
    [
        ("linkedin_profile.pdf", "x", ("linkedin", "filename")),
        ("cv_jane.pdf", "x", ("cv", "filename")),
        ("a.pdf", "EXPERIENCIA LABORAL\nx\nFormación académica\n", ("cv", "content")),
        ("a.pdf", "Se certifica que Jane Doe", ("certificate", "content")),
        ("recvd.pdf", "Experience\n", ("unknown", "none")),
    ],
)
def test_classify(name, text, expected):
    assert classify(name, text) == expected


def test_unidentified_origin_is_flagged(tmp_path):
    vague = write(tmp_path / "notes.pdf", make_pdf([[(50, 700, "Python, Docker")]]))
    doc = ingest_doc(vague, tmp_path)
    assert doc.doc_type == "unknown" and not doc.origin_identified
    assert any("origin not identified" in w for w in doc.warnings)

    clear = write(tmp_path / "notes2.pdf", make_pdf([[(50, 700, "Curso en Docker, Acme")]]))
    assert ingest_doc(clear, tmp_path).origin_identified


@pytest.mark.parametrize(
    ("name", "text", "doc_type", "identified"),
    [
        ("private_project_billing.md", "Built with Go", "notes", True),
        ("notes.md", "Python, Docker", "notes", False),
        ("notes.md", "Curso de Docker en Acme", "notes", True),
        ("additional_info.md", "Python, Docker", "additional-info", True),
        ("Aditional-Info.md", "# Experience\n## Skills\n", "additional-info", True),
        ("x.md", "# Experience\n## Skills\n", "cv", True),
    ],
)
def test_markdown(tmp_path, name, text, doc_type, identified):
    doc = ingest_doc(write(tmp_path / name, text.encode()), tmp_path)
    assert (doc.doc_type, doc.origin_identified) == (doc_type, identified)
    assert section(doc, "content") == text
    assert doc.source_date_kind == "file_modified"
    assert any("origin not identified" in w for w in doc.warnings) is not identified


@pytest.mark.parametrize("data", [b"", b"  \n", b"\xff\xfe", b"a\0b"])
def test_invalid_markdown(tmp_path, data):
    with pytest.raises(IngestError):
        ingest_doc(write(tmp_path / "a.md", data), tmp_path)


def test_input_errors(tmp_path, monkeypatch):
    with pytest.raises(IngestError, match="does not exist"):
        ingest_doc(tmp_path / "none.pdf", tmp_path)
    with pytest.raises(IngestError, match="unsupported format '.odt'"):
        ingest_doc(write(tmp_path / "a.odt", b"x"), tmp_path)
    monkeypatch.setattr("scripts.ingest_doc.MAX_FILE_BYTES", 3)
    with pytest.raises(IngestError, match="larger than"):
        ingest_doc(write(tmp_path / "a.pdf", b"%PDF-"), tmp_path)


def test_expand_paths(tmp_path):
    for name in ("b.pdf", "a.docx", "photo.jpg", ".hidden.pdf"):
        write(tmp_path / name, b"x")
    (tmp_path / "sub").mkdir()
    write(tmp_path / "sub" / "deep.pdf", b"x")
    files, skipped = expand_paths([str(tmp_path), str(tmp_path / "b.pdf"), "missing.pdf"])
    assert [f.name for f in files] == ["a.docx", "b.pdf", "missing.pdf"]
    assert [s.name for s in skipped] == ["photo.jpg", "sub"]


@pytest.mark.parametrize("filler", ["\n", " ", "-\n"])
def test_classification_time_does_not_explode(filler):
    started = time.monotonic()
    text = filler * 200_000
    assert classify("x.pdf", f"{text}x") == ("unknown", "none")
    assert classify("x.pdf", f"{text}Skills:\n- Education -\n")[0] == "cv"
    assert time.monotonic() - started < 5


def test_pdf_limits(tmp_path, monkeypatch):
    path = write(tmp_path / "a.pdf", make_pdf([[(50, 700, "Hello")]]))
    monkeypatch.setattr("scripts.ingest_doc.PDF_SECONDS", 0.3)
    monkeypatch.setattr("scripts.ingest_doc._read_pdf", lambda path: time.sleep(20))
    started = time.monotonic()
    with pytest.raises(IngestError, match="took longer"):
        ingest_doc(path, tmp_path)
    assert time.monotonic() - started < 5
    monkeypatch.setattr("scripts.ingest_doc.PDF_SECONDS", 20)
    monkeypatch.setattr("scripts.ingest_doc._read_pdf", lambda path: bytearray(4 * 1024**3))
    with pytest.raises(IngestError, match="memory limit"):
        ingest_doc(path, tmp_path)


@pytest.mark.parametrize(
    ("before", "size", "x", "unseen"),
    [
        ("", 10, 50, 0),
        ("1 g", 10, 50, 6),  # white on white
        ("0 g 0 0 600 800 re f 1 g", 10, 50, 0),  # white on black
        ("", 1, 50, 6),
        ("", 10, 5000, 6),
    ],
)
def test_pdf_text_that_a_person_does_not_see(tmp_path, before, size, x, unseen):
    text = f"0 g BT /F1 10 Tf 50 700 Td (Visible) Tj ET {before} BT /F1 {size} Tf {x} 600 Td (Secret) Tj ET"
    stream = "BT /F1 10 Tf 50 700 Td (PLACEHOLDER) Tj ET"
    data = make_pdf([[(50, 700, "PLACEHOLDER")]]).decode("latin-1")
    data = data.replace(stream, text).replace(f"/Length {len(stream)}", f"/Length {len(text)}")
    warnings = ingest_doc(write(tmp_path / "a.pdf", data.encode("latin-1")), tmp_path).warnings
    assert [w for w in warnings if "may not see" in w] == (
        [f"page 1: {unseen} characters that a person may not see (white, tiny or outside the page) "
         "are in the text; compare it with the document"] if unseen else []
    )
