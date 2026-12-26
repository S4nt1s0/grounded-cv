"""Validate applications/<id>/work/offer.yaml and calculate the fit score from it.

The cv-analyze skill reads the offer and assesses each requirement; the shape of the file is in
schema/offer.schema.yaml. This module checks what can be checked without judgement (quotes, cited
facts, years of experience, repeated requirements) and is the only place where the score exists.
It cannot tell whether a fact really meets a requirement.

The score depends only on offer.yaml, offer.md and profile.yaml: never on today's date.
"""
from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date
from fractions import Fraction
from pathlib import Path

import yaml

from scripts.ingest_offer import OFFER
from scripts.lib import io, profile
from scripts.lib.mdparse import Problem

ASSESSMENT, REPORT = "offer.yaml", "fit_report.md"
START, END = "<!-- score:start -->", "<!-- score:end -->"

# ── Rubric ───────────────────────────────────────────────────────────────────

WEIGHTS = {"skills": 40, "experience": 35, "education": 10, "languages": 10, "conditions": 5}
PRIORITY = {"must": 3, "nice": 1}
CREDIT = {
    "met": Fraction(1),
    "partial": Fraction(1, 2),
    "missing": Fraction(0),
    "unknown": Fraction(0),
}
LOW_FACTOR = Fraction(1, 2)  # when a cited fact has low confidence
CAPS = {1: Fraction(13, 2), 2: Fraction(5), 3: Fraction(7, 2)}  # missing must-haves -> maximum
YEARS_CAP = CAPS[1]  # too few years never lower the maximum further than this
PARTIAL_YEARS = Fraction(1, 2)  # share of the requested years from which they count as partial
MIN_REQUIREMENTS = 3
MIN_SCORE = Fraction(1)
APPLY, RESERVATIONS, SKIP = "apply", "apply with reservations", "skip"
BANDS = ((Fraction(15, 2), APPLY), (Fraction(5), RESERVATIONS))  # below the last one: skip

# ── Format ───────────────────────────────────────────────────────────────────

TOP_REQUIRED = ("schema_version", "candidate", "assessed_on", "offer", "profile", "role", "lang")
TOP_TEXT = ("company", "sector", "seniority", "location", "remote", "salary")
TOP_LISTS = ("responsibilities", "keywords")
TOP_OPTIONAL = (
    *TOP_TEXT, *TOP_LISTS, "requirements", "relocation", "not_scored", "injections",
)  # fmt: skip
REQ_REQUIRED = ("id", "name", "quote", "category", "priority", "status", "reason")
REQ_OPTIONAL = (
    "priority_basis", "evidence", "may_have", "min_years", "direct", "related", "kind", "provided",
)  # fmt: skip
RELOCATION_KEYS = ("place", "answer", "date")
NOT_SCORED_KEYS = ("trait", "quote")
INJECTION_KEYS = ("quote", "note")
CHOICES = {
    "category": tuple(WEIGHTS),
    "priority": tuple(PRIORITY),
    "status": tuple(CREDIT),
    "priority_basis": ("stated", "assumed"),
    "kind": ("permit", "relocation", "other"),
    "provided": ("true",),
    "remote": ("on-site", "hybrid", "remote"),
    "answer": ("yes", "no"),
}
MAX_QUOTE = 300

_REQ_ID_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_YEARS_RE = re.compile(r"[0-9]{1,2}(?:\.[0-9])?")
_LANG_RE = re.compile(r"[a-z]{2}")
_TRAIT_RE = re.compile(
    r"\b(age|gender|sex|nationality|photo|photograph|marital status|religion|ethnicity"
    r"|pregnancy|disability)\b",
    re.IGNORECASE,
)


@dataclass
class Requirement:
    line: int
    data: dict[str, str]
    evidence: list[str] = field(default_factory=list)
    direct: list[str] = field(default_factory=list)
    related: list[str] = field(default_factory=list)
    low: bool = False
    years: Years | None = None

    def __getattr__(self, name: str) -> str | None:  # id, name, quote, category...
        if name in REQ_REQUIRED + REQ_OPTIONAL:
            return self.data.get(name)
        raise AttributeError(name)

    @property
    def is_permit(self) -> bool:
        """Permits are reported, never scored: see the warnings of the report."""
        return self.kind == "permit"


@dataclass
class Offer:
    data: dict[str, str] = field(default_factory=dict)
    lists: dict[str, list[tuple[str, int]]] = field(default_factory=dict)
    requirements: list[Requirement] = field(default_factory=list)
    relocation: dict[str, str] | None = None
    quotes: list[tuple[str, int]] = field(default_factory=list)  # every text to find in the offer


class FitError(Exception):
    """The fit cannot be calculated, with a message meant for the user."""


class _Reader(profile.YamlReader):
    def run(self) -> Offer:
        offer = Offer()
        root = self.root()
        if root is None:
            return offer
        top = self._mapping(root, TOP_REQUIRED, TOP_OPTIONAL)
        for key in TOP_REQUIRED + TOP_TEXT:
            if key in top and (value := self._value(key, top[key])):
                offer.data[key] = value
        if offer.data.get("schema_version", "1") != "1":
            self.error(self._line(top["schema_version"]), "'schema_version' must be 1")
        if "lang" in offer.data and not _LANG_RE.fullmatch(offer.data["lang"]):
            self.error(self._line(top["lang"]), "'lang' must be a two-letter code, e.g. en")
        if "assessed_on" in offer.data:
            self._day("assessed_on", top["assessed_on"])
        for key in TOP_LISTS:
            offer.lists[key] = self._texts(key, top.get(key))
        offer.quotes += offer.lists["keywords"]
        for node in self._list("requirements", top.get("requirements")):
            if requirement := self._requirement(node):
                offer.requirements.append(requirement)
                if requirement.quote:
                    offer.quotes.append((requirement.quote, requirement.line))
        if "relocation" in top:
            nodes = self._mapping(top["relocation"], RELOCATION_KEYS)
            offer.relocation = {k: v for k, n in nodes.items() if (v := self._value(k, n))}
            if "date" in offer.relocation:
                self._day("date", nodes["date"])
        for section, keys in (("not_scored", NOT_SCORED_KEYS), ("injections", INJECTION_KEYS)):
            for node in self._list(section, top.get(section)):
                nodes = self._mapping(node, keys)
                values = {k: self._value(k, n) for k, n in nodes.items()}
                if values.get("quote"):
                    offer.quotes.append((values["quote"], self._line(node)))
        return offer

    def _value(self, key: str, node: yaml.Node) -> str | None:
        value = self._scalar(key, node)
        if value and key in CHOICES and value not in CHOICES[key]:
            self.error(self._line(node), f"'{key}' must be {' or '.join(CHOICES[key])}")
            return None
        if value and key == "quote" and len(value) > MAX_QUOTE:
            self.error(self._line(node), f"the quote is longer than {MAX_QUOTE} characters")
            return None
        return value

    def _day(self, key: str, node: yaml.Node) -> None:
        try:
            if len(node.value) != 10:
                raise ValueError
            date.fromisoformat(node.value)
        except ValueError:
            self.error(self._line(node), f"'{key}' must be YYYY-MM-DD")

    def _texts(self, key: str, node: yaml.Node | None) -> list[tuple[str, int]]:
        found: list[tuple[str, int]] = []
        for item in self._list(key, node):
            value = self._scalar(key, item)
            if value and any(value == other for other, _ in found):
                self.error(self._line(item), f"repeated in '{key}': {value!r}")
            elif value:
                found.append((value, self._line(item)))
        return found

    def _requirement(self, node: yaml.Node) -> Requirement | None:
        nodes = self._mapping(node, REQ_REQUIRED, REQ_OPTIONAL)
        if not nodes:
            return None
        found = Requirement(self._line(node), {})
        for key, value_node in nodes.items():
            if key in ("evidence", "direct", "related"):
                setattr(found, key, [value for value, _ in self._texts(key, value_node)])
            elif value := self._value(key, value_node):
                found.data[key] = value
        if found.id and not _REQ_ID_RE.fullmatch(found.id):
            self.error(found.line, f"invalid id '{found.id}': use a-z, 0-9 and '-'")
        if found.min_years and (
            not _YEARS_RE.fullmatch(found.min_years) or not Fraction(found.min_years)
        ):
            self.error(found.line, "'min_years' must be a number of years, e.g. 3 or 2.5")
            del found.data["min_years"]
        return found


# ── Years of experience ──────────────────────────────────────────────────────


@dataclass
class Years:
    """Months of experience, as a range because some dates may be incomplete."""

    need: Fraction
    direct_low: int
    direct_high: float  # math.inf if a start date is missing
    total_low: int
    total_high: float

    @property
    def status(self) -> str:
        if self.direct_low >= self.need:
            return "met"
        if self.direct_high >= self.need:
            return "unknown"
        if self.total_low >= self.need * PARTIAL_YEARS:
            return "partial"
        return "unknown" if self.total_high >= self.need * PARTIAL_YEARS else "missing"

    def text(self) -> str:
        def years(low: int, high: float) -> str:
            shown = "?" if high == math.inf else f"{high / 12:.1f}"
            return f"{low / 12:.1f}" if low == high else f"{low / 12:.1f} to {shown}"

        found = f"{years(self.direct_low, self.direct_high)} years"
        if (self.total_low, self.total_high) != (self.direct_low, self.direct_high):
            found += f" ({years(self.total_low, self.total_high)} with related jobs)"
        return f"{found} of {float(self.need / 12):g}"


def _month(value: str, last: bool) -> int:
    """Month number of a date. A year alone is its first or its last month."""
    year, _, month = value.partition("-")
    return int(year) * 12 + (int(month) - 1 if month else 11 if last else 0)


def covered_months(jobs: list[dict[str, str]], today: str) -> tuple[int, float]:
    """(minimum, maximum) months covered by the jobs. Overlapping months are counted once.

    The end month is not counted: 2020-03 to 2023-03 is 36 months. 'present' is `today`.
    """
    now = _month(today[:7], False)

    def union(spans: list[tuple[int, int]]) -> int:
        total, reached = 0, -1
        for start, end in sorted(spans):
            start, end = max(start, reached), min(end, now)
            if end > start:
                total += end - start
                reached = end
        return total

    low, high, unbounded = [], [], False
    for job in jobs:
        start, end = job.get("start"), job.get("end")
        first = now if end == "present" else _month(end, False) if end else None
        latest = now if end == "present" or not end else _month(end, True)
        if start:
            high.append((_month(start, False), latest))
            if first is not None:
                low.append((_month(start, True), first))
        else:
            unbounded = True
    return union(low), math.inf if unbounded else union(high)


# ── Checks ───────────────────────────────────────────────────────────────────


def _fold(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).split())


def repository_only(fact: profile.Fact) -> bool:
    """Whether a fact is only known from repositories: evidence of use, not of expertise."""
    return bool(fact.source) and all(re.match(r"github\.md@\w+#repo-", s) for s in fact.source)


def citable(fact: profile.Fact) -> bool:
    """Headline and summary only repeat other facts; contact data says nothing about the fit."""
    return fact.kind not in ("contact", "headline", "summary") or fact.key == "contact.location"


def _check_evidence(
    req: Requirement, offer: Offer, facts: dict[str, profile.Fact], today: str
) -> list[str]:
    """Check one requirement against the profile. Also sets its `low` and `years`."""
    errors = []
    cited = []
    for key in dict.fromkeys(req.evidence + req.direct + req.related):
        fact = facts.get(key)
        if fact is None:
            errors.append(f"'{key}' is not a fact of the profile; see profile-facts")
        elif not citable(fact):
            errors.append(f"'{key}' cannot be evidence: cite the fact behind it")
        elif key == "contact.location" and req.kind != "relocation":
            errors.append("'contact.location' is only evidence for a relocation requirement")
        else:
            cited.append(fact)
            if key in req.direct + req.related and fact.kind != "experience":
                errors.append(f"'{key}' is not a job: 'direct' and 'related' take experience ids")
    req.low = any(fact.low for fact in cited)
    if both := set(req.direct) & set(req.related):
        errors.append(f"'{sorted(both)[0]}' is both in 'direct' and in 'related'")

    # Conditions
    if (req.category == "conditions") != (req.kind is not None):
        errors.append("'kind' is required in the category conditions, and only there")
    if req.provided and not req.is_permit:
        errors.append("'provided' is only for permits that the offer gives or sponsors")
    if req.is_permit and req.status not in ("met", "unknown"):
        errors.append("a permit is 'met', with its evidence, or 'unknown'")
    answered = req.kind == "relocation" and not req.evidence and offer.relocation is not None
    if req.kind == "relocation" and not req.evidence:
        answer = (offer.relocation or {}).get("answer")
        expected = {"yes": "met", "no": "missing", None: "unknown"}[answer]
        if req.status != expected:
            errors.append(f"with this answer about relocation the status is '{expected}'")

    # Evidence
    supported = req.status in ("met", "partial")
    if supported and not (req.evidence or req.direct or req.related or answered):
        errors.append(f"'{req.status}' needs at least one fact of the profile in 'evidence'")
    if req.status == "missing" and req.evidence:
        errors.append("a missing requirement has no 'evidence'; if it helps, it is 'partial'")
    if supported and req.may_have:
        errors.append("'may_have' is only for missing or unknown requirements")
    if req.status == "met" and req.category in ("skills", "experience"):
        if cited and all(repository_only(fact) for fact in cited):
            errors.append("only repositories support it: that is evidence of use, so 'partial'")

    # Years
    if req.min_years is None:
        if req.direct or req.related:
            errors.append("'direct' and 'related' need 'min_years'")
    elif req.category not in ("skills", "experience"):
        errors.append("'min_years' is only for skills and experience")
    elif not errors:
        direct = [facts[key].fields for key in req.direct]
        both = direct + [facts[key].fields for key in req.related]
        req.years = Years(
            Fraction(req.min_years) * 12,
            *covered_months(direct, today),
            *covered_months(both, today),
        )
        if req.status != req.years.status:
            errors.append(
                f"the cited jobs add up to {req.years.text()}: the status is '{req.years.status}'"
            )
    return errors


def _check(
    offer: Offer, text: str, found: profile.Profile
) -> tuple[list[Problem], list[Problem]]:
    errors, warnings = [], []
    offer_text = _fold(text)
    for quote, line in offer.quotes:
        if not re.search(rf"(?<!\w){re.escape(_fold(quote))}(?!\w)", offer_text):
            errors.append(Problem(line, f"not in {OFFER} as written: {quote!r}"))

    facts = {fact.key: fact for fact in found.facts}
    names: dict[str, Requirement] = {}
    ids = set()
    for req in offer.requirements:
        if req.id in ids:
            errors.append(Problem(req.line, f"repeated id '{req.id}'"))
        ids.add(req.id)
        name = (req.name or "").casefold()
        if name in names:
            errors.append(Problem(req.line, f"repeated requirement '{req.name}'"))
        elif name:
            for other in names:
                short, long = sorted((name, other), key=len)
                if re.search(rf"(?<!\w){re.escape(short)}(?!\w)", long):
                    warnings.append(
                        Problem(req.line, f"'{name}' and '{other}' may be the same requirement")
                    )
            names[name] = req
        if _TRAIT_RE.search(req.name or "") and not req.is_permit:
            warnings.append(
                Problem(req.line, f"'{req.name}': personal traits go in 'not_scored'")
            )
        for message in _check_evidence(req, offer, facts, offer.data["assessed_on"]):
            errors.append(Problem(req.line, f"{req.id}: {message}"))

    moves = [req for req in offer.requirements if req.kind == "relocation"]
    if len(moves) > 1:
        errors.append(Problem(moves[1].line, "there can only be one relocation requirement"))
    if offer.relocation is not None and not any(not req.evidence for req in moves):
        errors.append(Problem(1, "'relocation' has an answer, but no requirement needs it"))
    return errors, warnings


# ── Score ────────────────────────────────────────────────────────────────────


@dataclass
class Category:
    name: str
    points: Fraction  # out of `maximum`
    maximum: Fraction  # the maxima add up to 10
    musts: int
    nices: int


@dataclass
class Score:
    value: Fraction | None  # None: too few requirements
    uncapped: Fraction | None = None
    potential: Fraction | None = None  # if everything unknown were met
    cap: Fraction | None = None
    recommendation: str | None = None
    categories: list[Category] = field(default_factory=list)


def _round(value: Fraction) -> Fraction:
    """One decimal, halves up."""
    return Fraction(math.floor(value * 10 + Fraction(1, 2)), 10)


def _credit(req: Requirement, optimistic: bool) -> Fraction:
    if optimistic and req.status == "unknown":
        return Fraction(1)
    return CREDIT[req.status] * (LOW_FACTOR if req.low else 1)


def _categories(requirements: list[Requirement], optimistic: bool = False) -> list[Category]:
    rows = []
    for name, weight in WEIGHTS.items():
        group = [req for req in requirements if req.category == name]
        if not group:
            continue
        musts = sum(req.priority == "must" for req in group)
        total = sum(PRIORITY[req.priority] for req in group)
        earned = sum(PRIORITY[req.priority] * _credit(req, optimistic) for req in group)
        share = Fraction(weight) if musts else Fraction(weight, PRIORITY["must"])
        rows.append(Category(name, share * earned / total, share, musts, len(group) - musts))
    scale = Fraction(10) / sum(row.maximum for row in rows)
    for row in rows:
        row.points *= scale
        row.maximum *= scale
    return rows


def score(requirements: list[Requirement]) -> Score:
    """The whole calculation. `requirements` must have been checked."""
    scored = [req for req in requirements if not req.is_permit]
    if len(scored) < MIN_REQUIREMENTS:
        return Score(None)

    missing = [req for req in scored if (req.priority, req.status) == ("must", "missing")]
    others = [req for req in missing if req.min_years is None]
    cap = CAPS[min(len(others), max(CAPS))] if others else YEARS_CAP if missing else None

    def final(rows: list[Category]) -> tuple[Fraction, Fraction]:
        uncapped = max(_round(sum(row.points for row in rows)), MIN_SCORE)
        return uncapped, uncapped if cap is None else min(uncapped, cap)

    rows = _categories(scored)
    uncapped, value = final(rows)
    unknown = [req for req in scored if req.status == "unknown"]
    recommendation = next((name for limit, name in BANDS if value >= limit), SKIP)
    if recommendation == APPLY and any(req.priority == "must" for req in unknown):
        recommendation = RESERVATIONS
    return Score(
        value,
        uncapped,
        final(_categories(scored, optimistic=True))[1] if unknown else None,
        cap,
        recommendation,
        rows,
    )


# ── Report ───────────────────────────────────────────────────────────────────


def cell(text: str | None) -> str:
    """Untrusted text inside a table: it cannot add cells, HTML or a marker."""
    return io.clean_line(text or "").replace("<", "&lt;").replace("|", "\\|")


def render(offer: Offer, result: Score, notes: list[str]) -> str:
    """The part of fit_report.md that belongs to Python."""
    lines = []
    if result.value is None:
        lines += [
            "**No score:** the offer states fewer than "
            f"{MIN_REQUIREMENTS} requirements that can be assessed.",
        ]
    else:
        lines.append(f"**Score: {float(result.value):.1f} / 10. Recommendation: "
                     f"{result.recommendation}.**")  # fmt: skip
    for req in offer.requirements:
        if req.is_permit and req.priority == "must" and not req.provided and req.status != "met":
            lines += [
                "",
                f"> **Warning: required permit.** The offer asks for \"{cell(req.quote)}\" and the "
                "profile does not show it. You may be rejected even if you meet everything else.",
            ]
    if result.value is not None:
        lines += [
            "",
            "This score is an estimate of fit, not the probability of getting an interview.",
            "",
        ]
        if result.cap is not None:
            applied = "" if result.uncapped > result.cap else ", which changes nothing here"
            lines.append(
                f"- Before the limit: {float(result.uncapped):.1f}. Missing must-haves limit it to "
                f"{float(result.cap):.1f}{applied}."
            )
        if result.potential is not None:
            lines.append(f"- If everything unknown were met: {float(result.potential):.1f}.")
        lines += ["", "| Category | Must | Nice | Points |", "|---|---|---|---|"]
        lines += [
            f"| {row.name} | {row.musts} | {row.nices} | "
            f"{float(row.points):.2f} of {float(row.maximum):.2f} |"
            for row in result.categories
        ]
    if offer.requirements:
        lines += [
            "",
            "| Requirement | Priority | Status | Evidence |",
            "|---|---|---|---|",
        ]
    for req in offer.requirements:
        status = "not scored" if req.is_permit else req.status
        if req.provided:
            status += ", the offer provides it"
        elif req.is_permit:
            status += f", {'shown' if req.status == 'met' else 'not shown'} in the profile"
        if req.low:
            status += ", low confidence"
        evidence = [cell(key) for key in dict.fromkeys(req.evidence + req.direct + req.related)]
        if req.years:
            evidence.append(f"{req.years.text()}")
        if req.kind == "relocation" and offer.relocation and not req.evidence:
            evidence.append(f"your answer: {offer.relocation['answer']}")
        priority = f"{req.priority} (assumed)" if req.priority_basis == "assumed" else req.priority
        lines.append(f"| {cell(req.name)} | {priority} | {status} | {'; '.join(evidence) or '-'} |")
    if any(req.years for req in offer.requirements):
        lines += [
            "",
            "Years: months covered by the cited jobs, overlaps counted once, up to "
            f"{offer.data['assessed_on']}. For a technology the whole job counts, so it is a "
            "maximum.",
        ]
    lines += ["", *(f"- Note: {cell(note)}" for note in notes)]
    lines.append(
        f"- Based on {offer.data['offer']} and {offer.data['profile']}, "
        f"assessed on {offer.data['assessed_on']}."
    )
    return "\n".join(lines)


def fill(path: Path, block: str, start: str, end: str) -> None:
    """Replace what a report has between its two markers."""
    text = path.read_text(encoding="utf-8")
    if text.count(start) != 1 or text.count(end) != 1 or text.index(start) > text.index(end):
        raise FitError(f"{path.name} needs one '{start}' line followed by one '{end}' line")
    before, rest = text.split(start)
    after = rest.split(end)[1]
    io.write_atomic(path, f"{before}{start}\n{block}\n{end}{after}".encode("utf-8"))


# ── Entry points ─────────────────────────────────────────────────────────────


@dataclass
class Result:
    errors: list[Problem]
    warnings: list[Problem] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)  # about the profile
    offer: Offer | None = None
    score: Score | None = None
    block: str = ""
    report_filled: bool = False


def check_profile(directory: Path) -> list[str]:
    """Raise if the profile is not valid. Returns what the user has to know about it."""
    report = profile.validate(directory)
    if report.errors:
        raise FitError(
            f"the profile is not valid ({len(report.errors)} errors); run profile-validate"
        )
    notes = [f"the profile may be out of date: {p.message}" for p in report.blockers]
    if report.hand_edits:
        notes.append(f"the profile has {len(report.hand_edits)} hand edits not accepted yet")
    return notes


def _read_offer(directory: Path) -> tuple[str, str]:
    """Returns (text of the sections, hash8) of offer.md."""
    path = directory / OFFER
    if not path.is_file():
        raise FitError(f"{OFFER} does not exist; run offer-save first")
    header, body = io.read_raw(path)
    digest = io.sha256(body)
    if header.get("content_sha256") != digest:
        raise FitError(f"{OFFER} was edited after it was saved; run offer-save again")
    sections = io.split_sections(body)
    return "\n".join(f"{s.title}\n{s.text}" for s in sections), digest[:8]


def check(directory: Path, root: Path) -> Result:
    """Check offer.yaml against the current offer and profile, without a score."""
    path = directory / ASSESSMENT
    if not path.is_file():
        raise FitError(f"{ASSESSMENT} does not exist; the cv-analyze skill writes it")
    try:
        reader = _Reader(path.read_bytes().decode("utf-8-sig"))
        text, offer_hash = _read_offer(directory)
    except UnicodeDecodeError:
        raise FitError(f"{ASSESSMENT} or {OFFER} is not valid UTF-8 text") from None
    offer = reader.run()
    if reader.problems:
        return Result(sorted(set(reader.problems)))

    home = io.raw_dir(root, offer.data["candidate"]).parent
    notes = check_profile(home)
    found, profile_hash = profile.load(home)
    errors, warnings = _check(offer, text, found)
    for key, current in (
        ("offer", f"{OFFER}@{offer_hash}"),
        ("profile", f"{profile.PROFILE}@{profile_hash}"),
    ):
        if offer.data[key] != current:
            errors.append(
                Problem(1, f"'{key}' is not the current one ({current}): assess it again")
            )
    return Result(sorted(set(errors)), warnings, notes, offer)


def run(directory: Path, root: Path) -> Result:
    """Check offer.yaml, calculate the score and, if fit_report.md exists, write it there."""
    result = check(directory, root)
    if result.errors:
        return result
    result.score = score(result.offer.requirements)
    result.block = render(result.offer, result.score, result.notes)
    report = directory / REPORT
    result.report_filled = report.is_file()
    if result.report_filled:
        fill(report, result.block, START, END)
    return result
