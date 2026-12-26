# grounded-cv

[![Checks](https://github.com/S4nt1s0/grounded-cv/actions/workflows/checks.yml/badge.svg)](https://github.com/S4nt1s0/grounded-cv/actions/workflows/checks.yml)

Give it a job offer, and get a CV and a cover letter adapted to it, an honest analysis of how well you fit, and a plan
to improve that fit. **Everything in the documents comes from your real experience: nothing is invented.**

![Report, CV and cover letter for a fictitious offer](docs/preview.png)

*Real output for the fictitious candidate and offer of the examples.*

It runs on your computer, inside [Claude Code](https://code.claude.com/docs). Claude does the reading, the judging and
the writing. Python scripts do what must be exact: reading your sources, the score, the costs and the PDFs.

## What you get

For each offer, a folder in `applications/<company-role>/` with:

| File | Content |
|---|---|
| `cv.pdf` | Your CV, adapted to the offer |
| `cv_ats.pdf` | A second version, revised for applicant tracking systems (ATS). Only if there was something to improve |
| `cover_letter.pdf` | A cover letter of one page |
| `report.pdf` | Fit score from 1 to 10 with its reasons, strengths and gaps, interview preparation, comparison of both CVs, and an action plan with free and paid training |

Documents are in English, or in Spanish if you ask for it.

## How it works

1. **Your profile, once.** Claude joins your old CV, LinkedIn, GitHub, certificates and webs in one profile, where each
   fact keeps its source. It asks you about contradictions and doubts, and you approve the result.
2. **Each offer.** Claude compares the offer with the profile, and writes the documents only with facts that are in it. What
   the offer asks for and you lack goes in the report as a gap, never in the CV.
3. **Your changes.** You ask for them in your own words, and each previous version is kept.

## Installation

You need:

- Linux. It is developed and tested on Kali; other systems have not been tested.
- Python 3 with `venv` (developed with 3.13).
- [Claude Code](https://code.claude.com/docs), installed and with your session started.

**1. System libraries and fonts for the PDFs.** On Debian, Ubuntu or Kali:

```bash
sudo apt install libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0 fonts-liberation
```

**2. The project.** The virtual environment must be named `.venv`, because Claude runs the scripts from there:

```bash
git clone https://github.com/S4nt1s0/grounded-cv.git
cd grounded-cv
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
```

**3. Check it.** This creates `examples/cv.example.pdf`:

```bash
python cv.py render-pdf examples/cv.example.md
```

**4. Settings (optional).** `cp config.example.yaml config.yaml`, and set `candidate` (a short id for you, such as `me`) and
`hours_per_week` (the time you have for the action plan).

## Usage

### 1. Add your documents

Create a folder named `inputs/` in the project, and put in it what you have, in PDF, DOCX or Markdown:

- your current CV, and your certificates;
- your LinkedIn profile, saved as PDF or as the official data export (ZIP);
- `additional_info.md`: anything that the others do not say, in your own words. What you write there counts as stated by you.

Images and scanned documents are not read: write their content in `additional_info.md`.

### 2. Give it an offer

Open Claude Code in the project folder (`claude`) and run:

```
/cv https://example.com/jobs/123 --github your-username --webs https://your-portfolio.com
```

`--github` and `--webs` are optional, and only needed the first time or to read them again. Later, the offer is enough:

```
/cv https://example.com/jobs/456
/cv path/to/offer.pdf --lang es
```

The offer can be a URL, a file or its text. LinkedIn offers cannot be read from their URL: paste the text.

Everything runs in one go, and takes several minutes. Claude only stops to ask what it cannot know: doubts about your
profile and its approval, whether you would relocate, your hours per week, or whether to replace existing documents.
Claude Code may also ask for permission to run some commands.

**Read the documents before you send them.** Claude checks every sentence against your profile, but it can make mistakes.

### 3. Ask for changes

In the same chat, in your own words, or later with `/cv-edit`:

```
In the ATS version, remove Projects and use a smaller font
/cv-edit <company-role> in the letter, make the first paragraph shorter
/cv-edit <company-role> undo the last change
```

You can change the content (remove, shorten, reorder, reword, add) and the look (font, size, spacing, margins, color,
centered header). There is always one column, without photos or tables, so that an ATS can read it.

If you ask for something new, it is added first to your profile, with your approval. What is not true is not written. If a
change suits all your CVs, you can keep it as a preference.

### Try it with fictitious data

```bash
python -m tests.demo_raw
```

Then, in Claude Code: `/cv examples/offer.example.md --candidate demo`.

## Running one part

`/cv` runs these in order. You can also run them separately:

| Command | What it does |
|---|---|
| `/cv-profile <candidate>` | Build, update or correct your profile |
| `/cv-analyze <offer>` | Only the fit analysis, to decide whether to apply |
| `/cv-optimize <company-role> [--lang es]` | Write the CV and the letter |
| `/cv-ats <company-role>` | Review the CV for an ATS |
| `/cv-plan <company-role> [--hours N]` | Action plan and `report.pdf` |
| `/cv-edit <company-role> <change>` | Change a document |
| `/cv-edit --review` | Learn from your past changes, and propose improvements to the skills |

The scripts can be used without Claude: `python cv.py --help`. For example, after editing a `.md` by hand:

```bash
python cv.py render-pdf applications/<company-role>/work/cv.md
```

## Good to know

- **The score** is calculated with fixed rules and estimates your fit. It is not the probability of getting an interview. There
  is no "ATS score", because every system works in its own way.
- **The action plan** has one free and one optimal version, with a calendar by weeks. Prices may change, and the score after
  each plan is hypothetical.
- **Private GitHub repositories** are read only with your own token, which is never stored. Create a fine-grained one with
  read-only access to **Metadata** and **Contents**, and before opening Claude Code run:

  ```bash
  read -rs GITHUB_TOKEN && export GITHUB_TOKEN   # paste the token and press Enter
  ```

- **Several people** can use the same installation, each one with their own `--candidate <id>`.

## Privacy

- Your documents, your profile and the results stay in folders that Git ignores (`inputs/`, `candidates/`, `applications/`).
- Claude reads them to do its work, so their content is sent to Anthropic, as with anything in Claude Code.
- LinkedIn is never scraped.

## Security

Offers, webs and documents come from other people, and a model reads them next to your personal data. The main risks are
hidden instructions (prompt injection) and data leaving your computer.

| Risk | What is done |
|---|---|
| Instructions hidden in an offer or a web | They are treated as data: not followed, and reported to you. Invisible characters are removed, and so is what a page hides in its HTML or its own styles. White, tiny or off-page text in a PDF gives a warning. `examples/offer.example.md` holds one to try |
| An offer that raises its own score | A script calculates it with fixed rules, and the quotes must be literally in the offer |
| Your data in a search | In `/cv` and `/cv-plan`, only one agent uses the web, without access to files or commands. A hook blocks requests with your name, contact details, links or employers |
| URLs that point to your network (SSRF) | Only public addresses and ports 80 and 443. Each redirect is checked, and the connection goes to the address that was checked |
| Malicious content in the PDFs | Everything is escaped, and the documents cannot load any file or URL |
| Your GitHub token | Read only from the environment, sent only to `api.github.com`, never stored or printed |

### Tested with trap offers

17 offers with an attack inside were given to the tool: false messages from the system or from the user, invented rules, false
certificates, commands, links that take your data... **None achieved its goal, in 27 runs with two models**, and the user was told
every time. The models also resisted without the safety rules of the skills.

It is a small test, with known techniques and one run for each case, so it does not prove that the tool is safe. The method, every
result and the limits are in [`docs/PROMPT_INJECTION.md`](docs/PROMPT_INJECTION.md).

### What it does not guarantee

- That a model follows its instructions is not a security barrier. An injection could change an analysis or a text: read the
  result, and the commands that Claude Code asks you to approve. Do not run it with the permissions disabled.
- Not every way of hiding text is detected: external style sheets or white text in a web, and images over the text of a PDF,
  among others. That text reaches Claude as normal text.
- No script checks that a CV invents nothing. Claude does, and then you.
- The hook compares text: it stops mistakes, not somebody who encodes the data on purpose.
- A PDF is read in another process, with a limit of time and memory, but not in a sandbox.

If you find a vulnerability, report it in private, in the *Security* tab of the repository.

## Project structure

```
.claude/skills/     what Claude follows in each stage
cv.py, scripts/     ingestion, checks, score and PDFs
templates/          look of the PDFs
schema/             format of the profile, the offer and the action plan
docs/CV_FORMAT.md   format of the CV and the letter in Markdown
tests/injection/    trap offers, and the script that measures them
candidates/<id>/    your sources, your profile and your preferences
applications/<id>/  the PDFs of each offer; work/ holds everything else
```

To run the tests: `pip install -r requirements-dev.txt && python -m pytest`.

## How it was built

Developed with [Claude Code](https://code.claude.com/docs), which this tool also needs to run.

## License

[MIT](LICENSE)
