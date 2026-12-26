import copy
from pathlib import Path

import pytest
import yaml

import cv
from scripts.lib import io, profile
from tests import demo_raw
from tests.demo_raw import CV, GITHUB, INFO, LINKEDIN, NOTES


@pytest.fixture
def home(root):
    """The folder of a candidate with the fictitious raw/."""
    directory = root / "candidates" / "demo"
    demo_raw.write(directory / "raw")
    return directory


def refs(home):
    return {p.name: io.sha256(io.read_raw(p)[1])[:8] for p in (home / "raw").glob("*.md")}


def build(home) -> dict:
    """A correct draft for the fictitious raw/, with its conflict already resolved."""
    at = refs(home)
    page = f"{CV}@{at[CV]}#page-1"
    position = f"{LINKEDIN}@{at[LINKEDIN]}#positions-1"
    repo = f"{GITHUB}@{at[GITHUB]}#repo-demo-rate-limiter"
    return {
        "schema_version": 1,
        "built_from": [f"{name}@{hash8}" for name, hash8 in sorted(at.items())],
        "contact": {
            "name": {"value": "Jane Doe", "source": [page]},
            "email": {"value": "jane.doe@example.com", "source": [page]},
            "phone": {"value": "+34 600 000 000", "source": [page]},
            "links": [
                {
                    "label": "GitHub",
                    "url": "https://github.com/jane-doe-example",
                    "source": [f"{GITHUB}@{at[GITHUB]}#profile"],
                }
            ],
        },
        "experience": [
            {
                "id": "pagos-backend",
                "role": "Backend Engineer",
                "company": "Pagos Ficticios SL",
                "start": "2020-03",
                "end": "present",
                "source": [page, position, "user"],
                "highlights": [
                    {"text": "Cut the main API latency by 40% with Redis.", "source": [page]}
                ],
                "tech": [{"name": "Redis", "source": [page]}],
            }
        ],
        "education": [
            {
                "id": "ejemplo-degree",
                "degree": "Degree in Computer Engineering",
                "original": "Grado en Ingeniería Informática",
                "institution": "Universidad Ejemplo",
                "start": "2012",
                "end": "2016",
                "source": [page],
            }
        ],
        "projects": [
            {
                "id": "demo-rate-limiter",
                "name": "demo-rate-limiter",
                "url": "https://github.com/jane-doe-example/demo-rate-limiter",
                "source": [repo],
                "tech": [{"name": "Rust", "source": [repo]}],
            }
        ],
        "certifications": [
            {
                "id": "secure-coding",
                "name": "Example Secure Coding",
                "issuer": "Academia Inventada",
                "date": "2022",
                "source": [f"{INFO}@{at[INFO]}#content"],
            }
        ],
        "skills": [
            {
                "category": "Data",
                "items": [
                    {"name": "PostgreSQL", "source": [page]},
                    {
                        "name": "Terraform",
                        "source": [f"{NOTES}@{at[NOTES]}#content"],
                        "confidence": "low",
                    },
                ],
            }
        ],
        "conflicts": [
            {
                "target": "pagos-backend.start",
                "values": [
                    {"value": "2020-03", "source": [page]},
                    {"value": "2020-01", "source": [position]},
                ],
                "proposed": "2020-03",
                "reason": "most-recent",
                "status": "resolved",
            }
        ],
        "user_decisions": [
            {
                "date": "2026-12-26",
                "action": "set",
                "target": "pagos-backend.start",
                "value": "2020-03",
            }
        ],
    }


def save(home, data, name=profile.DRAFT):
    text = yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
    (home / name).write_text(text, encoding="utf-8")


def check(home, data, draft=True):
    save(home, data, profile.DRAFT if draft else profile.PROFILE)
    return profile.validate(home, draft)


def text_of(problems):
    return "\n".join(p.message for p in problems)


def accepted(home, data):
    save(home, data)
    report, saved = profile.accept(home)
    assert saved, report
    return saved


def decide(data, **decision):
    data["user_decisions"].append({"date": "2026-12-27", **decision})


# ── Format ───────────────────────────────────────────────────────────────────


def test_valid_profile(home):
    report = check(home, build(home))
    assert (report.errors, report.stale, report.warnings, report.blockers) == ([], [], [], [])
    assert report.counts["skills"] == 2 and report.counts["low confidence"] == 1


def test_schema_template_has_exactly_the_accepted_keys():
    template = yaml.safe_load((Path(cv.__file__).parent / "schema/profile.schema.yaml").read_text())
    assert set(template) == {*profile.TOP_REQUIRED, *profile.TOP_OPTIONAL}
    contact = {*profile.CONTACT_REQUIRED, *profile.CONTACT_OPTIONAL, "links"}
    assert set(template["contact"]) == contact
    for section, (required, optional, lists) in profile.ENTRIES.items():
        (entry,) = template[section]
        assert set(entry) == {"id", "source", "confidence", *required, *optional, *lists}
        for name, main in lists.items():
            assert set(entry[name][0]) == {main, "source"}
    for section, keys in (
        ("conflicts", profile.CONFLICT_KEYS), ("user_decisions", profile.DECISION_KEYS)
    ):  # fmt: skip
        assert set(template[section][0]) == {*keys[0], *keys[1]}


@pytest.mark.parametrize(
    "field, value, message",
    [
        ("start", "2020-13", "invalid start date"),
        ("start", "03/2020", "invalid start date"),
        ("start", "Mar 2020", "invalid start date"),
        ("start", "present", "invalid start date"),
        ("end", "2020-1", "or 'present'"),
        ("end", "2019", "is before 'start'"),
        ("end", "2020-02", "is before 'start'"),
        ("end", "", "is empty"),
        ("end", None, "is empty"),
        ("seniority", "senior", "unknown key 'seniority'"),
        ("id", "Bad ID", "invalid id"),
        ("id", "skills", "invalid id"),
        ("id", "ejemplo-degree", "repeated id"),
        ("highlights", [], "or be left out"),
        ("confidence", "high", "must be low or normal"),
    ],
)
def test_invalid_fields(home, field, value, message):
    data = build(home)
    data["experience"][0][field] = value
    assert message in text_of(check(home, data).errors)


@pytest.mark.parametrize("start, end", [("2020", "2020-01"), ("2020-05", "2020"), ("2020", "2020")])
def test_dates_with_different_precision_are_accepted(home, start, end):
    data = build(home)
    data["education"][0].update(start=start, end=end)
    assert check(home, data).errors == []


def test_invalid_contact(home):
    data = build(home)
    data["contact"]["email"]["value"] = "jane"
    data["contact"]["links"][0]["url"] = "github.com/jane"
    del data["contact"]["name"]
    errors = text_of(check(home, data).errors)
    assert "invalid email" in errors and "invalid URL" in errors
    assert "missing required key 'name'" in errors


@pytest.mark.parametrize(
    "text, message",
    [
        ("", "the file is empty"),
        ("a: [", "invalid YAML"),
        ("- a", "expected keys"),
        ("schema_version: 1\nschema_version: 1", "repeated key"),
        ("a: &x [*x]", "need quotes"),
        ("headline: Fixed issue #3", "text after ' #'"),
        ("headline: a\u200bb", "invisible character U+200B"),
    ],
)
def test_malformed_files(home, text, message):
    (home / profile.DRAFT).write_text(text, encoding="utf-8")
    report = profile.validate(home, draft=True)
    assert message in text_of(report.errors)
    assert report.warnings == []  # nothing else can be said about it


# ── Provenance ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize("source, message", [(None, "missing required key 'source'"), ([], "items")])
def test_every_fact_needs_a_source(home, source, message):
    base = build(home)
    for find in (
        lambda d: d["experience"][0],
        lambda d: d["experience"][0]["highlights"][0],
        lambda d: d["experience"][0]["tech"][0],
        lambda d: d["skills"][0]["items"][0],
        lambda d: d["contact"]["name"],
        lambda d: d["contact"]["links"][0],
    ):
        data = copy.deepcopy(base)
        if source is None:
            del find(data)["source"]
        else:
            find(data)["source"] = source
        assert message in text_of(check(home, data).errors)


@pytest.mark.parametrize(
    "old, new, message",
    [
        ("@{hash}", "@00000000", "wrong hash"),
        ("#page-1", "#page-9", "no section 'page-9'"),
        (CV, "doc_other_pdf.md", "raw/doc_other_pdf.md does not exist"),
        (CV, "../" + CV, "invalid source"),
        ("#page-1", "", "invalid source"),
    ],
)
def test_broken_references(home, old, new, message):
    data = build(home)
    source = data["education"][0]["source"]
    source[0] = source[0].replace(old.format(hash=refs(home)[CV]), new)
    report = check(home, data)
    assert message in text_of(report.errors)
    assert report.stale == []


def test_section_without_content_supports_nothing(home):
    doc = io.RawDocument("doc_scan_pdf.md", "doc", "scan.pdf", [
        io.Section("page-1", "Page 1", "[unreadable: no extractable text, probably scanned]"),
    ])  # fmt: skip
    hash8 = io.write_raw(home / "raw", doc).content_sha256[:8]
    data = build(home)
    data["education"][0]["source"] = [f"{doc.name}@{hash8}#page-1"]
    assert "no usable content" in text_of(check(home, data).errors)


def test_raw_file_edited_after_the_ingestion(home):
    path = home / "raw" / INFO
    path.write_text(path.read_text().replace("2022", "2024"))
    assert "does not match its own hash" in text_of(check(home, build(home)).errors)


def test_repository_language_is_not_a_skill(home):
    data = build(home)
    rust = copy.deepcopy(data["projects"][0]["tech"][0])
    data["skills"][0]["items"].append(rust)
    assert "skill 'Rust' is only supported by repositories" in text_of(check(home, data).errors)


def test_confidence_rules(home):
    data = build(home)
    del data["skills"][0]["items"][1]["confidence"]
    data["certifications"][0]["confidence"] = "low"
    data["experience"][0]["confidence"] = "low"
    errors = text_of(check(home, data).errors)
    assert "'skills.Terraform' needs 'confidence: low'" in errors
    assert errors.count("cannot have low confidence") == 2


def test_confirming_a_low_confidence_fact(home):
    data = build(home)
    terraform = data["skills"][0]["items"][1]
    del terraform["confidence"]
    terraform["source"].append("user")
    assert "no decision records it" in text_of(check(home, data).blockers)
    decide(data, action="confirm", target="skills", value="Terraform")
    report = check(home, data)
    assert (report.errors, report.blockers) == ([], [])


def test_literal_hints(home):
    data = build(home)
    data["experience"][0]["highlights"][0]["text"] = "Cut latency by 60%."
    data["education"][0]["start"] = "2011"
    data["skills"][0]["items"][0]["name"] = "Oracle"
    del data["education"][0]["original"]
    report = check(home, data)
    warnings = text_of(report.warnings)
    assert report.errors == []
    assert "numbers not in the cited sections: 60" in warnings
    assert "the year of start '2011'" in warnings
    assert "name 'Oracle' is not written like that" in warnings
    assert "degree 'Degree in Computer Engineering' is not written like that" in warnings


# ── Conflicts and decisions ──────────────────────────────────────────────────


def test_open_conflict_blocks_the_acceptance(home):
    data = build(home)
    data["conflicts"][0]["status"] = "open"
    del data["user_decisions"]
    data["experience"][0]["source"].remove("user")
    report = check(home, data)
    assert report.errors == []
    assert "open conflict on 'pagos-backend.start'" in text_of(report.blockers)
    assert profile.accept(home)[1] is None
    assert not (home / profile.PROFILE).exists()


def test_conflict_cannot_be_closed_without_the_user(home):
    data = build(home)
    del data["user_decisions"]
    assert "no decision of the user records it" in text_of(check(home, data).errors)


def test_conflict_proposal_follows_the_source_dates(home):
    data = build(home)
    data["conflicts"][0]["proposed"] = "2020-01"
    assert "'proposed: 2020-03'" in text_of(check(home, data).errors)

    at = refs(home)
    web = f"{demo_raw.WEB}@{at[demo_raw.WEB]}#content"  # has no date
    data["conflicts"][0]["values"][1]["source"] = [web]
    assert "'reason: no-date' and no 'proposed'" in text_of(check(home, data).errors)


def test_reopened_conflict_keeps_the_value_of_the_user(home):
    data = build(home)
    data["conflicts"][0]["status"] = "open"
    data["experience"][0]["start"] = "2020-02"
    decide(data, action="set", target="pagos-backend.start", value="2020-02")
    report = check(home, data)
    assert report.errors == [] and "open conflict" in text_of(report.blockers)
    data["user_decisions"].clear()
    assert "holds none of its values" in text_of(check(home, data).errors)


def test_conflict_needs_two_values(home):
    data = build(home)
    data["conflicts"][0]["values"].pop()
    assert "at least two different values" in text_of(check(home, data).errors)


def test_decisions_must_be_respected(home):
    data = build(home)
    data["experience"][0]["start"] = "2020-01"
    assert "'pagos-backend.start' must be '2020-03'" in text_of(check(home, data).errors)

    decide(data, action="set", target="pagos-backend.start", value="2020-01")
    assert check(home, data).errors == []

    decide(data, action="remove", target="skills", value="PostgreSQL")
    decide(data, action="remove", target="demo-rate-limiter")
    errors = text_of(check(home, data).errors)
    assert "'skills' 'PostgreSQL' must not be there" in errors
    assert "'demo-rate-limiter' must not be there" in errors


def test_replacing_an_item(home):
    data = build(home)
    highlight = data["experience"][0]["highlights"][0]
    decide(
        data, action="set", target="pagos-backend.highlights", value="Better.",
        replaces=highlight["text"],
    )  # fmt: skip
    assert "must be 'Better.'" in text_of(check(home, data).errors)
    highlight.update(text="Better.", source=["user"])
    assert check(home, data).errors == []


@pytest.mark.parametrize(
    "decision, message",
    [
        ({"action": "set", "target": "pagos-backend.start"}, "needs a 'value'"),
        ({"action": "set", "target": "pagos-backend", "value": "x"}, "needs a field"),
        ({"action": "confirm", "target": "skills"}, "needs a 'value'"),
        ({"action": "keep", "target": "skills"}, "'action' must be"),
        ({"action": "confirm", "target": "pagos-backend.salary"}, "invalid target"),
        ({"action": "confirm", "target": "summary", "date": "today"}, "YYYY-MM-DD"),
    ],
)
def test_invalid_decisions(home, decision, message):
    data = build(home)
    decide(data, **decision)
    assert message in text_of(check(home, data).errors)


def test_summary_needs_approval(home):
    data = build(home)
    page = data["education"][0]["source"][0]
    data["summary"] = {"value": "Backend engineer working on payments.", "source": [page]}
    assert "has not approved the summary" in text_of(check(home, data).blockers)
    data["summary"]["source"].append("user")
    decide(data, action="confirm", target="summary")
    assert check(home, data).blockers == []


# ── Rebuilding ───────────────────────────────────────────────────────────────


def test_acceptance(home):
    saved = accepted(home, build(home))
    current = home / profile.PROFILE
    assert current.read_bytes() == saved.read_bytes()
    assert current.stat().st_mode & 0o777 == 0o600
    assert not (home / profile.DRAFT).exists()
    report = profile.validate(home)
    assert report.errors == report.warnings == report.hand_edits == []


def test_stale_references_say_what_happened(home):
    accepted(home, build(home))
    demo_raw.write(home / "raw", changed=True)
    at = refs(home)
    report = profile.validate(home)
    stale = text_of(report.stale)
    assert report.errors == []
    assert f"section changed, read {CV}@{at[CV]}#page-1 again" in stale
    assert f"section moved, now {LINKEDIN}@{at[LINKEDIN]}#positions-2" in stale
    assert f"section unchanged, now {GITHUB}@{at[GITHUB]}#profile" in stale
    assert f"raw/{CV} changed: it is now @{at[CV]}" in text_of(report.warnings)

    save(home, yaml.safe_load((home / profile.PROFILE).read_text()))
    assert "cites an old version" in text_of(profile.validate(home, draft=True).blockers)
    assert profile.accept(home)[1] is None


def test_section_or_file_that_is_gone(home):
    data = build(home)
    source = data["certifications"][0]["source"]
    info = next(d for d in demo_raw.documents() if d.name == INFO)
    info.sections[0].id = "other"
    info.sections[0].text = "Nothing."
    io.write_raw(home / "raw", info)
    assert "section no longer in" in text_of(check(home, data).stale)

    (home / "raw" / INFO).unlink()
    report = check(home, data)
    assert f"raw/{INFO} no longer exists" in text_of(report.stale)

    # The user may keep a fact that the current sources no longer hold.
    source.append("user")
    decide(data, action="confirm", target="secure-coding")
    data["built_from"] = [f for f in data["built_from"] if not f.startswith(INFO)]
    accepted(home, data)


def test_rebuild_cannot_drop_or_rewrite_decisions(home):
    accepted(home, build(home))
    data = build(home)
    data["user_decisions"][0]["note"] = "rewritten"
    assert "must keep every earlier decision" in text_of(check(home, data).errors)
    before = (home / profile.PROFILE).read_bytes()
    assert profile.accept(home)[1] is None
    assert (home / profile.PROFILE).read_bytes() == before
    assert (home / profile.DRAFT).exists()


def test_rebuild_cannot_lose_hand_edits(home):
    accepted(home, build(home))
    edited = build(home)
    edited["education"][0]["end"] = "2017"
    edited["skills"][0]["items"].pop(0)
    save(home, edited, profile.PROFILE)
    assert profile.validate(home).hand_edits == [
        "changed ejemplo-degree.end: '2016' -> '2017'",
        "removed skills: 'PostgreSQL'",
    ]

    errors = text_of(check(home, build(home)).errors)
    assert "hand edit lost: ejemplo-degree.end: '2017'" in errors
    assert "hand edit lost: skills: 'PostgreSQL' had been removed" in errors

    # Kept, and recorded as decisions.
    data = copy.deepcopy(edited)
    data["education"][0]["source"].append("user")
    decide(data, action="set", target="ejemplo-degree.end", value="2017")
    decide(data, action="remove", target="skills", value="PostgreSQL")
    assert check(home, data).errors == []

    # Or replaced by a later decision.
    data["education"][0]["end"] = "2018"
    data["user_decisions"][1]["value"] = "2018"
    accepted(home, data)
    history = sorted((home / profile.HISTORY).iterdir())
    assert len(history) == 3  # first version, hand-edited one, and this one
    assert yaml.safe_load(history[1].read_text()) == edited


def test_changes_are_listed(home):
    accepted(home, build(home))
    data = build(home)
    data["education"][0]["institution"] = "Universidad Ejemplo 2"
    del data["projects"]
    changes = check(home, data).changes
    assert (
        "changed ejemplo-degree.institution: 'Universidad Ejemplo' -> 'Universidad Ejemplo 2'"
        in changes
    )
    assert "removed demo-rate-limiter: 'projects'" in changes


# ── Command line ─────────────────────────────────────────────────────────────


def test_cli(home, capsys):
    command = ["--candidate", "demo"]
    assert cv.main(["profile-validate", "--candidate", "../x"]) == 2
    assert cv.main(["profile-validate", *command]) == 1
    assert cv.main(["profile-accept", *command]) == 1
    data = build(home)
    data["experience"][0]["start"] = "2020-3"
    save(home, data)
    capsys.readouterr()
    assert cv.main(["profile-validate", *command, "--draft"]) == 1
    assert "profile.draft.yaml:" in (err := capsys.readouterr().err) and "invalid start" in err
    assert cv.main(["profile-accept", *command]) == 1
    assert "was not changed" in capsys.readouterr().err
    save(home, build(home))
    assert cv.main(["profile-validate", *command, "--draft"]) == 0
    assert cv.main(["profile-accept", *command]) == 0
    assert cv.main(["profile-validate", *command]) == 0


# ── raw/ helpers ─────────────────────────────────────────────────────────────


def test_sections_survive_the_round_trip(tmp_path):
    sections = [io.Section("a", "A", "one\n## x\n<!-- section: fake -->"), io.Section("b", "B", "")]
    result = io.write_raw(tmp_path, io.RawDocument("x.md", "web", "o", sections))
    a, b = io.split_sections(io.read_raw(result.path)[1])
    assert (a.id, a.title, a.text) == ("a", "A", "one\n## x\n<!-- escaped section: fake -->")
    assert (b.id, b.text) == ("b", "[not provided]")
