# cv-claude-optimizer

A personal CLI tool to **analyze your fit** for a job offer and **generate an optimized
CV** (EN/ES) plus a cover letter, from your old CV, LinkedIn, GitHub, and portfolios. The
reasoning is done by Claude inside Claude Code (skills + scripts); the deterministic parts
(ingestion, PDF/DOCX rendering, ATS validation) are handled by Python scripts.

## Two-step architecture

1. **Canonical profile** (`candidates/<id>/profile.yaml`): built once by aggregating all
   your sources. It is the single source of truth. **Nothing that is not in it may appear
   in a CV** (anti-hallucination guardrail).
2. **Per offer**: `/cv-analyze` produces the fit dossier (1–10 score, gaps, role info,
   interview prep) and `/cv-optimize` generates the tailored CV plus cover letter.

## Status

**Phase 0 (scaffolding) complete.** See the roadmap and the per-phase verification in
[`docs/PLAN.md`](docs/PLAN.md). The intermediate CV format is documented in
[`docs/CV_FORMAT.md`](docs/CV_FORMAT.md).

## Getting started

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp config.example.yaml config.yaml   # config.yaml is personal (gitignored)
python cv.py --help
```

> Candidate data (`candidates/`, `applications/`, `inputs/`, `raw/`) and real/generated
> CVs are excluded by `.gitignore` and are never committed.
