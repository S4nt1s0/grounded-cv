"""Deterministic checks of the canonical profile (candidates/<id>/profile.yaml).

The shape is documented in schema/profile.schema.yaml. This module checks the format, that every
source exists in raw/, and that a rebuilt profile keeps the user's corrections. It cannot tell
whether a section supports a claim, nor find a conflict nobody declared: the cv-profile skill
does that, by reading.

The skill only writes profile.draft.yaml; accept() is the only writer of profile.yaml.
"""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path

import yaml

from scripts.lib import io
from scripts.lib.mdparse import (
    DASH,
    DATE_RE,
    EMAIL_RE,
    Problem,
    hidden_character,
    lossy_yaml,
    url_problem,
)

SCHEMA_VERSION = "1"
PROFILE, DRAFT, HISTORY = "profile.yaml", "profile.draft.yaml", "profile_history"
USER = "user"

TOP_REQUIRED = ("schema_version", "built_from", "contact")
TOP_OPTIONAL = (
    "headline", "summary", "experience", "education", "projects", "certifications", "languages",
    "skills", "conflicts", "user_decisions",
)  # fmt: skip
CONTACT_REQUIRED = ("name", "email")
CONTACT_OPTIONAL = ("phone", "location")
# Section -> (required fields, optional fields, {list of items: main field of each item}).
ENTRIES = {
    "experience": (
        ("role", "company"),
        ("original", "location", "start", "end"),
        {"highlights": "text", "tech": "name"},
    ),
    "education": (
        ("degree", "institution"),
        ("original", "location", "start", "end"),
        {"details": "text"},
    ),
    "projects": (("name",), ("description", "url"), {"tech": "name", "highlights": "text"}),
    "certifications": (("name",), ("issuer", "date", "expires"), {}),
    "languages": (("language",), ("level",), {}),
}
CONFLICT_KEYS = (("target", "values", "reason", "status"), ("proposed",))
CONFLICT_REASONS = ("most-recent", "no-date", "same-date")
DECISION_KEYS = (("date", "action", "target"), ("value", "replaces", "note"))
ACTIONS = ("set", "confirm", "remove")

_ENTRY_FIELDS = {f for required, optional, _ in ENTRIES.values() for f in required + optional}
_ENTRY_LISTS = {name for _, _, lists in ENTRIES.values() for name in lists}
_SINGLE_TARGETS = {f"contact.{f}" for f in CONTACT_REQUIRED + CONTACT_OPTIONAL} | {
    "headline",
    "summary",
}
_RESERVED_IDS = {*TOP_REQUIRED, *TOP_OPTIONAL}

_ID_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_FILE_RE = re.compile(r"([A-Za-z0-9._-]+\.md)@([0-9a-f]{8})")
_REF_RE = re.compile(_FILE_RE.pattern + r"#([A-Za-z0-9_.-]+)")
_GAP_RE = re.compile(
    r"\[(?:not provided|no text on this page|(?:unreadable|truncated): [^\]]*)\]"
)
_NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)*")

# Fields expected to appear in the source as written, because they are never translated.
_LITERAL = {"original", "name", "company", "institution", "issuer", "url", "email"}
_WITH_NUMBERS = {"text", "description", "summary", "headline", "level"}
_DATES = {"start", "end", "date", "expires"}


@dataclass
class Fact:
    """Something the profile asserts: a contact value, an entry, or an item of a list."""

    target: str  # "contact.email", "<entry id>", "<entry id>.highlights", "skills"...
    kind: str  # "contact" | "headline" | "summary" | "skills" | "item" | a section of ENTRIES
    fields: dict[str, str]
    source: list[str]
    line: int
    item: str | None = None  # identifies an item inside its list
    low: bool = False

    @property
    def key(self) -> str:
        return self.target if self.item is None else f"{self.target}.{self.item}"


@dataclass
class Record:
    """A conflict or a decision of the user."""

    line: int
    data: dict[str, str]
    values: list[tuple[str, list[str], int]] = field(default_factory=list)  # conflicts only


@dataclass
class Profile:
    built_from: list[tuple[str, int]] = field(default_factory=list)
    facts: list[Fact] = field(default_factory=list)
    conflicts: list[Record] = field(default_factory=list)
    decisions: list[Record] = field(default_factory=list)


@dataclass
class Report:
    errors: list[Problem] = field(default_factory=list)
    stale: list[Problem] = field(default_factory=list)
    warnings: list[Problem] = field(default_factory=list)
    blockers: list[Problem] = field(default_factory=list)  # valid, but a draft cannot be accepted
    changes: list[str] = field(default_factory=list)  # draft against the current profile
    hand_edits: list[str] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)


class ProfileError(Exception):
    """The profile cannot be read or accepted, with a message meant for the user."""


# ── Parsing ──────────────────────────────────────────────────────────────────


def is_list_target(target: str) -> bool:
    if target in ("skills", "contact.links"):
        return True
    entry, _, name = target.partition(".")
    return bool(_ID_RE.fullmatch(entry)) and entry not in _RESERVED_IDS and name in _ENTRY_LISTS


def _is_entry_target(target: str) -> bool:
    return bool(_ID_RE.fullmatch(target)) and target not in _RESERVED_IDS


def _is_target(target: str) -> bool:
    if target in _SINGLE_TARGETS or _is_entry_target(target) or is_list_target(target):
        return True
    if re.fullmatch(r"skills\..+\.level|contact\.links\..+\.label", target):
        return True
    entry, _, name = target.partition(".")
    return _is_entry_target(entry) and name in _ENTRY_FIELDS


class YamlReader:
    """Strict reading of a YAML file, collecting every format problem with its line."""

    def __init__(self, text: str):
        self.text = unicodedata.normalize("NFC", text.replace("\r\n", "\n").replace("\r", "\n"))
        self.problems: list[Problem] = []

    def error(self, line: int, message: str) -> None:
        self.problems.append(Problem(line, message))

    def root(self) -> yaml.Node | None:
        """The top node, or None if there were problems."""
        for number, line in enumerate(self.text.split("\n"), 1):
            if code := hidden_character(line):
                self.error(number, f"control or invisible character {code}; remove it")
        if self.problems:
            return None
        try:
            for index, message in lossy_yaml(self.text):
                self.error(index + 1, message)
            if self.problems:  # aliases could make the nodes recursive
                return None
            root = yaml.compose(self.text, Loader=yaml.SafeLoader)
        except yaml.YAMLError as exc:
            mark = getattr(exc, "problem_mark", None)
            problem = getattr(exc, "problem", None) or "cannot be read"
            self.error(mark.line + 1 if mark else 1, f"invalid YAML: {problem}")
            return None
        if root is None:
            self.error(1, "the file is empty")
            return None
        return root

    # ── Nodes ────────────────────────────────────────────────────────────────

    @staticmethod
    def _line(node: yaml.Node) -> int:
        return node.start_mark.line + 1

    def _mapping(
        self, node: yaml.Node, required: tuple[str, ...], optional: tuple[str, ...] = ()
    ) -> dict[str, yaml.Node]:
        if not isinstance(node, yaml.MappingNode):
            self.error(self._line(node), f"expected keys: {', '.join(required + optional)}")
            return {}
        fields: dict[str, yaml.Node] = {}
        for key_node, value in node.value:
            key = key_node.value if isinstance(key_node, yaml.ScalarNode) else "?"
            if key not in required + optional:
                self.error(self._line(key_node), f"unknown key '{key}'")
            elif key in fields:
                self.error(self._line(key_node), f"repeated key '{key}'")
            else:
                fields[key] = value
        for key in required:
            if key not in fields:
                self.error(self._line(node), f"missing required key '{key}'")
        return fields

    def _list(self, key: str, node: yaml.Node | None) -> list[yaml.Node]:
        if node is None:
            return []
        if not isinstance(node, yaml.SequenceNode) or not node.value:
            self.error(self._line(node), f"'{key}' must be a list with items, or be left out")
            return []
        return node.value

    def _scalar(self, key: str, node: yaml.Node) -> str | None:
        if not isinstance(node, yaml.ScalarNode):
            self.error(self._line(node), f"'{key}' must be a single value")
        elif node.tag == "tag:yaml.org,2002:null" or not node.value.strip():
            self.error(self._line(node), f"'{key}' is empty; write a value or remove the key")
        elif code := hidden_character(node.value.replace("\n", " ")):
            self.error(self._line(node), f"control or invisible character {code}; remove it")
        else:
            return " ".join(node.value.split())
        return None


class _Reader(YamlReader):
    """Turns the YAML nodes of a profile into facts."""

    def __init__(self, text: str):
        super().__init__(text)
        self.profile = Profile()
        self.ids: set[str] = set()

    def run(self) -> Profile:
        root = self.root()
        if root is None:
            return self.profile
        top = self._mapping(root, TOP_REQUIRED, TOP_OPTIONAL)
        if node := top.get("schema_version"):
            if self._scalar("schema_version", node) not in (SCHEMA_VERSION, None):
                self.error(self._line(node), f"'schema_version' must be {SCHEMA_VERSION}")
        for node in self._list("built_from", top.get("built_from")):
            value = self._scalar("built_from", node)
            if value and not _FILE_RE.fullmatch(value):
                self.error(self._line(node), f"invalid file {value!r}; write <file>@<hash8>")
            elif value:
                self.profile.built_from.append((value, self._line(node)))
        if "contact" in top:
            self._contact(top["contact"])
        for key in ("headline", "summary"):
            if key in top:
                self._single(key, key, top[key])
        for section in ENTRIES:
            for node in self._list(section, top.get(section)):
                self._entry(section, node)
        for node in self._list("skills", top.get("skills")):
            fields = self._mapping(node, ("category", "items"))
            if "category" in fields:
                self._scalar("category", fields["category"])
            for item in self._list("items", fields.get("items")):
                self._item("skills", "skills", item, ("name",), ("level",))
        for node in self._list("conflicts", top.get("conflicts")):
            self._conflict(node)
        for node in self._list("user_decisions", top.get("user_decisions")):
            self._decision(node)
        return self.profile

    def _field(self, key: str, node: yaml.Node) -> str | None:
        """Read a value and check the format its name calls for."""
        value = self._scalar(key, node)
        if value is None:
            return None
        problem = None
        if key in _DATES and not DATE_RE.fullmatch(value) and (key, value) != ("end", "present"):
            extra = ", or 'present'" if key == "end" else ""
            problem = f"invalid {key} date '{value}'; use YYYY-MM or YYYY{extra}"
        elif key == "url":
            problem = url_problem(value, ("https", "http"))
        elif key == "email" and not EMAIL_RE.fullmatch(value):
            problem = f"invalid email {value!r}"
        if problem:
            self.error(self._line(node), problem)
            return None
        return value

    def _source(self, node: yaml.Node | None) -> list[str]:
        refs = []
        for item in self._list("source", node):
            ref = self._scalar("source", item)
            if ref and ref != USER and not _REF_RE.fullmatch(ref):
                self.error(
                    self._line(item),
                    f"invalid source {ref!r}; write <file>@<hash8>#<section>, or '{USER}'",
                )
            elif ref in refs:
                self.error(self._line(item), f"repeated source {ref!r}")
            elif ref:
                refs.append(ref)
        return refs

    # ── Facts ────────────────────────────────────────────────────────────────

    def _fact(self, target: str, kind: str, node: yaml.Node, nodes: dict[str, yaml.Node]) -> Fact:
        low = False
        if "confidence" in nodes:
            value = self._scalar("confidence", nodes["confidence"])
            low = value == "low"
            if value not in ("low", "normal", None):
                self.error(self._line(nodes["confidence"]), "'confidence' must be low or normal")
        fields = {}
        for key, value_node in nodes.items():
            if key not in ("id", "source", "confidence", *_ENTRY_LISTS):
                name = target.rpartition(".")[2] if key == "value" else key
                if value := self._field(name, value_node):
                    fields[name] = value
        fact = Fact(target, kind, fields, self._source(nodes.get("source")), self._line(node))
        fact.low = low
        self.profile.facts.append(fact)
        return fact

    def _single(self, target: str, kind: str, node: yaml.Node) -> None:
        nodes = self._mapping(node, ("value", "source"), ("confidence",))
        if nodes:
            self._fact(target, kind, node, nodes)

    def _item(
        self,
        target: str,
        kind: str,
        node: yaml.Node,
        required: tuple[str, ...],
        optional: tuple[str, ...] = (),
    ) -> None:
        """An item of a list, identified by the first of its required fields."""
        nodes = self._mapping(node, (*required, "source"), (*optional, "confidence"))
        if not nodes:
            return
        fact = self._fact(target, kind, node, nodes)
        fact.item = fact.fields.get(required[0], "")
        same = (f for f in self.profile.facts if f is not fact and f.target == target)
        if fact.item and any(f.item == fact.item for f in same):
            self.error(fact.line, f"repeated item in {target}: '{fact.item}'")

    def _contact(self, node: yaml.Node) -> None:
        nodes = self._mapping(node, CONTACT_REQUIRED, (*CONTACT_OPTIONAL, "links"))
        for key, value in nodes.items():
            if key == "links":
                for item in self._list(key, value):
                    self._item("contact.links", "contact", item, ("url", "label"))
            else:
                self._single(f"contact.{key}", "contact", value)

    def _entry(self, section: str, node: yaml.Node) -> None:
        required, optional, lists = ENTRIES[section]
        nodes = self._mapping(node, ("id", *required, "source"), (*optional, "confidence", *lists))
        if not nodes:
            return
        entry_id = (self._scalar("id", nodes["id"]) if "id" in nodes else None) or ""
        if entry_id and not _is_entry_target(entry_id):
            self.error(self._line(nodes["id"]), f"invalid id '{entry_id}': use a-z, 0-9 and '-'")
        elif entry_id in self.ids:
            self.error(self._line(nodes["id"]), f"repeated id '{entry_id}'")
        self.ids.add(entry_id)
        fact = self._fact(entry_id, section, node, nodes)
        for first, last in (("start", "end"), ("date", "expires")):
            a, b = fact.fields.get(first), fact.fields.get(last)
            if a and b and b != "present":
                size = min(len(a), len(b))
                if b[:size] < a[:size]:
                    self.error(self._line(nodes[last]), f"'{last}' ({b}) is before '{first}' ({a})")
        for name, main in lists.items():
            for item in self._list(name, nodes.get(name)):
                self._item(f"{entry_id}.{name}", "item", item, (main,))

    # ── Conflicts and decisions ──────────────────────────────────────────────

    def _record(self, node: yaml.Node, keys: tuple[tuple[str, ...], tuple[str, ...]]):
        nodes = self._mapping(node, *keys)
        data = {}
        for key, value_node in nodes.items():
            if key != "values" and (value := self._scalar(key, value_node)):
                data[key] = value
        if "target" in data and not _is_target(data["target"]):
            self.error(self._line(nodes["target"]), f"invalid target '{data['target']}'")
            del data["target"]
        return Record(self._line(node), data), nodes

    def _conflict(self, node: yaml.Node) -> None:
        record, nodes = self._record(node, CONFLICT_KEYS)
        for item in self._list("values", nodes.get("values")):
            fields = self._mapping(item, ("value", "source"))
            value = self._scalar("value", fields["value"]) if "value" in fields else None
            if value:
                record.values.append((value, self._source(fields.get("source")), self._line(item)))
        before = len(self.problems)
        if len({value for value, _, _ in record.values}) < max(2, len(record.values)):
            self.error(record.line, "a conflict needs at least two different values, each once")
        for key, allowed in (("reason", CONFLICT_REASONS), ("status", ("open", "resolved"))):
            if key in record.data and record.data[key] not in allowed:
                self.error(record.line, f"'{key}' must be {' or '.join(allowed)}")
        if len(self.problems) == before and {"target", "reason", "status"} <= record.data.keys():
            self.profile.conflicts.append(record)

    def _decision(self, node: yaml.Node) -> None:
        record, _ = self._record(node, DECISION_KEYS)
        data = record.data
        before = len(self.problems)
        if "date" in data:
            try:
                date.fromisoformat(data["date"])
            except ValueError:
                self.error(record.line, "the date of a decision must be YYYY-MM-DD")
        action, target = data.get("action"), data.get("target")
        if action and action not in ACTIONS:
            self.error(record.line, f"'action' must be {' or '.join(ACTIONS)}")
        elif action and target:
            in_list = is_list_target(target)
            if "value" not in data and (action == "set" or in_list):
                self.error(record.line, f"'{action}' on '{target}' needs a 'value'")
            if action == "set" and _is_entry_target(target):
                self.error(record.line, f"'set' needs a field, e.g. '{target}.start'")
            if action != "set" and "value" in data and not in_list:
                self.error(record.line, f"'{action}' on '{target}' takes no 'value'; use 'note'")
            if "replaces" in data and not (action == "set" and in_list):
                self.error(record.line, "'replaces' is only for 'set' on an item of a list")
        # Kept even if incomplete, so that the comparison with older decisions stays aligned.
        if len(self.problems) == before and {"date", "action", "target"} <= data.keys():
            self.profile.decisions.append(record)


def parse(text: str) -> tuple[Profile, list[Problem]]:
    reader = _Reader(text)
    return reader.run(), reader.problems


def load(directory: Path) -> tuple[Profile, str]:
    """Read the accepted profile. Returns it with its hash8; validate() is what checks it."""
    text = _read(directory / PROFILE)
    return parse(text)[0], io.sha256(text)[:8]


# ── Provenance ───────────────────────────────────────────────────────────────


@dataclass
class _RawFile:
    header: dict
    digest: str
    sections: dict[str, io.Section]


@dataclass
class _Resolved:
    header: dict
    section: io.Section
    stale: str | None = None  # what happened to the section in the current version


class RawStore:
    """Read-only view of raw/ and raw/archive/."""

    def __init__(self, directory: Path):
        self.directory = directory
        self.errors: list[str] = []
        self.files = {}
        for path in sorted(directory.glob("*.md")):
            if raw := self._load(path):
                self.files[path.name] = raw
        self._archive: dict[str, _RawFile | None] = {}

    def _load(self, path: Path) -> _RawFile | None:
        try:
            header, body = io.read_raw(path)
        except (OSError, UnicodeDecodeError):
            self.errors.append(f"raw/{path.name} cannot be read")
            return None
        digest = io.sha256(body)
        if header.get("content_sha256") != digest:
            self.errors.append(
                f"raw/{path.name} does not match its own hash: it was edited after the ingestion. "
                "Ingest its source again"
            )
        return _RawFile(header, digest, {s.id: s for s in io.split_sections(body)})

    def _archived(self, name: str, hash8: str) -> _RawFile | None:
        path = self.directory / "archive" / f"{Path(name).stem}.{hash8}.md"
        if path.name not in self._archive:
            raw = self._load(path) if path.is_file() else None
            self._archive[path.name] = raw if raw and raw.digest.startswith(hash8) else None
        return self._archive[path.name]

    def resolve(self, ref: str) -> _Resolved | str:
        """Find the cited section, or say what is wrong with the reference."""
        name, hash8, section_id = _REF_RE.fullmatch(ref).groups()
        current = self.files.get(name)
        is_current = current is not None and current.digest.startswith(hash8)
        raw = current if is_current else self._archived(name, hash8)
        if raw is None:
            if current is None:
                return f"{ref}: raw/{name} does not exist"
            return f"{ref}: wrong hash, raw/{name} is {current.digest[:8]} and no such version exists"
        section = raw.sections.get(section_id)
        if section is None:
            return f"{ref}: the file has no section '{section_id}'"
        if not _GAP_RE.sub("", section.text).strip():
            return f"{ref}: the section has no usable content"
        if is_current:
            return _Resolved(raw.header, section)
        return _Resolved(raw.header, section, self._what_happened(name, section))

    def _what_happened(self, name: str, old: io.Section) -> str:
        current = self.files.get(name)
        if current is None:
            return f"raw/{name} no longer exists"
        now = f"{name}@{current.digest[:8]}"
        new = current.sections.get(old.id)
        if new and new.text == old.text:
            return f"section unchanged, now {now}#{old.id}"
        for section in current.sections.values():
            if section.text == old.text:
                return f"section moved, now {now}#{section.id}"
        if new:
            return f"section changed, read {now}#{old.id} again"
        return f"section no longer in {now}"


def _fold(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    return " ".join("".join(c for c in decomposed if not unicodedata.combining(c)).split())


def _numbers(text: str) -> set[str]:
    return {re.sub(r"[.,]", "", n) for n in _NUMBER_RE.findall(text)}


def _not_literal(fact: Fact, text: str) -> Iterator[str]:
    """Fields that the cited text does not contain as written. Only a hint: see the caller."""
    folded = _fold(text)
    digits = re.sub(r"\D", "", text)
    for key, value in fact.fields.items():
        literal = key in _LITERAL or (key in ("role", "degree") and "original" not in fact.fields)
        if literal and _fold(value) not in folded:
            yield f"{key} '{value}' is not written like that in the cited sections"
        elif key == "phone" and re.sub(r"\D", "", value) not in digits:
            yield "the phone number is not in the cited sections"
        elif key in _DATES and value != "present" and value[:4] not in text:
            yield f"the year of {key} '{value}' is not in the cited sections"
        elif key in _WITH_NUMBERS and (missing := _numbers(value) - _numbers(text)):
            yield f"numbers not in the cited sections: {', '.join(sorted(missing))}"


def _check_fact(fact: Fact, raw: RawStore, report: Report) -> None:
    def error(message: str) -> None:
        report.errors.append(Problem(fact.line, message))

    by_user = USER in fact.source
    cited: list[tuple[str, _Resolved]] = []
    broken = False
    for ref in fact.source:
        if ref == USER:
            continue
        found = raw.resolve(ref)
        if isinstance(found, str):
            broken = True
            error(found)
            continue
        cited.append((ref, found))
        if found.stale:
            report.stale.append(Problem(fact.line, f"{ref}: {found.stale}"))
            if not by_user:
                report.blockers.append(
                    Problem(fact.line, f"'{fact.key}' cites an old version: {ref}")
                )

    stated = any(r.header.get("doc_type") == "additional-info" for _, r in cited)
    if fact.low and (by_user or stated):
        error("facts stated by the user (additional_info or 'user') cannot have low confidence")
    if broken or by_user or not cited:
        return
    if not fact.low and all(r.header.get("origin_identified") is False for _, r in cited):
        error(f"'{fact.key}' needs 'confidence: low': the origin of its sources is not identified")
    if fact.kind == "skills" and all(
        r.header.get("source_type") == "github" and r.section.id.startswith("repo-")
        for _, r in cited
    ):
        error(
            f"skill '{fact.item}' is only supported by repositories: that is evidence of use, so "
            "it belongs in the 'tech' of the project"
        )
    text = "\n".join(f"{r.section.title}\n{r.section.text}" for _, r in cited)
    report.warnings += [Problem(fact.line, message) for message in _not_literal(fact, text)]


def _check_built_from(profile: Profile, raw: RawStore, report: Report) -> None:
    known = {}
    for value, line in profile.built_from:
        name, hash8 = _FILE_RE.fullmatch(value).groups()
        if name in known:
            report.errors.append(Problem(line, f"repeated file '{name}'"))
        known[name] = (hash8, line)
    changes = []
    for name, file in raw.files.items():
        if name not in known:
            changes.append(Problem(1, f"raw/{name} is new since the profile was built"))
        elif not file.digest.startswith(known[name][0]):
            changes.append(
                Problem(known[name][1], f"raw/{name} changed: it is now @{file.digest[:8]}")
            )
    for name, (_, line) in known.items():
        if name not in raw.files:
            changes.append(Problem(line, f"raw/{name} no longer exists"))
    report.warnings += changes
    report.blockers += changes


# ── Conflicts and decisions ──────────────────────────────────────────────────

Pairs = dict[tuple[str, str], int]  # (target, value) -> line


def _pairs(profile: Profile) -> Pairs:
    """Flatten the facts, so that two profiles can be compared."""
    pairs: Pairs = {}
    for fact in profile.facts:
        if fact.item is not None:
            pairs[fact.target, fact.item] = fact.line
            extra = {k: v for k, v in fact.fields.items() if v != fact.item}
        elif fact.kind in ENTRIES:
            pairs[fact.target, fact.kind] = fact.line
            extra = fact.fields
        else:
            pairs[fact.target, next(iter(fact.fields.values()), "")] = fact.line
            extra = {}
        for name, value in extra.items():
            pairs[f"{fact.key}.{name}", value] = fact.line
        if fact.low:
            pairs[f"{fact.key}.confidence", "low"] = fact.line
        if USER in fact.source:
            pairs[f"{fact.key}.source", USER] = fact.line
    return pairs


def _covers(decision: dict[str, str], target: str, value: str) -> bool:
    """Whether a decision is about this (target, value) pair of a profile."""
    wanted = decision["target"]
    if is_list_target(wanted):
        items = [decision[k] for k in ("value", "replaces") if k in decision]
        if target == wanted:
            return value in items
        return any(target.startswith(f"{wanted}.{item}.") for item in items)
    if target == wanted or target.startswith(f"{wanted}."):
        return True
    # A decision on a field also marks its entry (or item) as confirmed by the user.
    owner = wanted.rpartition(".")[0]
    return owner not in ("", "contact") and target in (f"{owner}.source", f"{owner}.confidence")


def _check_decisions(profile: Profile, report: Report) -> None:
    """Check that the profile respects the last decision about each target."""
    # Keys are (target, item), where item is None unless the target is a list.
    kept: dict[tuple[str, str | None], Record] = {}  # must be present, and confirmed
    removed: dict[tuple[str, str | None], Record] = {}
    for record in profile.decisions:
        data = record.data
        target = data["target"]
        key = (target, data.get("value") if is_list_target(target) else None)
        owner = target.partition(".")[0]
        if data["action"] == "remove":
            if _is_entry_target(target):
                for old in (kept, removed):
                    for other in [k for k in old if k[0].startswith(f"{target}.")]:
                        del old[other]
            kept.pop(key, None)
            removed[key] = record
            continue
        removed.pop(key, None)
        removed.pop((owner, None), None)
        # Confirming does not cancel an earlier 'set' of the same value.
        if data["action"] == "set" or key not in kept:
            kept[key] = record
        if "replaces" in data:
            kept.pop((target, data["replaces"]), None)
            removed[target, data["replaces"]] = record

    pairs = _pairs(profile)
    values: dict[str, set[str]] = {}
    for target, value in pairs:
        values.setdefault(target, set()).add(value)
    confirmed = {f.key for f in profile.facts if USER in f.source}

    def broken(record: Record, message: str) -> None:
        report.errors.append(Problem(record.line, f"decision not respected: {message}"))

    for (target, item), record in kept.items():
        wanted = item if item is not None else record.data.get("value")
        present = values.get(target, set())
        if not present or (wanted and wanted not in present):
            broken(record, f"'{target}' must be{f' {wanted!r}' if wanted else ' present'}")
            continue
        # The source of a field is the one of its entry or item.
        owners = {f"{target}.{item}"} if item else {target, target.rpartition(".")[0]}
        if not owners & confirmed:
            broken(record, f"{target} {item or ''}".strip() + f" needs '{USER}' in its source")
    for (target, item), record in removed.items():
        present = values.get(target, set())
        if (item in present) if item is not None else present:
            broken(record, f"'{target}'{f' {item!r}' if item else ''} must not be there")

    for fact in profile.facts:
        if USER in fact.source and not any(
            r.data["action"] != "remove" and _covers(r.data, f"{fact.key}.source", USER)
            for r in profile.decisions
        ):
            problem = Problem(fact.line, f"'{fact.key}' cites '{USER}' but no decision records it")
            report.warnings.append(problem)
            report.blockers.append(problem)
        if fact.kind in ("headline", "summary") and USER not in fact.source:
            report.blockers.append(Problem(fact.line, f"the user has not approved the {fact.kind}"))


def _check_conflicts(profile: Profile, raw: RawStore, report: Report) -> None:
    values: dict[str, set[str]] = {}
    for target, value in _pairs(profile):
        values.setdefault(target, set()).add(value)
    seen = set()
    for conflict in profile.conflicts:
        data = conflict.data
        target = data["target"]

        def error(message: str, line: int = conflict.line) -> None:
            report.errors.append(Problem(line, f"conflict on '{target}': {message}"))

        if target in seen and not is_list_target(target):
            error("declared twice; join its values")
        seen.add(target)

        dates: dict[str, str | None] = {}
        broken = False
        for value, refs, line in conflict.values:
            found = [raw.resolve(ref) for ref in refs if ref != USER]
            for problem in (f for f in found if isinstance(f, str)):
                broken = True
                error(problem, line)
            known = [
                str(f.header.get("source_date") or "")[:10]
                for f in found
                if not isinstance(f, str)
            ]
            dates[value] = max(known) if known and all(known) and USER not in refs else None
        if not broken:
            newest = max((d for d in dates.values() if d), default=None)
            top = [value for value, day in dates.items() if day == newest]
            if None in dates.values():
                reason, proposed = "no-date", None
            elif len(top) > 1:
                reason, proposed = "same-date", None
            else:
                reason, proposed = "most-recent", top[0]
            if (data["reason"], data.get("proposed")) != (reason, proposed):
                expected = f"'proposed: {proposed}'" if proposed else "no 'proposed'"
                error(f"the source dates call for 'reason: {reason}' and {expected}")

        decided = any(
            d.data["target"] in (target, target.partition(".")[0]) for d in profile.decisions
        )
        if data["status"] == "open":
            message = f"open conflict on '{target}': the user must choose"
            report.blockers.append(Problem(conflict.line, message))
            report.warnings.append(Problem(conflict.line, message))
            present = values.get(target, set())
            # A reopened conflict may hold a value that the user gave and no source has.
            if present and not decided and not present & dates.keys():
                error("the profile holds none of its values")
        elif not decided:
            error("resolved, but no decision of the user records it")


# ── Comparison with the previous profile ─────────────────────────────────────


def _describe(old: Pairs, new: Pairs) -> list[str]:
    """What changed between two profiles, one line per change."""
    gone = [p for p in old if p not in new]
    added = [p for p in new if p not in old]
    lines = []
    for target, value in gone:
        others = [p for p in added if p[0] == target]
        if len(others) == 1 and not is_list_target(target):
            added.remove(others[0])
            lines.append(f"changed {target}: '{value}' -> '{others[0][1]}'")
        else:
            lines.append(f"removed {target}: '{value}'")
    return lines + [f"added {target}: '{value}'" for target, value in added]


def _compare(
    draft: Profile, current: Profile, accepted: Profile | None, report: Report
) -> None:
    old = [d.data for d in current.decisions]
    new = [d.data for d in draft.decisions]
    if new[: len(old)] != old:
        report.errors.append(
            Problem(1, "'user_decisions' must keep every earlier decision, in order, unchanged")
        )
    later = new[len(old) :]
    after, before = _pairs(draft), _pairs(current)
    report.changes = _describe(before, after)
    if accepted is None:
        return
    base = _pairs(accepted)

    def decided(target: str, value: str) -> bool:
        return any(_covers(d, target, value) for d in later)

    for target, value in before:
        if (target, value) not in base and (target, value) not in after:
            if not decided(target, value):
                report.errors.append(Problem(1, f"hand edit lost: {target}: '{value}'"))
    for target, value in base:
        if (target, value) not in before and (target, value) in after:
            if not decided(target, value):
                report.errors.append(
                    Problem(1, f"hand edit lost: {target}: '{value}' had been removed or changed")
                )


# ── Entry points ─────────────────────────────────────────────────────────────


def _read(path: Path) -> str:
    try:
        return path.read_bytes().decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ProfileError(f"{path.name} is not valid UTF-8 text") from None


def _last_accepted(directory: Path) -> Path | None:
    return max((directory / HISTORY).glob("*.yaml"), default=None)


def _check(text: str, directory: Path, draft: bool) -> Report:
    profile, problems = parse(text)
    report = Report(errors=problems)
    if problems and not profile.facts:  # anything else would be a consequence of these errors
        return report
    raw = RawStore(directory / "raw")

    for fact in profile.facts:
        _check_fact(fact, raw, report)
        for key in ("role", "company", "degree", "institution"):
            if DASH in fact.fields.get(key, ""):
                report.warnings.append(Problem(fact.line, f"cv.md does not accept '{DASH}' in {key}"))
        if "|" in fact.fields.get("location", ""):
            report.warnings.append(Problem(fact.line, "cv.md does not accept '|' in location"))
    _check_built_from(profile, raw, report)
    _check_decisions(profile, report)
    _check_conflicts(profile, raw, report)
    kinds = [f.kind for f in profile.facts]
    report.counts = {
        "highlights, details and tech" if k == "item" else k: kinds.count(k)
        for k in dict.fromkeys(kinds)
    }
    report.counts["low confidence"] = sum(f.low for f in profile.facts)
    for section in ("experience", "education"):
        if section not in kinds:
            report.warnings.append(Problem(1, f"no {section}: cv.md requires that section"))

    current_path = directory / PROFILE
    if current_path.is_file():
        current, broken = parse(_read(current_path))
        last = _last_accepted(directory)
        accepted = parse(_read(last))[0] if last else None
        if accepted is not None:
            report.hand_edits = _describe(_pairs(accepted), _pairs(current))
        else:
            report.warnings.append(
                Problem(1, f"no accepted copy in {HISTORY}/: hand edits cannot be detected")
            )
        if draft:
            if broken:
                report.errors.append(
                    Problem(1, f"{PROFILE} has format errors: fix them first, or its content is lost")
                )
            _compare(profile, current, accepted, report)

    report.errors += [Problem(1, message) for message in raw.errors]
    for name in ("errors", "stale", "warnings", "blockers"):
        setattr(report, name, sorted(set(getattr(report, name))))
    return report


def validate(directory: Path, draft: bool = False) -> Report:
    """Check profile.yaml, or the draft that would replace it, in a candidate's folder."""
    path = directory / (DRAFT if draft else PROFILE)
    if not path.is_file():
        raise ProfileError(f"{path.name} does not exist; build it with the cv-profile skill")
    return _check(_read(path), directory, draft)


def accept(directory: Path) -> tuple[Report, Path | None]:
    """Replace profile.yaml with the draft. Returns (report, accepted copy or None if refused)."""
    draft, current = directory / DRAFT, directory / PROFILE
    if not draft.is_file():
        raise ProfileError(f"{DRAFT} does not exist; there is nothing to accept")
    text = _read(draft)
    report = _check(text, directory, draft=True)
    if report.errors or report.blockers:
        return report, None

    history = directory / HISTORY
    history.mkdir(mode=0o700, exist_ok=True)

    def keep(data: bytes) -> Path:
        path = history / f"{datetime.now(timezone.utc):%Y%m%dT%H%M%S.%fZ}.yaml"
        io.write_atomic(path, data)
        return path

    if current.is_file():
        last = _last_accepted(directory)
        old = current.read_bytes()
        if last is None or last.read_bytes() != old:
            keep(old)
    # In this order, an interruption can only make accepted facts look like hand edits, which
    # are protected.
    io.write_atomic(current, text.encode("utf-8"))
    copy = keep(text.encode("utf-8"))
    draft.unlink()
    return report, copy
