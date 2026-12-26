"""Join the reports of an application in report.pdf, with its action plan first.

fit_report.md and ats_report.md are included as they are, only in another order. What is left out
because another section already says it is in REPEATED; anything unexpected goes at the end, so that
nothing disappears without notice.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import jinja2
from markdown_it import MarkdownIt
from markupsafe import Markup

from scripts import action_plan, ats_check, fit_score, render_pdf
from scripts.lib import io
from scripts.lib.mdparse import Problem

OUTPUT = "report.pdf"
INTRO = ""  # key of what comes before the first section
REPEATED = {"ats": ("Not in the profile",)}  # the gaps of the fit report

# Title in the PDF -> sections of each report, in order. The action plan and the research go between.
BEFORE_PLAN = {"Result": [("fit", INTRO), ("fit", "Why")]}
AFTER_PLAN = {"Strengths and gaps": [("fit", "Strengths"), ("fit", "Gaps")]}
AFTER_RESEARCH = {
    "The role": [("fit", "The role")],
    "The two versions of the CV": [
        ("ats", "Verdict"), ("ats", INTRO), ("ats", "Requirements in each version"),
        ("ats", "Changes"),
    ],
    "Interview preparation": [("fit", "Interview preparation")],
    "Notes": [("fit", "Notes"), ("ats", "Notes")],
}  # fmt: skip


class ReportError(Exception):
    """The report cannot be generated, with a message meant for the user."""


@dataclass
class Result:
    errors: list[Problem] = field(default_factory=list)  # of action_plan.yaml
    warnings: list[str] = field(default_factory=list)
    plan: action_plan.ActionPlan | None = None
    score: fit_score.Score | None = None
    path: Path | None = None
    pages: int = 0


def _markdown() -> MarkdownIt:
    md = MarkdownIt("commonmark", {"html": False}).enable("table").disable("image")
    md.validateLink = lambda url: url.startswith("https://")
    return md


def split(text: str) -> tuple[str, dict[str, str]]:
    """Returns the title and the '## ' sections of a report. Its markers are removed."""
    for marker in (fit_score.START, fit_score.END, ats_check.START, ats_check.END):
        text = text.replace(marker, "")
    title, name, fence, sections = "", INTRO, False, {INTRO: ""}
    for line in text.split("\n"):
        if line.lstrip().startswith("```"):
            fence = not fence
        if not fence and not title and line.startswith("# "):
            title = line[2:].strip()
        elif not fence and line.startswith("## "):
            name = line[3:].strip()
            sections.setdefault(name, "")
        else:
            sections[name] += line + "\n"
    return title, {key: value.strip() for key, value in sections.items() if value.strip()}


def _compose(parts: dict, sources: dict[str, dict[str, str]]) -> list[dict]:
    """Take each section out of `sources` and convert it to HTML."""
    md, found = _markdown(), []
    for title, wanted in parts.items():
        pieces = []
        for source, name in wanted:
            text = sources.get(source, {}).pop(name, None)
            if text is None:
                continue
            # A second section under the same title keeps its own.
            label = name if len(wanted) > 1 and name not in (INTRO, title) else ""
            pieces.append({"label": label, "html": Markup(md.render(text))})
        if pieces:
            found.append({"title": title, "pieces": pieces})
    return found


def build_html(
    offer: fit_score.Offer,
    score: fit_score.Score,
    plan: action_plan.ActionPlan | None,
    sources: dict[str, dict[str, str]],
    warnings: list[str],
) -> str:
    sources = {name: dict(sections) for name, sections in sources.items()}
    for name, repeated in REPEATED.items():
        for section in repeated:
            sources.get(name, {}).pop(section, None)
    before = _compose(BEFORE_PLAN, sources)
    after = _compose(AFTER_PLAN, sources)
    last = _compose(AFTER_RESEARCH, sources)
    other = {name: [(source, name)] for source, left in sources.items() for name in left if name}
    last += _compose(other, sources)

    names = {req.id: req.name for req in offer.requirements}
    environment = jinja2.Environment(
        loader=jinja2.FileSystemLoader(render_pdf.TEMPLATES),
        autoescape=True,
        undefined=jinja2.StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    css = (render_pdf.TEMPLATES / "report.css").read_text(encoding="utf-8")
    return environment.get_template("report.html").render(
        css=Markup(css),
        role=offer.data["role"],
        company=offer.data.get("company"),
        offer=offer.data,
        score=score,
        plan=plan,
        short_weeks=action_plan.short_weeks(plan) if plan else None,
        names=names,
        warnings=warnings,
        before=before,
        after=after,
        last=last,
        points=points,
    )


def points(score: fit_score.Score) -> str:
    return "no score" if score.value is None else f"{float(score.value):.1f}"


def run(directory: Path, root: Path) -> Result:
    """Check everything again, so that the PDF never mixes versions, and write report.pdf."""
    report = directory / fit_score.REPORT
    if not report.is_file():
        raise ReportError(f"{report.name} does not exist; the cv-analyze skill writes it")
    checked = fit_score.run(directory, root)
    if checked.errors:
        raise ReportError(f"{fit_score.ASSESSMENT} is not valid; run fit-score to see why")
    result = Result(score=checked.score, warnings=list(checked.notes))
    sources = {"fit": split(report.read_text(encoding="utf-8"))[1]}

    if (directory / ats_check.REPORT).is_file():
        ats_check.run(directory, root)
        sources["ats"] = split((directory / ats_check.REPORT).read_text(encoding="utf-8"))[1]
    else:
        result.warnings.append("There is no ATS review yet: that section is left out.")
    if (directory / action_plan.PLAN).is_file():
        planned = action_plan.run(directory, checked.offer)
        if planned.errors:
            result.errors = planned.errors
            return result
        result.plan = planned.plan
    else:
        result.warnings.append("There is no action plan yet: that section is left out.")

    html = build_html(checked.offer, checked.score, result.plan, sources, result.warnings)
    data, result.pages = render_pdf.html_to_pdf(html)
    result.path = directory.parent / OUTPUT
    io.write_atomic(result.path, data)
    return result
