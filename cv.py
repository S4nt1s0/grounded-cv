#!/usr/bin/env python3
"""cv-claude-optimizer — CLI for the deterministic steps.

Dispatches to the scripts under scripts/ (ingestion, scoring, rendering, ATS
validation). The reasoning work (building the profile, analyzing the offer, writing
the CV) is done by the Claude Code skills (cv-analyze, cv-optimize), not by this CLI.

Ingestion (Phase 1) is implemented; the other subcommands are stubs until their phase.
`--help` works with the standard library only (no dependencies required).
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

__version__ = "0.1.0"

ROOT = Path(__file__).resolve().parent

# Each stub is replaced in its phase by a call to the real module in scripts/.
_NOT_IMPLEMENTED = (
    "[cv] '{cmd}' is not implemented yet (planned).\n"
    "     It will be added in a later phase."
)


def _stub(cmd: str):
    def run(_args: argparse.Namespace) -> int:
        print(_NOT_IMPLEMENTED.format(cmd=cmd), file=sys.stderr)
        return 2
    return run


# ── Ingestion ────────────────────────────────────────────────────────────────


def _ingest(
    args: argparse.Namespace,
    github_user: str | None = None,
    docs: list[str] | None = None,
    webs: list[str] | None = None,
) -> int:
    """Ingest every given source into raw/. A failing source does not stop the others.

    Returns 0 if everything was ingested, 1 if any source failed, 2 for usage errors.
    """
    # Imported here so that --help needs no third-party packages.
    try:
        from scripts import ingest_doc, ingest_github, ingest_web
        from scripts.lib import io
    except ModuleNotFoundError as exc:
        print(
            f"[cv] missing dependency '{exc.name}'; run: pip install -r requirements.txt",
            file=sys.stderr,
        )
        return 2

    def say(message: str, error: bool = False) -> None:
        # Messages may quote external data: keep them on one line, without escape codes.
        # Flushing keeps each warning next to its source when the output is redirected.
        stream = sys.stderr if error else sys.stdout
        print(f"[cv] {io.clean_line(message)}", file=stream, flush=True)

    try:
        config = io.load_config(ROOT / "config.yaml")
        raw = io.raw_dir(ROOT, args.candidate or config["candidate"])
    except io.ConfigError as exc:
        say(f"error: {exc}", error=True)
        return 2

    jobs = []  # (label, function returning a RawDocument)
    failed = saved = unread = 0
    if github_user is not None:
        options = config["github"]
        jobs.append(
            (
                f"github {github_user}",
                lambda: ingest_github.ingest_github(
                    github_user, options["top_repos"], options["include_forks"]
                ),
            )
        )
    if docs:
        try:
            files, skipped = ingest_doc.expand_paths(docs)
        except OSError as exc:
            say(f"FAILED docs: cannot list the folder: {exc.strerror}", error=True)
            files, skipped, failed = [], [], 1
        for path in skipped:
            say(
                f"NOT PROCESSED {path}: not a supported document (PDF, DOCX, MD, LinkedIn ZIP)",
                error=True,
            )
        unread = len(skipped)
        if not files and not failed:
            say("FAILED docs: no supported documents found", error=True)
            failed = 1
        jobs += [(f"doc {p}", lambda p=p: ingest_doc.ingest_doc(p, ROOT)) for p in files]
    for url in dict.fromkeys(webs or []):
        label = f"web {ingest_web.display_url(url)}"
        jobs.append((label, lambda url=url: ingest_web.ingest_web(url)))

    names: dict[str, str] = {}
    for label, extract in jobs:
        try:
            document = extract()
            if document.name in names:
                raise io.IngestError(
                    f"its output {document.name} was already written by '{names[document.name]}' "
                    "in this run; rename one of them"
                )
            result = io.write_raw(raw, document)
        except io.IngestError as exc:
            failed += 1
            say(f"FAILED {label}: {exc}", error=True)
            continue
        except OSError as exc:
            failed += 1
            say(f"FAILED {label}: cannot write to raw/: {exc.strerror}", error=True)
            continue
        saved += 1
        names[document.name] = label
        say(f"{result.action} {result.path.relative_to(ROOT)} <- {label}")
        if result.archived:
            say(f"  previous version kept in {result.archived.relative_to(ROOT)}")
        if result.previous_origin:
            say(f"  warning: the previous version came from {result.previous_origin}", error=True)
        for warning in result.warnings:
            say(f"  warning: {warning}", error=True)

    say(f"{saved} ingested, {failed} failed, {unread} skipped")
    if failed or unread:
        say(f"to have the unprocessed information considered, {io.MD_HINT}", error=True)
    return 1 if failed else 0


def _split_urls(values: list[str] | None) -> list[str]:
    return [u.strip() for value in values or [] for u in value.split(",") if u.strip()]


def _ingest_all(args: argparse.Namespace) -> int:
    webs = _split_urls(args.webs)
    if args.github_user is None and not args.docs and not webs:
        print(
            "[cv] error: give at least one source: --github-user, --docs or --webs",
            file=sys.stderr,
        )
        return 2
    return _ingest(args, args.github_user, args.docs, webs)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="cv",
        description="Job-tailored CV optimizer (deterministic steps).",
    )
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = p.add_subparsers(dest="command", metavar="<command>")
    sub.required = True

    # ── Ingestion (Phase 1) ───────────────────────────────────────────────────
    candidate_help = "candidate id (default: 'candidate' in config.yaml, then 'default')"

    sp = sub.add_parser("ingest", help="Any mix of GitHub, documents and webs -> raw/")
    sp.add_argument("--github-user", metavar="USER", help="GitHub username")
    sp.add_argument(
        "--docs",
        nargs="+",
        action="extend",
        metavar="PATH",
        help="PDF, DOCX, Markdown or LinkedIn export ZIP files, or folders holding them",
    )
    sp.add_argument(
        "--webs",
        action="append",
        metavar="URLS",
        help="comma-separated URLs (write a comma inside a URL as %%2C)",
    )
    sp.add_argument("--candidate", help=candidate_help)
    sp.set_defaults(func=_ingest_all)

    sp = sub.add_parser("ingest-github", help="GitHub user -> raw/github.md")
    sp.add_argument("username")
    sp.add_argument("--candidate", help=candidate_help)
    sp.set_defaults(func=lambda args: _ingest(args, github_user=args.username))

    sp = sub.add_parser("ingest-doc", help="CV/LinkedIn (pdf|docx|md|zip) -> raw/doc_<name>.md")
    sp.add_argument("path")
    sp.add_argument("--candidate", help=candidate_help)
    sp.set_defaults(func=lambda args: _ingest(args, docs=[args.path]))

    sp = sub.add_parser("ingest-web", help="portfolio URL -> raw/web_<host>_<path>.md")
    sp.add_argument("url")
    sp.add_argument("--candidate", help=candidate_help)
    sp.set_defaults(func=lambda args: _ingest(args, webs=[args.url]))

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
