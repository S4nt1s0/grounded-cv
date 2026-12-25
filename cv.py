#!/usr/bin/env python3
"""cv-claude-optimizer — CLI for the deterministic steps.

Dispatches to the scripts under scripts/ (ingestion, scoring, rendering, ATS
validation). The reasoning work (building the profile, analyzing the offer, writing
the CV) is done by the Claude Code skills (cv-analyze, cv-optimize), not by this CLI.

Phase 0: subcommands are registered as stubs. They are implemented in later phases.
`--help` works with the standard library only (no dependencies required).
"""
from __future__ import annotations

import argparse
import sys

__version__ = "0.0.0"

# Each stub is replaced in its phase by a call to the real module in scripts/.
_NOT_IMPLEMENTED = (
    "[cv] '{cmd}' is not implemented yet (Phase 0: scaffolding only).\n"
    "     It will be added in the matching phase of the roadmap (docs/PLAN.md)."
)


def _stub(cmd: str):
    def run(_args: argparse.Namespace) -> int:
        print(_NOT_IMPLEMENTED.format(cmd=cmd), file=sys.stderr)
        return 2
    return run


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="cv",
        description="Job-tailored CV optimizer (deterministic steps).",
    )
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = p.add_subparsers(dest="command", metavar="<command>")
    sub.required = True

    # ── Ingestion (Phase 1) ───────────────────────────────────────────────────
    sp = sub.add_parser("ingest-github", help="GitHub user -> raw/github.md")
    sp.add_argument("username")
    sp.add_argument("--candidate", default="default")
    sp.set_defaults(func=_stub("ingest-github"))

    sp = sub.add_parser("ingest-doc", help="CV/LinkedIn (pdf|docx) -> raw/<source>.txt")
    sp.add_argument("path")
    sp.add_argument("--candidate", default="default")
    sp.set_defaults(func=_stub("ingest-doc"))

    sp = sub.add_parser("ingest-web", help="portfolio URL -> raw/web_<host>.txt")
    sp.add_argument("url")
    sp.add_argument("--candidate", default="default")
    sp.set_defaults(func=_stub("ingest-web"))

    # ── Fit scoring (Phase 3) ─────────────────────────────────────────────────
    sp = sub.add_parser("fit-score", help="Quantitative profile-vs-offer coverage -> JSON")
    sp.add_argument("--candidate", default="default")
    sp.add_argument("--application", required=True)
    sp.set_defaults(func=_stub("fit-score"))

    # ── Rendering (Phase 2) ───────────────────────────────────────────────────
    sp = sub.add_parser("render-pdf", help="cv.md -> cv.pdf (ATS-friendly)")
    sp.add_argument("markdown")
    sp.add_argument("--out")
    sp.set_defaults(func=_stub("render-pdf"))

    sp = sub.add_parser("render-docx", help="cv.md -> cv.docx")
    sp.add_argument("markdown")
    sp.add_argument("--out")
    sp.set_defaults(func=_stub("render-docx"))

    # ── ATS validation (Phase 5) ──────────────────────────────────────────────
    sp = sub.add_parser("ats-check", help="Keyword coverage and structure checks")
    sp.add_argument("--application", required=True)
    sp.set_defaults(func=_stub("ats-check"))

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
