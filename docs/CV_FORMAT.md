# `cv.md` and `cover_letter.md` format

`cv.md` is the **canonical intermediate representation** of the CV: a structured Markdown
document that Claude generates (skill `cv-optimize`) and that `python cv.py render-pdf` converts
to an ATS-friendly PDF. It is hand-editable and version-friendly.

The parser (`scripts/lib/mdparse.py`) is strict. The render never adds, fixes or drops content:
anything not described here is an error with its line number, and no PDF is written.
Full sample: [`examples/cv.example.md`](../examples/cv.example.md).

## 1. YAML header (required)

At the top, between `---` lines:

```yaml
---
name: Jane Doe
headline: Senior Backend Engineer
email: jane.doe@example.com
phone: "+34 600 000 000"
location: Example City, Spain
links:
  - label: Portfolio
    url: https://jane-doe.example.com
lang: en
region: eu
---
```

| Key | Required | Notes |
|---|---|---|
| `name`, `email` | yes | |
| `lang` | yes | `en` or `es`: language of the document |
| `region` | yes | `eu` (A4 page) or `us` (Letter page) |
| `headline`, `phone`, `location` | no | |
| `links` | no | each one needs `label` and a complete http/https `url` |
| `style` | no | look of the PDF, see below |
| `omit` | no | `experience`, `education` or both, separated by a comma: required sections that the candidate wants to leave out |

- Do not leave empty keys: remove them.
- Quote values that contain ` #` or start with `&`, `*` or `!`; YAML would drop part of them.
  Comments are only allowed on their own line.

### `style`

Every key is optional. Without them, the PDF has its normal look. It never changes the text, and there is always one column.

```yaml
style:
  font: serif          # sans (normal) | serif
  size: 10             # 9 to 12 points, of the text; headings change in proportion. Normal: 10.5
  spacing: compact     # compact | normal | relaxed
  margins: 15          # 10 to 25 millimeters. Normal: 18
  header: center       # left (normal) | center: name and contact details
  accent: "#1F4E8C"    # color of the name and the section titles, in quotes, dark enough to be read
```

## 2. Sections (`##`)

Titles are written in the language of `lang` and printed as written. Sections are printed in the
order of the file; the recommended one is the order of this table. They cannot be repeated.

| Section | Titles in English | Titles in Spanish | Content |
|---|---|---|---|
| Summary | Summary, Professional Summary | Resumen, Resumen profesional, Perfil, Perfil profesional | one paragraph (2–4 sentences) |
| **Experience** (required) | Experience, Work Experience, Professional Experience | Experiencia, Experiencia profesional, Experiencia laboral | entries |
| **Education** (required) | Education | Educación, Formación, Formación académica | entries |
| Skills | Skills, Technical Skills | Habilidades, Competencias, Aptitudes | bullets |
| Projects | Projects | Proyectos | entries |
| Certifications | Certifications | Certificaciones | bullets |
| Languages | Languages | Idiomas | bullets |

## 3. Entries (`###`)

```markdown
### Senior Backend Engineer — Fictional Payments Ltd
<!-- location: Remote | start: 2021-03 | end: present -->
- Cut the API p99 latency by **40%** by redesigning the caching layer.
```

- **Title:** `Role — Company` or `Degree — Institution`, with exactly one ` — ` (em dash between
  spaces). In Projects, just the name of the project.
- **Metadata:** an optional one-line comment right after the title. It **is printed** under it.
  - Experience and Education: `location`, `start`, `end`, all optional. Missing data is left out,
    never invented. Dates are `YYYY-MM` or `YYYY`; `end: present` marks the current role. They are
    printed as `03/2021 – Present | Remote` (`Actualidad` in Spanish).
  - Projects: `url` (http/https).
  - Values are plain text and cannot contain `|`.
- **Bullets:** optional. They describe achievements with impact and metrics, taken only from
  `profile.yaml`.

## 4. Text

- Bullets start with `- `, without indentation. A bullet or paragraph may continue on the next
  lines, which are joined with a space.
- Inline format: `**bold**` and `[text](url)`, with an http, https or mailto URL (write
  parentheses in it as `%28` and `%29`).
- A backslash makes the next punctuation character literal: `\*`, `\_`, `\[`.
- HTML is not interpreted: it is printed as literal text.
- Not supported: tables, images, numbered or nested lists, italics, code, quotes, other comments,
  and control or invisible characters.

In Skills, start each bullet with its category in bold:

```markdown
- **Languages:** Python, Go, SQL
```

## 5. Cover letter (`cover_letter.md`)

The same parser and command, with the same rules for the header (section 1) and the text (section 4).
Full sample: [`examples/cover_letter.example.md`](../examples/cover_letter.example.md).

- **Header:** `document: letter` is required; without it, the file is read as a CV. Three more optional keys,
  printed in this order after the contact details, as written: `date`, `recipient` and `subject` (in bold).
- **Body:** only paragraphs, separated by blank lines. No headings, bullets or comments. The greeting, the
  farewell and the signature are paragraphs too.

## 6. PDF

One column, a common embedded font, selectable text, and contact details in the body of the
document, not in the page header or footer.
