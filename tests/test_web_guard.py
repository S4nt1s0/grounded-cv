"""The hook that keeps the web away from the profile. Fictitious data, no network."""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

import cv

PROJECT = Path(cv.__file__).parent
HOOK = PROJECT / ".claude/hooks/web_guard.py"
spec = importlib.util.spec_from_file_location("web_guard", HOOK)
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)

PROFILE = {
    "contact": {
        "name": {"value": "José Pérez"},
        "email": {"value": "jpp90@example.com"},
        "phone": {"value": "+34 600 000 000"},
        "links": [{"label": "GitHub", "url": "https://github.com/jperez-dev"}],
    },
    "experience": [{"company": "Example Technologies (EXTEC)"}],
}


@pytest.fixture
def home(tmp_path):
    path = tmp_path / "candidates" / "me" / "profile.yaml"
    path.parent.mkdir(parents=True)
    path.write_text(yaml.safe_dump(PROFILE), encoding="utf-8")
    return tmp_path


def search(query, tool="WebSearch", key="query", agent="cv-researcher"):
    return {"tool_name": tool, "tool_input": {key: query}, "agent_type": agent}


def test_only_the_researcher_uses_the_web(home):
    assert guard.problem(search("free nmap course"), home) is None
    assert guard.problem(search("https://nmap.org/book/", "WebFetch", "url"), home) is None
    for agent in (None, "Explore"):
        assert "only the cv-researcher" in guard.problem(search("nmap", agent=agent), home)
    other = {"tool_name": "Agent", "tool_input": {"subagent_type": "Explore", "prompt": "hi"}}
    assert "only agent" in guard.problem(other, home)


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("courses for Jose Perez", "name"),
        ("https://x.example/?q=jos%C3%A9+p%C3%A9rez", "name"),
        ("write to JPP90@example.com", "email"),
        ("call 0034600000000", "phone"),
        ("call 600 000 000", "phone"),
        ("https://x.example/?q=600%20000%20000", "phone"),
        ("Pérez, José", "name"),
        ("https://x.example/?q=jos%25C3%25A9%2520p%25C3%25A9rez", "name"),
        ("J\u200bosé Pérez", "name"),
        ("jpp90 profiles", "email"),
        ("repositories of jperez-dev", "personal link"),
        ("see github.com/jperez-dev", "personal link"),
        ("training for people from extec", "employer"),
        ("Example-Technologies reviews", "employer"),
    ],
)
def test_private_data_is_blocked(home, text, kind):
    assert f"({kind})" in guard.problem(search(text), home)
    start = {
        "tool_name": "Agent",
        "tool_input": {"subagent_type": "cv-researcher", "prompt": f"Find this: {text}"},
    }
    assert f"({kind})" in guard.problem(start, home)


@pytest.mark.parametrize("text", ["José Saramago", "600 hours in 2026", "GitHub Actions course", "nmap 90"])
def test_similar_searches_are_allowed(home, text):
    assert guard.problem(search(text), home) is None


def test_exit_code():
    call = json.dumps(search("nmap", agent=None)).encode()
    run = subprocess.run([sys.executable, HOOK], input=call, capture_output=True)
    assert run.returncode == 2 and b"only the cv-researcher" in run.stderr


@pytest.mark.parametrize("skill", ["cv", "cv-plan"])
def test_skills_with_the_web_have_the_guard(skill):
    text = (PROJECT / f".claude/skills/{skill}/SKILL.md").read_text(encoding="utf-8")
    header = yaml.safe_load(text.split("---")[1])
    (entry,) = header["hooks"]["PreToolUse"]
    assert set(entry["matcher"].split("|")) == {"WebSearch", "WebFetch", "Agent", "Task"}
    command = entry["hooks"][0]["command"]
    assert "web_guard.py" in command and command.endswith("|| exit 2")
    assert "mcp__*" in header["disallowed-tools"]
