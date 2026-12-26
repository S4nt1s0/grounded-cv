"""PreToolUse hook of the cv and cv-plan skills: who can use the web, and with what.

Only the cv-researcher agent can search and read pages; the conversation that holds the profile cannot.
Nothing that identifies a candidate can be sent to that agent, nor go in a query or a URL.
A skill cannot do this with `disallowed-tools`, because it would also block the agent.

Exit codes: 0 allows the call, 2 blocks it. The skills turn any other failure into 2.
"""
from __future__ import annotations

import json
import re
import sys
import unicodedata
from pathlib import Path
from urllib.parse import unquote_plus

import yaml

ROOT = Path(__file__).resolve().parents[2]
RESEARCHER = "cv-researcher"
WEB = ("WebSearch", "WebFetch")
CONTACT = ("name", "email", "phone")
# Sites where the end of the address is the user name, which identifies the candidate by itself.
PROFILE_SITES = ("github.com", "gitlab.com", "linkedin.com", "x.com", "twitter.com")
PHONE_DIGITS = 9  # compared from the end, because the country code may be left out


def fold(text: str) -> str:
    """Only letters and digits, without case or accents, so that no spelling gets around it."""
    text = unicodedata.normalize("NFKD", text).casefold()
    kept = (c for c in text if not unicodedata.combining(c) and unicodedata.category(c) != "Cf")
    return " ".join(re.findall(r"[^\W_]+", "".join(kept)))


def private_terms(profile: dict) -> dict[str, str]:
    """What identifies the candidate -> what it is."""
    contact = profile.get("contact") or {}
    found = {str(contact[key]["value"]): key for key in CONTACT if contact.get(key)}
    for link in contact.get("links") or []:
        address = str(link["url"]).split("://")[-1].rstrip("/")
        found[address] = "personal link"
        host, _, path = address.partition("/")
        if path and host.lower().endswith(PROFILE_SITES):
            found[path.rpartition("/")[2]] = "personal link"
    if contact.get("email"):
        user = str(contact["email"]["value"]).partition("@")[0]
        if not user.isalpha():  # "info" or "jobs" would block normal searches
            found.setdefault(user, "email")
    for job in profile.get("experience") or []:
        # "Example Technologies (EXT)" is also known by each of its names.
        for name in [job["company"], *re.split(r"[()]", job["company"])]:
            found[str(name)] = "employer"
    return {fold(term): kind for term, kind in found.items() if len(fold(term)) > 2}


def leaked(values: list[str], root: Path = ROOT) -> str | None:
    """The kind of private data that the text holds, if any."""
    once = [unquote_plus(value) for value in values]
    forms = [values, once, [unquote_plus(value) for value in once]]
    text = " | ".join(fold(value) for form in forms for value in form)
    words = set(text.split())
    digits = " ".join(re.sub(r"\D", "", "".join(form)) for form in forms)
    for path in sorted(root.glob("candidates/*/profile.yaml")):
        for term, kind in private_terms(yaml.safe_load(path.read_text(encoding="utf-8"))).items():
            if f" {term} " in f" {text} ":
                return kind
            if kind == "phone" and term.replace(" ", "")[-PHONE_DIGITS:] in digits:
                return kind
            # The first name with any of the others, in any order.
            first, *others = term.split()
            if kind == "name" and first in words and any(len(o) > 2 and o in words for o in others):
                return kind
    return None


def strings(value: object) -> list[str]:
    if isinstance(value, dict):
        return [text for item in value.values() for text in strings(item)]
    if isinstance(value, list):
        return [text for item in value for text in strings(item)]
    return [str(value)]


def problem(call: dict, root: Path = ROOT) -> str | None:
    """Why the call is not allowed, or None."""
    tool, given = call["tool_name"], call["tool_input"]
    if tool in WEB and call.get("agent_type") != RESEARCHER:
        return f"only the {RESEARCHER} agent can use the web"
    if tool in ("Agent", "Task") and given.get("subagent_type") != RESEARCHER:
        return f"the only agent that can be started here is {RESEARCHER}"
    if kind := leaked(strings(given), root):
        return f"it holds private data of the candidate ({kind}); write it without that"
    return None


if __name__ == "__main__":
    if message := problem(json.load(sys.stdin)):
        print(f"Blocked: {message}.", file=sys.stderr)
        raise SystemExit(2)
