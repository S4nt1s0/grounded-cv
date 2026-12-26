"""Validate applications/<id>/work/action_plan.yaml, and calculate its costs and its effect on the score.

The cv-plan skill writes it; its shape is in schema/action_plan.schema.yaml. This module checks what
needs no judgement: that every action answers a gap of the offer, that the calendar fits in the hours
and the terms, that the free plan is free. It cannot tell whether a resource is good.

The effect on the score is hypothetical: the rubric of fit_score applied as if the actions were done.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal
from pathlib import Path

from scripts import fit_score
from scripts.lib import profile
from scripts.lib.mdparse import Problem, url_problem

PLAN = "action_plan.yaml"
FREE, OPTIMAL = "free", "optimal"
SHORT_WEEKS, MEDIUM_WEEKS = 3, 26
MAX_ACTIONS = {"short": 5, "medium": 4}
MAX_HOURS = 60

TOP_REQUIRED = (
    "schema_version", "offer", "profile", "created_on", "hours_per_week", "actions", "plans",
)  # fmt: skip
TOP_OPTIONAL = ("closing_date", "resources", "limits", "research")
ACTION_REQUIRED = ("id", "title", "closes", "term", "why", "done_when", "profile_fact")
ACTION_OPTIONAL = ("becomes",)
RESOURCE_REQUIRED = ("id", "name", "provider", "url", "covers")
RESOURCE_OPTIONAL = ("price", "currency", "price_note", "checked_on")
PLAN_KEYS = ("summary", "schedule")
BLOCK_KEYS = ("weeks", "tasks")
TASK_REQUIRED, TASK_OPTIONAL = ("action", "hours", "do"), ("resources",)
LIMIT_KEYS = ("requirement", "reason", "compensate")
RESEARCH_KEYS = ("topic", "finding", "url", "checked_on")
CHOICES = {
    "term": tuple(MAX_ACTIONS),
    "becomes": ("partial", "met"),
    "topic": ("company", "sector", "role"),
}

_ID_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_WEEKS_RE = re.compile(r"([1-9][0-9]?)(?:-([1-9][0-9]?))?")
_NUMBER_RE = re.compile(r"[0-9]{1,6}(?:\.[0-9]{1,2})?")
_CURRENCY_RE = re.compile(r"[A-Z]{3}")


@dataclass
class Entry:
    """An action, a resource, a limit or a finding: its plain values and its lists."""

    line: int
    data: dict[str, str] = field(default_factory=dict)
    lists: dict[str, list[str]] = field(default_factory=dict)

    def __getitem__(self, key: str) -> str | None:
        return self.data.get(key)


@dataclass
class Block:
    line: int
    first: int
    last: int
    tasks: list[Entry]

    @property
    def weeks(self) -> str:
        return f"Week {self.first}" if self.first == self.last else f"Weeks {self.first}-{self.last}"

    @property
    def hours(self) -> Decimal:
        return sum((Decimal(task["hours"] or 0) for task in self.tasks), Decimal(0))


@dataclass
class Effect:
    short: fit_score.Score  # after the short term
    full: fit_score.Score  # after everything


@dataclass
class Track:
    """One of the two plans: free or optimal."""

    name: str
    summary: str
    blocks: list[Block]
    costs: dict[str, Decimal] = field(default_factory=dict)  # currency -> total
    unknown_costs: list[str] = field(default_factory=list)  # resources without a price
    estimated_costs: list[str] = field(default_factory=list)  # price not read on the page
    effect: Effect | None = None

    @property
    def hours(self) -> Decimal:
        return sum((block.hours for block in self.blocks), Decimal(0))

    @property
    def cost(self) -> str:
        known = " + ".join(f"{total:,.2f} {currency}" for currency, total in self.costs.items())
        if self.unknown_costs:
            known = f"at least {known}" if known else "unknown"
        parts = [known or "0"]
        if self.estimated_costs:
            parts.append("estimated price for " + ", ".join(self.estimated_costs))
        if self.unknown_costs:
            parts.append("no price for " + ", ".join(self.unknown_costs))
        return "; ".join(parts)

    def uses(self, key: str) -> set[str]:
        """Ids of the actions or the resources of this plan."""
        tasks = [task for block in self.blocks for task in block.tasks]
        if key == "action":
            return {task["action"] for task in tasks if task["action"]}
        return {name for task in tasks for name in task.lists.get("resources", [])}


@dataclass
class ActionPlan:
    data: dict[str, str] = field(default_factory=dict)
    actions: list[Entry] = field(default_factory=list)
    resources: list[Entry] = field(default_factory=list)
    limits: list[Entry] = field(default_factory=list)
    research: list[Entry] = field(default_factory=list)
    tracks: dict[str, Track] = field(default_factory=dict)


@dataclass
class Result:
    errors: list[Problem]
    plan: ActionPlan | None = None


# ── Format ───────────────────────────────────────────────────────────────────


class _Reader(profile.YamlReader):
    def run(self) -> ActionPlan:
        plan = ActionPlan()
        root = self.root()
        if root is None:
            return plan
        top = self._mapping(root, TOP_REQUIRED, TOP_OPTIONAL)
        for key in ("schema_version", "offer", "profile", "created_on", "hours_per_week"):
            if key in top and (value := self._value(key, top[key])):
                plan.data[key] = value
        if "closing_date" in top and (value := self._value("closing_date", top["closing_date"])):
            plan.data["closing_date"] = value
        if plan.data.get("schema_version", "1") != "1":
            self.error(self._line(top["schema_version"]), "'schema_version' must be 1")
        hours = plan.data.get("hours_per_week")
        if hours and not 0 < Decimal(hours) <= MAX_HOURS:
            self.error(self._line(top["hours_per_week"]), f"it must be from 1 to {MAX_HOURS}")

        plan.actions = self._entries("actions", top, ACTION_REQUIRED, ACTION_OPTIONAL)
        plan.resources = self._entries("resources", top, RESOURCE_REQUIRED, RESOURCE_OPTIONAL)
        plan.limits = self._entries("limits", top, LIMIT_KEYS)
        plan.research = self._entries("research", top, RESEARCH_KEYS)
        if "plans" in top:
            for name, node in self._mapping(top["plans"], (FREE, OPTIMAL)).items():
                fields = self._mapping(node, PLAN_KEYS)
                summary = self._value("summary", fields["summary"]) if "summary" in fields else ""
                blocks = [
                    block
                    for item in self._list("schedule", fields.get("schedule"))
                    if (block := self._block(item))
                ]
                plan.tracks[name] = Track(name, summary or "", blocks)
        return plan

    def _entries(self, key, top, required, optional=()) -> list[Entry]:
        found = [self._entry(n, required, optional) for n in self._list(key, top.get(key))]
        ids = [entry["id"] for entry in found if entry["id"]]
        for entry in found:
            if entry["id"] and not _ID_RE.fullmatch(entry["id"]):
                self.error(entry.line, f"invalid id '{entry['id']}': use a-z, 0-9 and '-'")
            if entry["id"] and ids.count(entry["id"]) > 1:
                self.error(entry.line, f"repeated id '{entry['id']}'")
        return found

    def _entry(self, node, required, optional=()) -> Entry:
        entry = Entry(self._line(node))
        for key, value in self._mapping(node, required, optional).items():
            if key in ("closes", "resources"):
                items = [self._scalar(key, item) for item in self._list(key, value)]
                entry.lists[key] = [item for item in items if item]
            elif text := self._value(key, value):
                entry.data[key] = text
        return entry

    def _block(self, node) -> Block | None:
        fields = self._mapping(node, BLOCK_KEYS)
        weeks = self._value("weeks", fields["weeks"]) if "weeks" in fields else None
        tasks = [
            self._entry(item, TASK_REQUIRED, TASK_OPTIONAL)
            for item in self._list("tasks", fields.get("tasks"))
        ]
        if weeks is None:
            return None
        first, last = _WEEKS_RE.fullmatch(weeks).groups()
        return Block(self._line(node), int(first), int(last or first), tasks)

    def _value(self, key: str, node) -> str | None:
        value = self._scalar(key, node)
        if value is None:
            return None
        message = None
        if key in CHOICES and value not in CHOICES[key]:
            message = f"'{key}' must be {' or '.join(CHOICES[key])}"
        elif key == "url":
            message = url_problem(value, ("https",))
        elif key in ("created_on", "closing_date", "checked_on") and not _is_date(value):
            message = f"'{key}' must be YYYY-MM-DD"
        elif key == "weeks" and not _WEEKS_RE.fullmatch(value):
            message = "'weeks' must be a week or a range, e.g. 1 or 2-3"
        elif key in ("hours", "price", "hours_per_week") and not _NUMBER_RE.fullmatch(value):
            message = f"'{key}' must be a number, e.g. 6 or 1.5"
        elif key == "currency" and not _CURRENCY_RE.fullmatch(value):
            message = "'currency' must be a three-letter code, e.g. EUR"
        if message:
            self.error(self._line(node), message)
            return None
        return value


def _is_date(value: str) -> bool:
    try:
        return len(value) == 10 and bool(date.fromisoformat(value))
    except ValueError:
        return False


# ── Checks ───────────────────────────────────────────────────────────────────


def short_weeks(plan: ActionPlan) -> int:
    """Length of the short term: until the offer closes, and three weeks at most."""
    if "closing_date" not in plan.data:
        return SHORT_WEEKS
    left = date.fromisoformat(plan.data["closing_date"]) - date.fromisoformat(
        plan.data["created_on"]
    )
    return min(SHORT_WEEKS, max(1, -(-left.days // 7)))


def _check_actions(plan: ActionPlan, offer: fit_score.Offer) -> list[Problem]:
    errors = []
    requirements = {req.id: req for req in offer.requirements}
    keywords = {text for text, _ in offer.lists["keywords"]}
    covered = {limit["requirement"] for limit in plan.limits}

    for action in plan.actions:
        for name in action.lists.get("closes", []):
            covered.add(name)
            req = requirements.get(name)
            if req is None and name not in keywords:
                message = f"'{name}' is not a requirement id nor a keyword of the offer"
                errors.append(Problem(action.line, message))
            elif req and req.status == "met":
                errors.append(Problem(action.line, f"'{name}' is already met: it is not a gap"))
        if action["becomes"]:
            errors += _check_becomes(action, requirements)
    for limit in plan.limits:
        req = requirements.get(limit["requirement"])
        if limit["requirement"] and (req is None or req.status == "met"):
            message = f"'{limit['requirement']}' is not a requirement with a gap"
            errors.append(Problem(limit.line, message))
    for req in offer.requirements:
        gap = req.priority == "must" and req.status != "met" and not req.is_permit
        if gap and req.id not in covered:
            message = f"the gap '{req.id}' has no action, nor an entry in 'limits'"
            errors.append(Problem(1, message))
    for term, most in MAX_ACTIONS.items():
        if (count := sum(action["term"] == term for action in plan.actions)) > most:
            errors.append(Problem(1, f"{count} actions of {term} term: {most} at most"))
    return errors


def _check_becomes(action: Entry, requirements: dict) -> list[Problem]:
    found = [requirements[n] for n in action.lists.get("closes", []) if n in requirements]
    if not found:
        return [Problem(action.line, "'becomes' needs the id of a requirement in 'closes'")]
    errors = []
    for req in found:
        message = None
        if req.min_years:
            message = f"'{req.id}' asks for years: no action changes that"
        elif req.category == "conditions":
            message = f"'{req.id}' is a condition: no action changes its status"
        elif req.category == "experience" and action["becomes"] == "met":
            message = f"'{req.id}' is experience: training makes it partial at most"
        elif fit_score.CREDIT[action["becomes"]] <= fit_score.CREDIT[req.status]:
            message = f"'{req.id}' is already {req.status}: 'becomes' must improve it"
        if message:
            errors.append(Problem(action.line, message))
    return errors


def _check_resources(plan: ActionPlan) -> list[Problem]:
    errors = []
    used = {name for track in plan.tracks.values() for name in track.uses("resources")}
    for resource in plan.resources:
        price, line = resource["price"], resource.line
        if resource["id"] and resource["id"] not in used:
            errors.append(Problem(line, f"'{resource['id']}' is not used in any plan"))
        if price is None and not resource["price_note"]:
            errors.append(Problem(line, "without 'price', say why in 'price_note'"))
        if price is not None and not resource["checked_on"]:
            if not Decimal(price):
                errors.append(Problem(line, "a free resource needs 'checked_on'"))
            elif not resource["price_note"]:
                message = "a price without 'checked_on' is an estimate: say its origin in 'price_note'"
                errors.append(Problem(line, message))
        if price is not None and Decimal(price) and not resource["currency"]:
            errors.append(Problem(line, "a price needs its 'currency'"))
    return errors


def _check_track(track: Track, plan: ActionPlan) -> list[Problem]:
    errors = []
    actions = {action["id"]: action for action in plan.actions}
    resources = {resource["id"]: resource for resource in plan.resources}
    weekly, limits = (
        Decimal(plan.data["hours_per_week"]),
        {"short": short_weeks(plan), "medium": MEDIUM_WEEKS},
    )
    previous = 0
    for block in track.blocks:
        if block.last < block.first or block.first <= previous:
            errors.append(Problem(block.line, "the weeks must go forward, without overlaps"))
        previous = max(previous, block.last)
        available = weekly * (block.last - block.first + 1)
        if block.hours > available:
            message = f"{track.name}, {block.weeks}: {block.hours} hours, and there are {available}"
            errors.append(Problem(block.line, message))
        for task in block.tasks:
            if not (action := actions.get(task["action"])):
                errors.append(Problem(task.line, f"'{task['action']}' is not an action"))
            elif action["term"] and block.last > limits[action["term"]]:
                message = (
                    f"'{action['id']}' is {action['term']} term: it must end by week "
                    f"{limits[action['term']]}"
                )
                errors.append(Problem(task.line, message))
            for name in task.lists.get("resources", []):
                if name not in resources:
                    errors.append(Problem(task.line, f"'{name}' is not a resource"))
                elif track.name == FREE and Decimal(resources[name]["price"] or 1):
                    message = f"'{name}' is not known to be free: it cannot be in the free plan"
                    errors.append(Problem(task.line, message))
    return errors


# ── Calculations ─────────────────────────────────────────────────────────────


def _after(offer: fit_score.Offer, actions: list[Entry]) -> fit_score.Score:
    """The score as if these actions were done, and their facts were in the profile."""
    best: dict[str, str] = {}
    for action in actions:
        if action["becomes"]:
            for name in action.lists["closes"]:
                best[name] = max(best.get(name, ""), action["becomes"], key=_credit)
    return fit_score.score(
        [
            replace(req, data={**req.data, "status": best[req.id]}, low=False)
            if req.id in best
            else req
            for req in offer.requirements
        ]
    )


def _credit(status: str) -> object:
    return fit_score.CREDIT.get(status, -1)


def _calculate(track: Track, plan: ActionPlan, offer: fit_score.Offer) -> None:
    done = [action for action in plan.actions if action["id"] in track.uses("action")]
    short = [action for action in done if action["term"] == "short"]
    track.effect = Effect(_after(offer, short), _after(offer, done))
    for resource in plan.resources:
        if resource["id"] not in track.uses("resources"):
            continue
        if resource["price"] is None:
            track.unknown_costs.append(resource["name"])
        elif amount := Decimal(resource["price"]):
            currency = resource["currency"]
            track.costs[currency] = track.costs.get(currency, Decimal(0)) + amount
            if not resource["checked_on"]:
                track.estimated_costs.append(resource["name"])


def run(directory: Path, offer: fit_score.Offer) -> Result:
    """Check the plan against an offer.yaml that is already checked."""
    try:
        reader = _Reader((directory / PLAN).read_bytes().decode("utf-8-sig"))
    except UnicodeDecodeError:
        return Result([Problem(1, "the file is not valid UTF-8 text")])
    plan = reader.run()
    if reader.problems:
        return Result(sorted(set(reader.problems)))

    errors = [
        Problem(1, f"'{key}' is not the current one ({offer.data[key]}): make the plan again")
        for key in ("offer", "profile")
        if plan.data[key] != offer.data[key]
    ]
    errors += _check_actions(plan, offer) + _check_resources(plan)
    planned = {name for track in plan.tracks.values() for name in track.uses("action")}
    for action in plan.actions:
        if action["id"] not in planned:
            errors.append(Problem(action.line, f"'{action['id']}' is not in any calendar"))
    for track in plan.tracks.values():
        errors += _check_track(track, plan)
    if errors:
        return Result(sorted(set(errors)))
    for track in plan.tracks.values():
        _calculate(track, plan, offer)
    return Result([], plan)
