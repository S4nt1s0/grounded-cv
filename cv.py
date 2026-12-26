#!/usr/bin/env python3
"""cv-claude-optimizer — CLI for the deterministic steps.

Dispatches to the scripts under scripts/ (ingestion, scoring, rendering, search of
keywords). The reasoning work (building the profile, analyzing the offer, writing
the CV) is done by the Claude Code skills (cv, which runs cv-profile, cv-analyze,
cv-optimize, cv-ats and cv-plan), not by this CLI.

`--help` works with the standard library only (no dependencies required).
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

__version__ = "0.1.0"

ROOT = Path(__file__).resolve().parent


def _missing_dependency(exc: ModuleNotFoundError) -> int:
    print(
        f"[cv] missing dependency '{exc.name}'; run: pip install -r requirements.txt",
        file=sys.stderr,
    )
    return 2


def _missing_library(exc: OSError) -> int:
    """WeasyPrint could not load Pango or another system library."""
    print(
        f"[cv] missing system library: {exc}\n[cv] run: sudo apt install libpango-1.0-0 "
        "libpangoft2-1.0-0 libharfbuzz-subset0 fonts-liberation",
        file=sys.stderr,
    )
    return 2


def _say(message: str, error: bool = False) -> None:
    from scripts.lib import io

    # Messages may quote external data: keep them on one line, without escape codes.
    # Flushing keeps each warning next to its source when the output is redirected.
    stream = sys.stderr if error else sys.stdout
    print(f"[cv] {io.clean_line(message)}", file=stream, flush=True)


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
        return _missing_dependency(exc)

    try:
        config = io.load_config(ROOT / "config.yaml")
        raw = io.raw_dir(ROOT, args.candidate or config["candidate"])
    except io.ConfigError as exc:
        _say(f"error: {exc}", error=True)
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
            _say(f"FAILED docs: cannot list the folder: {exc.strerror}", error=True)
            files, skipped, failed = [], [], 1
        for path in skipped:
            _say(
                f"NOT PROCESSED {path}: not a supported document (PDF, DOCX, MD, LinkedIn ZIP)",
                error=True,
            )
        unread = len(skipped)
        if not files and not failed:
            _say("FAILED docs: no supported documents found", error=True)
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
            _say(f"FAILED {label}: {exc}", error=True)
            continue
        except OSError as exc:
            failed += 1
            _say(f"FAILED {label}: cannot write to raw/: {exc.strerror}", error=True)
            continue
        saved += 1
        names[document.name] = label
        _say(f"{result.action} {result.path.relative_to(ROOT)} <- {label}")
        if result.archived:
            _say(f"  previous version kept in {result.archived.relative_to(ROOT)}")
        if result.previous_origin:
            _say(f"  warning: the previous version came from {result.previous_origin}", error=True)
        for warning in result.warnings:
            _say(f"  warning: {warning}", error=True)

    _say(f"{saved} ingested, {failed} failed, {unread} skipped")
    if failed or unread:
        _say(f"to have the unprocessed information considered, {io.MD_HINT}", error=True)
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


# ── Profile ──────────────────────────────────────────────────────────────────


def _print_report(path: Path, report, draft: bool) -> None:
    for problem in report.errors:
        _say(f"{path}:{problem.line}: {problem.message}", error=True)
    for problem in report.stale:
        _say(f"{path}:{problem.line}: stale: {problem.message}", error=True)
    pending = report.blockers if draft else []
    for problem in pending:
        _say(f"{path}:{problem.line}: pending: {problem.message}", error=True)
    for problem in report.warnings:
        if problem not in pending:
            _say(f"{path}:{problem.line}: warning: {problem.message}", error=True)
    for change in report.hand_edits:
        _say(f"hand edit: {change}")
    for change in report.changes:
        _say(f"change: {change}")
    _say(", ".join(f"{name}: {count}" for name, count in report.counts.items()))


def _profile(args: argparse.Namespace, accept: bool = False) -> int:
    """Returns 0 if valid (or accepted), 1 if not, 2 for usage errors."""
    try:
        from scripts.lib import io, profile
    except ModuleNotFoundError as exc:
        return _missing_dependency(exc)
    try:
        config = io.load_config(ROOT / "config.yaml")
        directory = io.raw_dir(ROOT, args.candidate or config["candidate"]).parent
    except io.ConfigError as exc:
        _say(f"error: {exc}", error=True)
        return 2

    draft = accept or args.draft
    shown = (directory / (profile.DRAFT if draft else profile.PROFILE)).relative_to(ROOT)
    copy = None
    try:
        if accept:
            report, copy = profile.accept(directory)
        else:
            report = profile.validate(directory, draft)
    except profile.ProfileError as exc:
        _say(f"FAILED {shown.parent}: {exc}", error=True)
        return 1
    except OSError as exc:
        _say(f"FAILED {exc.filename or shown}: {exc.strerror}", error=True)
        return 1
    _print_report(shown, report, draft)
    if accept and copy is None:
        _say(f"NOT ACCEPTED {shown}: {profile.PROFILE} was not changed", error=True)
        return 1
    if accept:
        _say(f"wrote {shown.parent / profile.PROFILE}, copy kept in {copy.relative_to(ROOT)}")
        return 0
    if report.errors:
        _say(f"INVALID {shown}: {len(report.errors)} errors", error=True)
        return 1
    pending = f", {len(report.blockers)} points pending before it can be accepted"
    _say(f"valid {shown}{pending if draft and report.blockers else ''}")
    return 0


def _profile_facts(args: argparse.Namespace) -> int:
    """List what offer.yaml can cite. Returns 0, 1 if the profile is not valid, 2 usage."""
    try:
        from scripts import fit_score
        from scripts.lib import io, profile
    except ModuleNotFoundError as exc:
        return _missing_dependency(exc)
    try:
        config = io.load_config(ROOT / "config.yaml")
        directory = io.raw_dir(ROOT, args.candidate or config["candidate"]).parent
    except io.ConfigError as exc:
        _say(f"error: {exc}", error=True)
        return 2
    try:
        notes = fit_score.check_profile(directory)
        found, hash8 = profile.load(directory)
    except (fit_score.FitError, profile.ProfileError) as exc:
        _say(f"FAILED {directory.relative_to(ROOT)}: {exc}", error=True)
        return 1
    except OSError as exc:
        _say(f"FAILED {exc.filename or directory}: {exc.strerror}", error=True)
        return 1
    for note in notes:
        _say(f"warning: {note}", error=True)
    _say(f"candidate: {directory.name}")
    _say(f"profile: {profile.PROFILE}@{hash8}")
    for fact in found.facts:
        if fit_score.citable(fact):
            flags = [fact.kind]
            if fact.low:
                flags.append("low confidence")
            if fit_score.repository_only(fact):
                flags.append("only repositories")
            _say(f"{fact.key} [{', '.join(flags)}]")
    return 0


# ── Job offers ───────────────────────────────────────────────────────────────


def _offer_save(args: argparse.Namespace) -> int:
    """Returns 0 if the offer was saved, 1 if it could not be read, 2 for usage errors."""
    try:
        from scripts import ingest_offer, ingest_web
        from scripts.lib import io
    except ModuleNotFoundError as exc:
        return _missing_dependency(exc)
    if args.file is None and args.url is None:
        _say("error: give --file or --url", error=True)
        return 2
    try:
        directory = io.work_dir(ROOT, args.application)
    except io.ConfigError as exc:
        _say(f"error: {exc}", error=True)
        return 2
    label = args.file or ingest_web.display_url(args.url)
    try:
        file = Path(args.file) if args.file else None
        result = ingest_offer.ingest_offer(directory, ROOT, file, args.url)
        header, _ = io.read_raw(result.path)
    except io.IngestError as exc:
        _say(f"FAILED offer {label}: {exc}", error=True)
        return 1
    except OSError as exc:
        _say(f"FAILED offer {label}: {exc.strerror}", error=True)
        return 1
    _say(f"{result.action} {result.path.relative_to(ROOT)} <- {label}")
    _say(f"offer: {result.path.name}@{result.content_sha256[:8]}")
    if result.archived:
        _say(f"  previous version kept in {result.archived.relative_to(ROOT)}")
    if header.get("status") == "partial":
        _say(f"  the offer may be incomplete; {ingest_offer.PASTE_HINT}", error=True)
    for warning in result.warnings:
        _say(f"  warning: {warning}", error=True)
    return 0


def _fit_score(args: argparse.Namespace) -> int:
    """Returns 0 if offer.yaml is valid, 1 if it is not, 2 for usage errors."""
    try:
        from scripts import fit_score
        from scripts.lib import io, profile
    except ModuleNotFoundError as exc:
        return _missing_dependency(exc)
    try:
        directory = io.work_dir(ROOT, args.application)
        shown = (directory / fit_score.ASSESSMENT).relative_to(ROOT)
        result = fit_score.run(directory, ROOT)
    except io.ConfigError as exc:
        _say(f"error: {exc}", error=True)
        return 2
    except (fit_score.FitError, profile.ProfileError) as exc:
        _say(f"FAILED {args.application}: {exc}", error=True)
        return 1
    except OSError as exc:
        _say(f"FAILED {exc.filename or args.application}: {exc.strerror}", error=True)
        return 1
    for problem in result.errors:
        _say(f"{shown}:{problem.line}: {problem.message}", error=True)
    for problem in result.warnings:
        _say(f"{shown}:{problem.line}: warning: {problem.message}", error=True)
    for note in result.notes:
        _say(f"warning: {note}", error=True)
    if result.errors:
        _say(f"INVALID {shown}: {len(result.errors)} errors, no score", error=True)
        return 1
    for line in result.block.split("\n"):
        print(io.clean_line(line))
    report = directory.relative_to(ROOT) / fit_score.REPORT
    _say(f"wrote the score in {report}" if result.report_filled else f"{report} does not exist yet")
    return 0


# ── Rendering ────────────────────────────────────────────────────────────────


def _render_pdf(args: argparse.Namespace) -> int:
    """Returns 0 if the PDF was written, 1 if it could not be, 2 for usage errors."""
    source = Path(args.markdown)
    out = Path(args.out) if args.out else None
    if source.suffix.lower() != ".md" or (out and out.suffix.lower() != ".pdf"):
        print("[cv] error: the input must be a .md file and --out a .pdf file", file=sys.stderr)
        return 2
    if out and out.exists():
        print(f"[cv] error: {out} already exists; --out never replaces a file", file=sys.stderr)
        return 2
    try:
        from scripts import render_pdf
        from scripts.lib import mdparse
    except ModuleNotFoundError as exc:
        return _missing_dependency(exc)
    except OSError as exc:
        return _missing_library(exc)

    try:
        result = render_pdf.render_pdf(source, out)
    except mdparse.CvFormatError as exc:
        for problem in exc.problems:
            _say(f"{source}:{problem.line}: {problem.message}", error=True)
        _say(f"FAILED {source}: not a valid document; see docs/CV_FORMAT.md", error=True)
        return 1
    except render_pdf.RenderError as exc:
        _say(f"FAILED {source}: {exc}", error=True)
        return 1
    except OSError as exc:
        _say(f"FAILED {exc.filename or source}: {exc.strerror}", error=True)
        return 1
    path = result.path
    path = path.relative_to(ROOT) if path.is_relative_to(ROOT) else path
    _say(f"wrote {path} ({result.pages} page{'s' if result.pages != 1 else ''})")
    return 0


# ── ATS review ───────────────────────────────────────────────────────────────


def _ats_check(args: argparse.Namespace) -> int:
    """Returns 0 if the CV was checked, 1 if it could not be, 2 for usage errors."""
    try:
        from scripts import ats_check, fit_score
        from scripts.lib import io, profile
    except ModuleNotFoundError as exc:
        return _missing_dependency(exc)
    try:
        directory = io.work_dir(ROOT, args.application)
        result = ats_check.run(directory, ROOT)
    except io.ConfigError as exc:
        _say(f"error: {exc}", error=True)
        return 2
    except (ats_check.AtsError, fit_score.FitError, profile.ProfileError) as exc:
        _say(f"FAILED {args.application}: {exc}", error=True)
        return 1
    except OSError as exc:
        _say(f"FAILED {exc.filename or args.application}: {exc.strerror}", error=True)
        return 1
    if args.text:
        for version in result.versions:
            _say(f"text of {version.name}:")
            for line in version.text.split("\n"):
                print(io.clean_line(line))
    for line in result.block.split("\n"):
        print(io.clean_line(line))
    for warning in result.warnings:
        _say(f"warning: {warning}", error=True)
    report = directory.relative_to(ROOT) / ats_check.REPORT
    _say(f"wrote it in {report}" if result.report_filled else f"{report} does not exist yet")
    return 0


# ── Versions of a document ────────────────────────────────────────────────────


def _versions(args: argparse.Namespace) -> int:
    """Returns 0 if it was done, 1 if it could not be, 2 for usage errors."""
    try:
        from scripts import versions
        from scripts.lib import io
    except ModuleNotFoundError as exc:
        return _missing_dependency(exc)
    try:
        directory = io.work_dir(ROOT, args.application)
        if args.restore is not None:
            saved, restored = versions.restore(directory, args.document, args.restore)
            _say(f"kept the current one as version {saved}, and restored version {restored}")
            _say(f"run render-pdf to update the PDF of {args.document}.md")
        elif args.save:
            _say(f"{args.document}.md is version {versions.save(directory, args.document)}")
        for number, when in versions.listing(directory, args.document):
            _say(f"version {number}, saved on {when}")
    except io.ConfigError as exc:
        _say(f"error: {exc}", error=True)
        return 2
    except versions.VersionError as exc:
        _say(f"FAILED {args.application}: {exc}", error=True)
        return 1
    except OSError as exc:
        _say(f"FAILED {exc.filename or args.application}: {exc.strerror}", error=True)
        return 1
    return 0


# ── Report ───────────────────────────────────────────────────────────────────


def _report_pdf(args: argparse.Namespace) -> int:
    """Returns 0 if report.pdf was written, 1 if it could not be, 2 for usage errors."""
    try:
        from scripts import action_plan, ats_check, fit_score, render_pdf, report
        from scripts.lib import io, profile
    except ModuleNotFoundError as exc:
        return _missing_dependency(exc)
    except OSError as exc:
        return _missing_library(exc)
    try:
        directory = io.work_dir(ROOT, args.application)
        result = report.run(directory, ROOT)
    except io.ConfigError as exc:
        _say(f"error: {exc}", error=True)
        return 2
    except (
        report.ReportError, fit_score.FitError, ats_check.AtsError, profile.ProfileError,
        render_pdf.RenderError,
    ) as exc:  # fmt: skip
        _say(f"FAILED {args.application}: {exc}", error=True)
        return 1
    except OSError as exc:
        _say(f"FAILED {exc.filename or args.application}: {exc.strerror}", error=True)
        return 1
    shown = directory.relative_to(ROOT) / action_plan.PLAN
    for problem in result.errors:
        _say(f"{shown}:{problem.line}: {problem.message}", error=True)
    if result.errors:
        _say(f"INVALID {shown}: {len(result.errors)} errors, no report", error=True)
        return 1
    for warning in result.warnings:
        _say(f"warning: {warning}", error=True)
    if result.plan:
        _say(f"score today: {report.points(result.score)}")
        for name, track in result.plan.tracks.items():
            _say(
                f"{name} plan: {track.hours} hours, cost {track.cost}; hypothetical score "
                f"{report.points(track.effect.short)} after the short term, "
                f"{report.points(track.effect.full)} after everything"
            )
    _say(f"wrote {result.path.relative_to(ROOT)} ({result.pages} pages)")
    return 0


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

    # ── Profile (Phase 3A) ────────────────────────────────────────────────────
    sp = sub.add_parser("profile-validate", help="Check profile.yaml against raw/")
    sp.add_argument("--candidate", help=candidate_help)
    sp.add_argument(
        "--draft", action="store_true", help="check profile.draft.yaml and compare both profiles"
    )
    sp.set_defaults(func=_profile)

    sp = sub.add_parser("profile-accept", help="Replace profile.yaml with the checked draft")
    sp.add_argument("--candidate", help=candidate_help)
    sp.set_defaults(func=lambda args: _profile(args, accept=True))

    # ── Fit analysis (Phase 3B) ───────────────────────────────────────────────
    sp = sub.add_parser("profile-facts", help="List the facts of the profile that can be cited")
    sp.add_argument("--candidate", help=candidate_help)
    sp.set_defaults(func=_profile_facts)

    application_help = "folder name in applications/, e.g. acme-backend"
    sp = sub.add_parser("offer-save", help="Job offer -> applications/<id>/work/offer.md")
    sp.add_argument("--application", required=True, metavar="ID", help=application_help)
    sp.add_argument("--file", metavar="PATH", help="PDF, DOCX, Markdown or text file")
    sp.add_argument(
        "--url", help="public page of the offer; with --file it is only recorded, not visited"
    )
    sp.set_defaults(func=_offer_save)

    sp = sub.add_parser("fit-score", help="Check offer.yaml, calculate the score, fill the report")
    sp.add_argument("--application", required=True, metavar="ID", help=application_help)
    sp.set_defaults(func=_fit_score)

    # ── Rendering (Phase 2) ───────────────────────────────────────────────────
    sp = sub.add_parser("render-pdf", help="cv.md or cover_letter.md -> PDF (ATS-friendly)")
    sp.add_argument("markdown", help="CV or letter in the format of docs/CV_FORMAT.md")
    sp.add_argument("--out", metavar="PDF", help="new output file (default: next to the .md)")
    sp.set_defaults(func=_render_pdf)

    # ── ATS review (Phase 5) ──────────────────────────────────────────────────
    sp = sub.add_parser("ats-check", help="Look for the keywords of the offer in the CV PDFs")
    sp.add_argument("--application", required=True, metavar="ID", help=application_help)
    sp.add_argument("--text", action="store_true", help="also print the text of each PDF")
    sp.set_defaults(func=_ats_check)

    # ── Changes to a document (Phase 7) ───────────────────────────────────────
    sp = sub.add_parser("versions", help="List, save or restore the versions of a .md document")
    sp.add_argument("--application", required=True, metavar="ID", help=application_help)
    sp.add_argument("--document", required=True, choices=("cv", "cv_ats", "cover_letter"))
    group = sp.add_mutually_exclusive_group()
    group.add_argument("--save", action="store_true", help="keep a copy of the current one")
    group.add_argument("--restore", type=int, metavar="N", help="put version N back")
    sp.set_defaults(func=_versions)

    # ── Report (Phase 6) ──────────────────────────────────────────────────────
    sp = sub.add_parser("report-pdf", help="Fit, ATS review and action plan -> report.pdf")
    sp.add_argument("--application", required=True, metavar="ID", help=application_help)
    sp.set_defaults(func=_report_pdf)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
