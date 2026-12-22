# GigFlow

**An LLM job-application assistant that checks every claim against your own records and never submits for you.**

GigFlow finds open jobs on public applicant-tracking boards, retrieves the parts of your own fact bank that match a
posting, and has Claude Code draft resume changes and form answers that must cite those facts. Python then checks
every claim against the sources, shows a keyword coverage table, builds the resume and fills the application form,
stopping before Submit. You approve each change and click Submit yourself.

[![ci](https://github.com/adnanzaki619/gigflow/actions/workflows/ci.yml/badge.svg)](https://github.com/adnanzaki619/gigflow/actions/workflows/ci.yml)
![python](https://img.shields.io/badge/python-3.12%2B-blue)
[![license](https://img.shields.io/badge/license-MIT-green)](LICENSE)

<p>
  <img src="docs/dashboard-queue.png" alt="Dashboard queue: made-up jobs grouped by what needs you, each with its next step, fit and age, under Queue and Leads tabs" width="49%">
  <img src="docs/dashboard-changes.png" alt="Job page: two proposed resume changes, each with its sources in plain words; one change dropped by the checks" width="49%">
</p>

<sub>Screenshots of the dashboard (`gigflow serve`) on made-up data: the sample persona, kit and postings of
`examples/`.</sub>

## How it works

```mermaid
flowchart TB
    subgraph find ["1 · Find"]
        direction LR
        A["<b>Discovery</b><br/>Greenhouse, Ashby, Lever,<br/>JazzHR, SmartRecruiters, Workday,<br/>Workable, Recruitee, BambooHR,<br/>Rippling, JSON-LD pages"] --> B["<b>Filters + liveness</b><br/>role, level, place, visa;<br/>closed posts dropped"] --> C["<b>Fit check</b><br/>eligibility, resume variant,<br/>keyword table"]
    end
    subgraph draft ["2 · Draft and check"]
        direction LR
        D["<b>Retrieval</b><br/>BM25 + char 3-gram,<br/>reciprocal rank fusion"] --> E["<b>LLM draft</b><br/>claude -p, no tools:<br/>resume changes, answers"] --> F["<b>Grounding checks</b><br/>source ids, exact old text,<br/>numbers, page length"]
    end
    subgraph decide ["3 · You decide"]
        direction LR
        G{"<b>Approval</b><br/>dashboard card"} -->|approved| H["<b>Build + fill</b><br/>final PDF, form filled,<br/>stops before Submit"]
        G -->|rejected| X["skipped"]
    end
    find --> draft --> decide
```

Each step is a command; `gigflow prepare <job>` runs fit, proposals, answers and a preview build in one go and
writes a review package for the dashboard. The model only proposes. Python decides what reaches you, and you decide
what reaches an employer.

## Design decisions

- **Lexical retrieval, not embeddings.** The fact bank is small (tens of entries) and the words that matter are exact
  terms: Kotlin, gRPC, Terraform. BM25 plus a character 3-gram ranker, fused with reciprocal rank fusion, is pure
  Python, deterministic and needs no network. A local embedding ranker (`bge-small-en-v1.5`, ONNX, no torch) is
  built in as an optional third ranker, but it is off by default: on my labelled jobs it did not raise recall.
- **Retrieval limits what the model may cite.** Every kit entry keeps its source id. A proposed change that cites an
  id that is not in the kit, or that was not among the retrieved entries, is rejected. So is a change whose old text
  does not occur exactly once in the base resume, or that adds a line to a one-page resume. A number that is in no
  cited source is flagged.
- **It never submits.** An application is public, made in your name and cannot be taken back. The form filler drives
  your own Chrome (Playwright) and stops before every submit button, password, CAPTCHA, consent box and file
  picker. "I submitted it" on the dashboard only records what you did, on the date you give.
- **The model has no tools.** Model calls go through `claude -p` with every built-in tool removed and MCP isolated
  (`--tools "" --strict-mcp-config`). The model sees text and returns JSON; all reading and writing is done by
  Python code that the tests cover.
- **Evals run in CI.** `gigflow eval` scores grounding (planted faults must be caught), retrieval recall against
  human labels, and the fit verdict. CI runs the public suites on every push with a stub model, so no secret and no
  model call is needed, and the build fails when a threshold is missed. `--live` runs the real model locally.
- **A read-only MCP server.** `gigflow mcp` gives Claude Code (or any MCP client) five tools to search the kit and
  answer bank and read jobs and review packages. The database is opened with `mode=ro` and contact data is redacted
  by default, so an agent can use the data but cannot change it.
- **Private data stays out of the repository.** The kit, profile and database live in a separate folder. Git hooks
  refuse a commit that contains the owner's contact data or a term from a private blocklist.

## Quick start

Needs Python 3.12 or newer. Use a fresh PowerShell window. After installation the demo runs offline with
made-up data and no model calls. The temporary settings below apply only to this shell.

```powershell
git clone https://github.com/adnanzaki619/gigflow.git
cd gigflow
py -3 -m venv .venv
.venv\Scripts\python -m pip install -e .
$demo = Join-Path $env:TEMP ("gigflow-" + [guid]::NewGuid())
$env:GIGFLOW_CONFIG = Join-Path $demo "demo.toml"
$env:GIGFLOW_DATA = Join-Path $demo "data"
$env:GIGFLOW_WORKSPACE = Join-Path $demo "workspace"
.venv\Scripts\gigflow init --data $env:GIGFLOW_DATA --workspace $env:GIGFLOW_WORKSPACE
.venv\Scripts\gigflow doctor                   # OK / MISSING / OPTIONAL per item, then the next command
.venv\Scripts\gigflow eval                     # the evals on the public sample set
.venv\Scripts\gigflow rag screen reader accessibility
```

Expected output (shortened):

```text
> gigflow doctor
  OK       data folder   ...\data       (from env GIGFLOW_DATA)
  OK       workspace     ...\workspace  (from env GIGFLOW_WORKSPACE)
  OPTIONAL build tools   ...\workspace\tools  not in this repository: intake, prepare, approve need them
Ready. Next: gigflow eval, then gigflow rag <words> (intake needs the build tools: OPTIONAL above)
> gigflow eval
eval sample: grounding, retrieval (no model call)
  grounding  PASS  pass_rate 100%, planted_caught 100%
  retrieval  PASS  labels 15, recall_hybrid_k20 100%, recall_shown 100%, unresolved 0
Result: PASS, 6 of 6 thresholds met. Full tables: --verbose, or --report FILE.md
> gigflow rag screen reader accessibility
index: 44 entries (...); rebuilt now; file rag-index.json
0.182  R2: ### R2. Accessibility ...
```

`gigflow --help` shows the commands and the typical flow; `gigflow jobs` lists your jobs and `gigflow next <job>`
says what to run for one of them. Commands are grouped: `gigflow job ...` (one job, step by step), `gigflow data
...` (tracker and answer bank import and export) and `gigflow dev ...` (evals, retrieval, MCP server, privacy
guard). The older flat names (`gigflow fit`, `gigflow eval`, ...) still work.

The full pipeline (`job intake`, `job prepare`, `job approve`) needs the `claude` CLI and the PowerShell resume
build tools of my own setup, which are not in this repository (see Limitations); `doctor` says whether they are
there. The form filler needs `pip install -e ".[fill]"` and an installed Chrome.
Enter reference details yourself. Workday does not support `fill --dry-run`. GigFlow stops before opening
the browser for a Workday dry run.

**Your own data.** Close the demo shell. In a new shell, run `gigflow init --data <folder> --workspace <folder>`
with both folders outside the repository. This sets missing paths in `~/.gigflow.toml`. To replace existing
paths, check the intended destinations first and add `--force` to the command with the new paths.
When using `GIGFLOW_DATA`, also set `GIGFLOW_WORKSPACE` (or `GIGFLOW_SEARCH_ROOT`) because GigFlow ignores
file settings in that mode.

Run `gigflow doctor` to verify the active data folder and workspace. Replace the sample contact details and
standing answers in `profile.yaml` and add private terms to `blocklist.txt`. An empty blocklist checks only
the profile's contact details. Restore any lost blocklist before using `init` again. Run
`gigflow dev install-hooks` to install the privacy guard (`--dry-run` previews the changes).

## For contributors

```powershell
.venv\Scripts\python -m pip install -e ".[dev]"
.venv\Scripts\python -m pytest -q             # 932 tests, no network, no model
.venv\Scripts\gigflow eval --suite all --verbose
```

## Features

| Command | What it does |
| --- | --- |
| `gigflow discover` | Reads the public boards of the companies in a discovery file (Greenhouse, Ashby, Lever, JazzHR, SmartRecruiters, Workday, Workable, Recruitee, BambooHR, Rippling, schema.org `JobPosting` pages; experimental: the Hacker News "Who is hiring" thread). Filters by role, level, place, visa and clearance; skips jobs already tracked and excluded employers; drops closed posts; fit-checks the most likely posts and writes a ranked Markdown list. Reads the pay range from the post text when the board gives none (CAD, USD, GBP, EUR; yearly or hourly; English and French forms; no guess when unclear); `--sort-pay` orders the list by pay and `--min-pay CAD:120k` hides posts whose stated pay tops out lower. Obeys robots.txt and never retries a refusal. `--recheck` marks closed posts in older lists. |
| `gigflow init`, `doctor`, `jobs`, `next <job>` | First run and where things stand: init makes a working setup on the sample data; doctor marks each item OK, MISSING or OPTIONAL, says where each setting came from and ends with the next command; jobs lists every job with its stage and next step; next names the command to run for one job. No model call. |
| `gigflow job intake <url>` | Saves the posting, a job folder and a database row. No model call. |
| `gigflow job fit <job>` | One model call: eligibility, best resume variant, fit, keyword table (required and preferred). |
| `gigflow job propose <job>` | One model call proposes resume changes as exact old text, new text and source ids; Python checks each one. No file is edited. |
| `gigflow job answers <job>` | Fills form fields from standing answers, then from a rule table of common fields (name, email, phone, links, address, place, work authorization, sponsorship, "how did you hear", pronouns), then from the bank of approved answers, and only then drafts the rest with the model, with citations. Reports how many fields each path answered. Salary, references and consent go to a "needs you" list. Per-field length limits are enforced. |
| `gigflow job prepare <job>` | Fit, proposals, answers and a preview build in one review package. |
| `gigflow serve` | Phone-friendly dashboard. The queue is grouped by what needs you (a package to review, a final PDF or a filled form to check), each job with its next step. A job's page follows the work: what needs you, the changes with their sources and the page they make, the drafted answers (edited in place, with the form's length limit), then one approve button that applies exactly the ticked changes. Undo: send a final PDF back to the review, or restore a skipped job. A Leads tab lists what `gigflow discover` found (fit, pay, place, age, the fit reason; filter by fit and kind, sort by fit or pay): open the posting, mark it Not interested (with Undo; discover keeps it out), or prepare it in the background after a page that says it uses model calls. From the "Fill the form" stage on, record an application you sent yourself (date and note); then a follow-up date (due ones count as needing you) and the outcome: interview, offer, rejected or withdrawn, each kept with its date. Light and dark themes follow the system or a switch in the header. Binds to this PC only; opening it to the home network requires a token. |
| `gigflow job approve <job>` | Applies only the approved changes and builds the final PDF. |
| `gigflow job fill <job>` | After you approve the final page: fills the Greenhouse, Ashby or Workday form in your Chrome and stops before Submit (Workday: step by step up to its review page; it stops at a sign-in or account page and never creates an account or types a password). A field the approved answers do not cover is matched without a model by its label, `autocomplete`, `name`, `id`, automation id, `aria-label` or placeholder. The job page then shows the filled form to check: what was filled (and by which path) and what is left to you. |
| `gigflow job applied <job>`, `job outcome <job> interview` | Record that you submitted, and what came of it (as on the dashboard). |
| `gigflow dev eval` | Grounding, retrieval and verdict suites on the public sample set or a private labelled set. |
| `gigflow dev mcp` | Read-only MCP server on stdio. |
| `gigflow dev guard` | The privacy check the git hooks run. |

<img src="docs/dashboard-keywords.png" alt="Keyword coverage: required and preferred keywords of a sample posting, each marked covered, supported, or needs confirmation, under a one-line summary" width="60%">

The keyword table on the job page compares the posting with the base resume before any edit, so a missing skill
is raised before you approve changes. It folds to one line ("4 of 7 on your resume · 1 to confirm"); a keyword to
confirm also shows under Needs you.

### Spoken briefing (optional)

The queue page opens with a short briefing: follow-ups due or overdue, what waits for your check, interviews, and the
new high and medium fit matches of the latest discover run. It is a fixed template over the same rows as the queue, so
the numbers agree and no model is called. It says "in the interview stage" and never a date, because GigFlow does not
store when an interview is.

With an [ElevenLabs](https://elevenlabs.io) key you can also listen to it. Set these as environment variables (on
Windows: "Edit environment variables for your account", so that the key is in no file or shell history) and start
`gigflow serve` again; `gigflow doctor` says whether they are found.

| Variable | |
| --- | --- |
| `ELEVENLABS_API_KEY` | A key limited to Text to Speech, with a credit limit, is enough. |
| `ELEVENLABS_VOICE_ID` | Required, no default: the Free plan cannot use Voice Library voices through the API, and the old default voices end on 2026-12-31. Make a voice of your own with Voice Design and copy its id. |
| `ELEVENLABS_MODEL_ID` | Optional. Default `eleven_flash_v2_5`. |
| `GIGFLOW_BRIEFING_NAMES=1` | Optional. Puts company names in the audio. |

- **What is sent:** only the text shown above the "Create audio" button, only when you press it, at most 700
  characters. By default that is counts and general words: no company, role, person, link or note. ElevenLabs may
  train on inputs unless you turn off "Improve the models for everyone" in your account, which is why names are off.
- **What it costs:** one request per new text. A 305-character briefing used about 122 credits with the default model
  (measured on the Free plan, December 2026). The MP3 is kept in the data folder (the newest 20), so the same
  text is never bought twice, and a request that timed out is not repeated by itself.
- **Free plan terms:** non-commercial use only, and audio you publish needs "elevenlabs.io" in its title. This
  repository holds no generated audio.

## Testing

- **932 tests** (`pytest -q`). None touch the network; the model is always a stub. One browser
  test runs only where Chrome and Playwright are installed.
- **CI** (GitHub Actions, Windows, Python 3.12 and 3.13): the tests, then the public eval suites, which fail the
  build when a threshold in `examples/eval-sample/eval.json` is missed.

`examples/eval-sample` is a made-up kit (44 entries), five made-up postings with labels, and three saved review
packages, one with three faults planted on purpose. Output of `gigflow eval --dataset public --suite all --stub`:

| Suite | Result |
| --- | --- |
| Grounding | 5 of 5 items pass; 3 of 3 planted faults caught |
| Retrieval, hybrid k=20 | 100% recall of the 15 labelled entries with 47% of the kit in the prompt |
| Retrieval, hybrid k=10 | 87% recall with 24% of the kit |
| Verdict (stub model) | fit 80%, variant 80%, eligibility 100% (tests the scoring code, not the model) |

## Limitations

- **Small labelled sets.** The public sample has 5 jobs and 15 retrieval labels, and my private set is also small.
  The numbers are regression checks, not evidence that the method generalises.
- **Checks catch unsupported claims, not every bad one.** A change with valid sources can still read badly; that is
  why a human approves each one.
- **Discovery reads open APIs and plain pages only.** Workday is read through the JSON of its own career pages
  (unofficial; page limits and a 3-second pause per host). When Workday refuses a post page (HTTP 429), the list
  already read is kept, that post is marked "text not read", no further page of the site is asked for, and the
  partial board never closes leads. SmartRecruiters' robots.txt currently refuses most agents,
  so that source reports a refusal. Workable, Recruitee, BambooHR and Rippling are read through the public job lists
  their own careers pages load (no key or token). iCIMS, LinkedIn and Indeed are not searched. Title rules are regular
  expressions; the fit check is the real filter.
- **The form filler knows three boards:** Greenhouse, Ashby and Workday. Other forms, and widgets it does not know,
  are left to you. Workday is built and tested against saved, made-up pages shaped like myworkdayjobs.com (and those
  pages in Chrome), not against a live tenant: a real Workday application needs an account, which the filler never
  creates. Untested live: the "apply manually" route on every tenant, Workday's own list widgets and multi-select
  prompts, repeatable sections (work history, education: left to you), and how a tenant reacts to "Save and
  Continue". On a live form it will usually stop early (a required "How did you hear", a consent box, a resume
  upload): it stops on that step and leaves the browser open for you.
- **Single user, Windows.** The resume build calls PowerShell tools that are not in this repository, and the
  dashboard is meant for a home network, not the internet.

## Layout

```
gigflow/     the package: cli, sources, discover, pay, liveness, fit, rag, propose, formanswers, fieldmap, review, fill, workdayfill, formscan, mcpserver, briefing, speech, web/, evals/
examples/    sample profile, sample discovery file, the made-up eval set
docs/        README images
hooks/       git hooks of the privacy guard
tests/       932 tests
```

The project was called job-agent before; the old command, settings and database names still work as aliases.
See [CHANGELOG.md](CHANGELOG.md) for what changed.

## License

[MIT](LICENSE)
