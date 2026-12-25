# Roadmap — cv-claude-optimizer

A personal CLI tool to analyze fit for a job offer and generate an optimized CV (EN/ES)
plus a cover letter, using Claude (inside Claude Code) as the reasoning engine and Python
scripts for the deterministic parts. Full architecture and detail: see `README.md`,
`docs/CV_FORMAT.md`, and the schemas under `schema/`.

Guiding principle: the **canonical profile** (`profile.yaml`) as the single source of
truth + an **anti-hallucination guardrail** (a CV may only assert facts present in the
profile).

## Phases

- [x] **Phase 0 — Scaffolding**
  - Directory structure, `requirements.txt`, `.gitignore`, `config.example.yaml`,
    `schema/*.yaml`, `cv.py` (dispatcher with stubs), `docs/CV_FORMAT.md` +
    `examples/cv.example.md`, `README.md`, this `docs/PLAN.md`.
  - **Verification:** `python cv.py --help` lists the subcommands without error and with no
    external dependencies; `git check-ignore -q candidates/x inputs/cv.pdf config.yaml`
    confirms PII/secrets are excluded; `examples/cv.example.md` conforms to
    `docs/CV_FORMAT.md`.

- [ ] **Phase 1 — Ingestion**
  - `scripts/ingest_github.py`, `scripts/ingest_doc.py`, `scripts/ingest_web.py` +
    `scripts/lib/io.py`. They populate `candidates/<id>/raw/`.
  - **Verification:** `python cv.py ingest-github <user> --candidate test` creates
    `candidates/test/raw/github.md` with real repos; `ingest-doc` on a sample PDF/DOCX
    produces readable text in `raw/`.

- [ ] **Phase 2 — Rendering**
  - ATS templates (`templates/cv_ats.html` + `.css`), `scripts/render_pdf.py`,
    `scripts/render_docx.py`, `scripts/lib/mdparse.py`.
  - **Verification:** `python cv.py render-pdf examples/cv.example.md` produces a
    single-column PDF with **selectable text**; `render-docx` produces a `.docx` that opens
    correctly in Word/LibreOffice with the expected styles.

- [ ] **Phase 3 — Skill `cv-analyze` (analysis and feedback)**
  - `.claude/skills/cv-analyze/SKILL.md`, `scripts/fit_score.py`, the 1–10 rubric, and the
    structure of `fit_report.md` (score + breakdown, gaps, role info, interview prep).
  - **Verification:** `/cv-analyze` with a sample `profile.yaml` and a pasted offer produces
    a `fit_report.md` with a justified 1–10 score, honest gaps, role info, and a coherent
    interview-prep plan.

- [ ] **Phase 4 — Skill `cv-optimize` (generation)**
  - `.claude/skills/cv-optimize/SKILL.md`: writing `cv.md` + `cover_letter.md` with language
    `es`/`en`, anti-hallucination rules, wired to the Phase 2 rendering.
  - **Verification:** `/cv-optimize --lang es` and `--lang en` produce `cv.md`,
    `cover_letter.md`, and their PDF/DOCX correctly in each language, using only facts from
    the profile.

- [ ] **Phase 5 — ATS validation**
  - `scripts/ats_check.py` + integration into the skills.
  - **Verification:** `python cv.py ats-check --application <dir>` reports keyword coverage
    and 0 missing must-haves in the test case; the PDF has selectable text.

- [ ] **Phase 6 — Polish**
  - Simultaneous dual language, configurable length/sector, regional convention (eu/us).
  - **Verification:** key anti-hallucination test — an offer keyword absent from the profile
    is **not** asserted in the CV and does appear as a gap in `fit_report.md`.

## MVP

Minimum useful MVP = Phases 0–4: delivers fit analysis + a tailored CV in PDF/DOCX.
