# `cv.md` format

`cv.md` is the **canonical intermediate representation** of the CV: a structured Markdown
document that Claude generates (skill `cv-optimize`) and that the rendering scripts convert
to PDF (ATS-friendly) and DOCX. It is hand-editable and version-friendly.

The format is designed to be **ATS-safe**: a single column, standard section titles, no
layout tables, and no icons for meaningful text. Metadata that should not be printed as
regular text (dates, the location of a role) goes in **HTML comments** `<!-- ... -->`,
which the parser reads and the human reader does not see.

## Structure

### 1. YAML front-matter (required)

Placed at the top, between `---`. Holds contact details and render metadata.

```yaml
---
name: Jane Doe
headline: Senior Backend Engineer          # tagline under the name
email: jane@example.com
phone: "+34 600 000 000"
location: Madrid, Spain
links:
  - label: GitHub
    url: https://github.com/janedoe
  - label: LinkedIn
    url: https://linkedin.com/in/janedoe
lang: en                                    # "es" | "en" — document language
region: eu                                  # "eu" | "us" — regional convention
---
```

### 2. Sections (`##` headings)

Order is meaningful (it is preserved in the render). Canonical titles use English as the
internal key; the skill translates them to the chosen `lang` when writing the content, but
the parser recognizes them by position/order, not by the exact literal. Supported sections,
in the recommended order:

1. `## Summary` — one paragraph (2–4 sentences).
2. `## Experience` — see the sub-format below.
3. `## Education` — same sub-format as Experience.
4. `## Skills` — bullets grouped by category in **bold**.
5. `## Projects` — optional.
6. `## Certifications` — optional, bullets.
7. `## Languages` — optional, bullets.

### 3. Experience / Education sub-format

Each entry is an `###` with the pattern **`Role — Company`** (or `Degree — Institution`),
followed by an HTML comment line with the metadata and then the achievement bullets:

```markdown
### Senior Backend Engineer — Acme Corp
<!-- location: Remote | start: 2021-03 | end: present -->
- Cut the API p99 latency by 40% by redesigning the caching layer.
- Led the migration of 12 microservices to FastAPI with zero downtime.

### Backend Engineer — Foo Inc
<!-- location: Madrid | start: 2018-01 | end: 2021-02 -->
- Built the ingestion pipeline that processes 5M events/day.
```

- `start` / `end`: `YYYY-MM` format (or `YYYY`). Use `end: present` for the current role.
- Bullets describe **achievements with impact and metrics**, derived only from facts in the
  `profile.yaml` (never invented).

### 4. Skills

```markdown
## Skills
- **Languages:** Python, Go, SQL
- **Frameworks:** Django, FastAPI
- **Cloud/DevOps:** AWS, Docker, Terraform, CI/CD
```

### 5. Projects (optional)

```markdown
## Projects
### project-name
<!-- url: https://github.com/janedoe/project -->
- What it is and which problem it solves, with the stack and the outcome.
```

### 6. Certifications / Languages (optional)

```markdown
## Certifications
- AWS Certified Solutions Architect — Amazon (2023)

## Languages
- Spanish (native)
- English (C1)
```

## Rules the render must enforce (later phases)

- Single column; no layout tables.
- Contact details in the document body, **not** in the PDF header/footer (ATS parsers
  sometimes do not read header/footer).
- Standard font; text always **selectable** (never text as an image).
- Section keys are translated according to `lang`; the reference sample is in
  [`examples/cv.example.md`](../examples/cv.example.md).
