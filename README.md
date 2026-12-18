# GigFlow

[![ci](https://github.com/adnanzaki619/gigflow/actions/workflows/ci.yml/badge.svg)](https://github.com/adnanzaki619/gigflow/actions/workflows/ci.yml)

A human-in-the-loop job application agent. It reads a posting, checks the fit, proposes
changes to a resume, drafts form answers from texts you approved before, and shows you
the result. **Nothing is submitted without a human click:** the agent never sends an
application. It fills application forms, but it stops before every submit, password,
CAPTCHA, consent box and file picker, and every change to a document is a proposal that
you accept or reject first.

I built it for my own job search, so it is shaped by a real workflow: one person, a few
resume variants, a private "kit" of true facts, and a rule that every claim in a resume or
an answer must trace back to that kit.

## What it does

| Step | Command | What happens |
| --- | --- | --- |
| Discover | `gigflow discover` | Reads the public job-board APIs of Greenhouse, Ashby and Lever, JazzHR boards, the SmartRecruiters posting API and Workday career sites (and careers pages with schema.org `JobPosting` data, and, experimental, the Hacker News "Who is hiring" thread) for the companies of a discovery file; keeps the posts that match the targets (role, level, place and visa, no clearance), skips what the tracker or database already holds, runs the fit check on the most likely ones (a limit per run, earlier results reused) and writes a ranked Markdown list (fit, then the kind priority of the file, then date). Excluded industries / employers of the file (by name, by the industry of a company entry, or by words in a company name) are never read or listed; the run summary counts them. Pay is read and flagged, never filtered; a "startup / growth" mark comes from the file or the a16z portfolio board. Before a kept post is fit-checked or listed, a liveness check drops it if its source says it is closed, its closing date has passed, or its own page is gone. `--recheck <list>` checks older lists and marks closed posts. robots.txt and every refusal are respected. |
| Intake | `gigflow intake <url>` | Saves the posting and makes a job folder and a database row. No model call. |
| Fit | `gigflow fit <job>` | One model call: eligibility, best resume variant, fit, keyword table. |
| Proposals | `gigflow propose <job>` | One model call proposes resume changes as exact old text, new text and source ids. Python then checks every change; no file is edited. |
| Answers | `gigflow answers <job>` | Fills form fields from standing answers, then from the answer bank, then drafts the rest. Every draft cites sources; salary, references and consent boxes go to a "needs your answer" list. |
| Review | `gigflow prepare <job>` | Fit, proposals and answers, plus a preview build of the resume, in one Review 1 package. |
| Approve | `gigflow approve <job>` | Applies only the changes you approved and builds the final PDF. Still no browser and no submit. |
| Fill | `gigflow fill <job>` | After you approve the final page on the card: fills the Greenhouse or Ashby form in your Chrome and stops at the file picker, consent boxes, CAPTCHA, sign-in and Submit. You check the Review 2 card and click Submit yourself. `--dry-run` fills only standing answers, for a test. |

Around the pipeline:

- **RAG over the kit.** The fact bank and point library are cut into entries that keep their
  source ids; the entries that match a posting (or one form question) are retrieved with
  BM25 plus a character 3-gram ranker, fused by reciprocal rank fusion. Pure Python, no
  network. A change that cites an id that was not retrieved is rejected.
- **Eval harness.** `gigflow eval` scores grounding, retrieval and the fit verdict against
  labelled jobs. A public sample set runs in CI with thresholds.
- **MCP server.** `gigflow mcp` serves five read-only tools (kit search, answer search,
  job list, job, review package) on stdio. The database is opened read-only and contact data
  is redacted by default.
- **Dashboard.** `gigflow serve` is a small phone-friendly web app: the queue, the Review 1
  card of each job, and approve / edit / skip; the Review 2 card shows the filled form. It never submits a form:
  "I submitted it" only records what you did.
- **Privacy guard.** Git hooks refuse a commit whose files or message contain the owner's
  contact data or a term from a private blocklist, so the repository can stay public.

The model calls go through the `claude -p` CLI, tool-less and isolated (`--strict-mcp-config`).

## Run it with the sample profile

Needs Python 3.12 or newer. The sample data is made up: no private data is needed.

```powershell
py -3 -m venv .venv
.venv\Scripts\python -m pip install -e ".[dev]"
.venv\Scripts\python -m pytest -q                      # 540 tests, no network, no model
.venv\Scripts\gigflow doctor                           # config, sample profile, is `claude` on PATH
.venv\Scripts\gigflow eval --dataset public --suite all --stub
```

To see the retrieval on the made-up kit, copy `examples/eval-sample/workspace` to a folder
outside the repository and point the app at it:

```powershell
$env:GIGFLOW_DATA = "C:\temp\gigflow-data"            # any empty folder
$env:GIGFLOW_SEARCH_ROOT = "C:\temp\sample-workspace" # the copy of examples/eval-sample/workspace
.venv\Scripts\gigflow rag screen reader accessibility
```

The full pipeline (`intake`, `prepare`, `approve`) needs the `claude` CLI and a job-search
workspace with the PowerShell build tools I use; those tools are not in this repository.

### Your own data

Private data never lives in the repository. Set `GIGFLOW_DATA` (or `data_dir` in
`~/.gigflow.toml`) to a private folder holding `gigflow.sqlite3`, `profile.yaml`
(contact data and standing answers; see `examples/sample-profile.yaml`) and `blocklist.txt`.
Then `gigflow install-hooks` installs the privacy guard.

The project was called job-agent before. The old names still work when the new ones are
not set: `JOB_AGENT_DATA`, `JOB_AGENT_SEARCH_ROOT`, `~/.job-agent.toml`, a `job-agent.sqlite3`
database in the data folder, and the `job-agent` command as an alias of `gigflow`.

## Eval table (public sample set)

`examples/eval-sample` is a made-up kit, five made-up postings with labels and three saved
packages, one with three faults planted on purpose. This is the output of
`gigflow eval --dataset public --suite all --stub`, which CI runs on every push.

**Grounding** (every change and answer must cite existing source ids; every number must
appear in a cited source):

| Metric | Value |
| --- | --- |
| Items checked | 5 |
| Pass rate | 100% (5/5) |
| Planted faults caught | 3/3 |

**Retrieval** (recall of the 15 kit entries a human marked as relevant, in 4 jobs; the kit
has 44 entries):

| Setting | All labels | Kit in prompt |
| --- | ---: | ---: |
| whole kit (baseline) | 100% | 100% |
| BM25, k=40 | 100% | 69% |
| 3-gram, k=40 | 100% | 89% |
| hybrid, k=10 | 87% | 24% |
| hybrid, k=20 | 100% | 47% |
| hybrid, k=40 | 100% | 88% |

**Verdict** (stub brain with canned replies, five jobs): fit 80%, variant 80%, eligibility 100%.

## Honest limits

- **The labelled sets are small.** The public sample has 5 jobs and 15 retrieval labels; my
  private set is also small. The numbers show that the pipeline works and catches planted
  faults, not that it generalises. Treat them as regression checks.
- **The verdict row above does not measure model quality.** With `--stub` the brain returns
  canned replies, so it tests the scoring code. `--live` runs the real `claude` CLI instead.
- **Embeddings gave no gain.** An optional local embedding ranker (`bge-small-en-v1.5` through
  `fastembed`, ONNX, no torch) is built in but off by default, because on my labelled jobs it
  did not beat BM25 + 3-gram. With a kit this small, lexical retrieval is enough.
- **Discovery reads only open APIs and plain pages.** Greenhouse, Ashby, Lever and JazzHR boards, Workday career
  sites, and pages with JSON-LD. Workday is read through the JSON its own career pages use (unofficial: at most 5
  pages per search, 40 post pages per site, 3 seconds between requests); give `workday_search` terms for a large
  site. The SmartRecruiters posting API is built in, but its host's robots.txt currently disallows all agents but
  one, so it is reported as refused. iCIMS, Amazon and Google careers sites, LinkedIn and Indeed are not searched;
  the title and text rules are regular expressions, so a few posts slip through or are dropped wrongly, and the
  fit check is the real filter.
- **The form filler knows two boards.** Greenhouse and Ashby public forms. iCIMS (sign-in) and Workday are not
  filled; a widget it does not know is left to you and listed on the Review 2 card.
- **Single user, single machine.** Windows and PowerShell are assumed by the build step; the
  dashboard is for a home network, not the internet.
- **Python checks catch unsupported claims, not every bad one.** A change with real source ids
  can still read badly. That is why a human approves each one.

## Layout

```
gigflow/          the package (cli, sources, filters, discover, recheck, intake, fit, propose, formanswers, rag, review, mcpserver, web/, evals/)
examples/         sample profile, sample discovery file and the made-up eval set
hooks/            git hooks of the privacy guard
tests/            540 tests, none on the network; the model is always stubbed (one browser test runs where Chrome and Playwright are)
.github/          CI: tests on Python 3.12 and 3.13, then the public eval suites
```

See [CHANGELOG.md](CHANGELOG.md) for what changed in each release.
