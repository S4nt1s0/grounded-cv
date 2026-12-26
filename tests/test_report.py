"""Action plan, its calculations and report.pdf, with a fictitious profile and offer."""
import copy

import pdfplumber
import pytest
import yaml

import cv
from scripts import action_plan, ats_check, fit_score, report
from scripts.lib import io
from tests.test_fit_score import DEGREE, PERMIT, POSTGRES, YEARS, app, req  # noqa: F401

RUST = req("Rust", status="missing")
SHORT_YEARS = {**YEARS, "quote": "5+ years", "min_years": 40, "status": "missing"}

PLAN = {
    "schema_version": 1,
    "created_on": "2026-12-26",
    "hours_per_week": 10,
    "actions": [
        {
            "id": "learn-rust", "title": "Build a small tool in Rust", "closes": ["rust", "Kafka"],
            "term": "short", "why": "It is a must-have.", "done_when": "The tool is published.",
            "profile_fact": "A project in Rust.", "becomes": "met",
        },
        {
            "id": "talk", "title": "Give a talk", "closes": ["Kafka"], "term": "medium",
            "why": "It shows it.", "done_when": "It was given.", "profile_fact": "A talk.",
        },
    ],
    "resources": [
        {
            "id": "book", "name": "Free book", "provider": "Example", "url": "https://a.example/b",
            "covers": "The language.", "price": 0, "checked_on": "2026-12-26",
        },
        {
            "id": "course", "name": "Paid course", "provider": "Example",
            "url": "https://a.example/c", "covers": "Everything.", "price": "49.50",
            "currency": "EUR", "checked_on": "2026-12-26",
        },
        {
            "id": "lab", "name": "Lab", "provider": "Example", "url": "https://a.example/d",
            "covers": "Practice.", "price_note": "Price not shown",
        },
    ],
    "plans": {
        "free": {
            "summary": "With the book.",
            "schedule": [
                {"weeks": "1-3", "tasks": [
                    {"action": "learn-rust", "hours": 30, "do": "Read it.", "resources": ["book"]},
                ]},
                {"weeks": "4", "tasks": [{"action": "talk", "hours": 2.5, "do": "Prepare it."}]},
            ],
        },
        "optimal": {
            "summary": "With the course.",
            "schedule": [
                {"weeks": "1", "tasks": [
                    {"action": "learn-rust", "hours": 8, "do": "Do it.",
                     "resources": ["course", "lab"]},
                ]},
            ],
        },
    },
    "research": [
        {"topic": "company", "finding": "It makes <b>payments</b>.", "url": "https://a.example/",
         "checked_on": "2026-12-26"},
    ],
}  # fmt: skip


@pytest.fixture
def ready(app):  # noqa: F811
    """An application with a gap and its report. Returns a function that checks a plan."""
    offer = app(POSTGRES, RUST, DEGREE, PERMIT, keywords=["Kafka"]).offer
    (app.directory / fit_score.REPORT).write_text(
        f"# Fit report: X\n\n{fit_score.START}\n{fit_score.END}\n\n## Why\nBecause.\n\n"
        "## Strengths\n- One <script>alert(1)</script> ![x](https://a.example/x.png)\n\n"
        "## Gaps\n### Real gaps\n1. Rust [bad](file:///etc/passwd)\n\n## Unexpected\nKept.\n",
        encoding="utf-8",
    )

    def run(change=None, offer=offer):
        data = copy.deepcopy(PLAN)
        data["offer"], data["profile"] = offer.data["offer"], offer.data["profile"]
        if change:
            change(data)
        text = yaml.safe_dump(data, sort_keys=False)
        (app.directory / action_plan.PLAN).write_text(text, encoding="utf-8")
        return action_plan.run(app.directory, offer)

    run.app = app
    return run


def pdf_text(path):
    with pdfplumber.open(path) as pdf:
        return " ".join(" ".join(page.extract_text() for page in pdf.pages).split())


def test_an_estimated_price_counts_and_is_labelled(ready):
    def estimate(data):
        data["resources"][1].pop("checked_on")
        data["resources"][1]["price_note"] = "Seen in a search result"

    result = ready(estimate)
    assert not result.errors
    assert result.plan.tracks["optimal"].cost == (
        "at least 49.50 EUR; estimated price for Paid course; no price for Lab"
    )


def test_costs_hours_and_hypothetical_score(ready):
    result = ready()
    assert not result.errors
    free, optimal = result.plan.tracks["free"], result.plan.tracks["optimal"]
    assert (str(free.hours), free.cost) == ("32.5", "0")
    assert optimal.cost == "at least 49.50 EUR; no price for Lab"
    # Rust is missing: PostgreSQL and the degree are met, and the cap is 6.5.
    assert report.points(free.effect.short) == "10.0"
    assert free.effect.short.cap is None


def test_only_planned_actions_count(ready):
    def later(data):
        data["actions"][0]["term"] = "medium"
        data["actions"][1]["term"] = "medium"

    effect = ready(later).plan.tracks["optimal"].effect
    assert float(effect.short.value) <= 6.5 and report.points(effect.full) == "10.0"


def action(**changes):
    return lambda data: data["actions"][0].update(changes)


def resource(**changes):
    return lambda data: data["resources"][0].update(changes)


def block(**changes):
    return lambda data: data["plans"]["free"]["schedule"][0].update(changes)


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        (action(closes=["postgresql"]), "already met"),
        (action(closes=["Cobol"]), "not a requirement id nor a keyword"),
        (action(closes=["Kafka"], becomes="met"), "needs the id of a requirement"),
        (action(closes=["work-permit", "rust"]), "is a condition"),
        (action(becomes="missing"), "'becomes' must be partial or met"),
        (action(closes=["Kafka"]), "the gap 'rust' has no action"),
        (action(term="someday"), "'term' must be"),
        (action(advice="x"), "unknown key 'advice'"),
        (action(id="talk"), "repeated id"),
        (resource(url="http://a.example"), "invalid URL"),
        (resource(price=5, currency="EUR"), "cannot be in the free plan"),
        (resource(price=5), "needs its 'currency'"),
        (lambda d: d["resources"][0].pop("checked_on"), "a free resource needs 'checked_on'"),
        (lambda d: d["resources"][1].pop("checked_on"), "is an estimate: say its origin"),
        (lambda d: d["resources"][2].pop("price_note"), "say why in 'price_note'"),
        (lambda d: d["resources"][0].pop("price"), "cannot be in the free plan"),
        (block(weeks="1-4"), "it must end by week 3"),
        (block(weeks="1-2"), "30 hours, and there are 20"),
        (block(weeks="3-1"), "must go forward"),
        (block(weeks="soon"), "'weeks' must be"),
        (lambda d: d["plans"]["free"]["schedule"][1].update(weeks="3"), "without overlaps"),
        (lambda d: d["plans"]["free"]["schedule"][1].update(weeks="27"), "must end by week 26"),
        (lambda d: d["plans"].pop("optimal"), "missing required key 'optimal'"),
        (lambda d: d["plans"]["free"]["schedule"].pop(), "'talk' is not in any calendar"),
        (lambda d: d.update(closing_date="2027-01-08"), "it must end by week 2"),
        (lambda d: d.update(hours_per_week=0), "from 1 to 60"),
        (lambda d: d.update(offer="offer.md@00000000"), "make the plan again"),
        (lambda d: d["actions"].extend(
            {**copy.deepcopy(d["actions"][0]), "id": f"more-{i}"} for i in range(5)
        ), "6 actions of short term: 5 at most"),
        (lambda d: d.update(limits=[{"requirement": "postgresql", "reason": "x",
                                     "compensate": "y"}]), "not a requirement with a gap"),
    ],
)  # fmt: skip
def test_invalid_plans(ready, change, expected):
    assert expected in " | ".join(p.message for p in ready(change).errors)


def test_years_and_experience_cannot_be_trained(ready):
    sector = req("Backend development", "experience", status="missing")
    offer = ready.app(POSTGRES, RUST, {**SHORT_YEARS, "id": "years", "name": "Years"}, sector).offer
    ids = {r.id for r in offer.requirements}
    assert ids == {"postgresql", "rust", "years", "backend-development"}
    errors = ready(action(closes=["rust", "years", "backend-development"]), offer).errors
    text = " | ".join(p.message for p in errors)
    assert "asks for years" in text and "partial at most" in text


def test_report_joins_everything(ready, capsys):
    ready()
    assert cv.main(["report-pdf", "--application", "acme"]) == 0
    output = capsys.readouterr()
    assert "free plan: 32.5 hours, cost 0" in output.out
    assert "no ATS review yet" in output.err
    text = pdf_text(ready.app.directory.parent / report.OUTPUT)
    order = ["Because.", "Action plan", "Free plan: calendar", "Weeks 1-3", "Strengths", "external",
             "Unexpected"]  # fmt: skip
    assert [text.index(part) for part in order] == sorted(text.index(part) for part in order)
    assert "Not verified" in text and "49.50 EUR" in text
    # Nothing of the reports is run, loaded or linked.
    assert "<script>alert(1)</script>" in text and "<b>payments</b>" in text
    with pdfplumber.open(ready.app.directory.parent / report.OUTPUT) as pdf:
        links = {link["uri"] for page in pdf.pages for link in page.hyperlinks}
        assert not any(page.images for page in pdf.pages)
    assert links and all(link.startswith("https://a.example/") for link in links)


def test_report_without_plan_or_with_a_wrong_one(ready, capsys):
    output = ready.app.directory.parent / report.OUTPUT
    assert cv.main(["report-pdf", "--application", "acme"]) == 0
    assert "no action plan yet" in capsys.readouterr().err
    output.unlink()
    ready(action(closes=["postgresql"]))
    assert cv.main(["report-pdf", "--application", "acme"]) == 1
    assert "action_plan.yaml:" in capsys.readouterr().err and not output.exists()
    (ready.app.directory / fit_score.REPORT).unlink()
    assert cv.main(["report-pdf", "--application", "acme"]) == 1
    assert cv.main(["report-pdf", "--application", "../x"]) == 2


def test_sections_of_a_report():
    text = f"# T\n\n{ats_check.START}\n| a |\n{ats_check.END}\n## One\nx\n```\n## no\n```\n### Sub\n"
    title, sections = report.split(text)
    assert title == "T" and sections[""] == "| a |"
    assert sections["One"] == "x\n```\n## no\n```\n### Sub"


def test_hours_in_the_configuration(tmp_path):
    path = tmp_path / "config.yaml"
    assert io.load_config(path)["hours_per_week"] is None
    path.write_text("hours_per_week: 6\n")
    assert io.load_config(path)["hours_per_week"] == 6
    path.write_text("hours_per_week: many\n")
    with pytest.raises(io.ConfigError, match="hours_per_week"):
        io.load_config(path)


def test_schema_lists_every_accepted_key():
    path = cv.Path(cv.__file__).parent / "schema/action_plan.schema.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    m = action_plan
    assert set(data) == {*m.TOP_REQUIRED, *m.TOP_OPTIONAL}
    assert set(data["actions"][0]) == {*m.ACTION_REQUIRED, *m.ACTION_OPTIONAL}
    assert set(data["resources"][0]) == {*m.RESOURCE_REQUIRED, *m.RESOURCE_OPTIONAL}
    assert set(data["limits"][0]) == set(m.LIMIT_KEYS)
    assert set(data["research"][0]) == set(m.RESEARCH_KEYS)
    for name in (m.FREE, m.OPTIMAL):
        assert set(data["plans"][name]) == set(m.PLAN_KEYS)
        block = data["plans"][name]["schedule"][0]
        assert set(block) == set(m.BLOCK_KEYS)
        assert set(block["tasks"][0]) == {*m.TASK_REQUIRED, *m.TASK_OPTIONAL}
