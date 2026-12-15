# job-agent

A human-in-the-loop job application agent. It finds postings, tailors a resume, drafts
form answers from your own approved texts, fills the form in a browser, and stops.
Nothing is sent until you approve the package and click Submit yourself.

Status: early build (data model, profile, answer bank, privacy guard).

## Setup

```powershell
py -3.14 -m venv .venv
.venv\Scripts\python -m pip install -e ".[dev]"
.venv\Scripts\python -m pytest
```

## Private data

Your data never goes into this repository. Point the app at a private folder with either
the environment variable `JOB_AGENT_DATA` or a file `~/.job-agent.toml`:

```toml
data_dir = "C:/path/to/private/folder"
job_search_root = "C:/path/to/workspace"  # PowerShell tools and job folders
```

That folder holds `job-agent.sqlite3` (postings, applications, answer bank, events),
`profile.yaml` (contact data and standing answers) and `blocklist.txt` (terms that must
never be committed). Without it, the app uses `examples/sample-profile.yaml`.

## Privacy guard

`job-agent install-hooks` installs git hooks that refuse a commit (files or message) that
contains your contact data or a term from your private `blocklist.txt`. A blocklist line is
a word or phrase (case-insensitive, whole word), or a regular expression after `re:`.

## Commands

- `job-agent doctor`: shows the configuration and whether the `claude` CLI is on PATH.
- `job-agent intake <url>`: job folder, saved pages, posting text and a database row for one link (no model call). If the site refuses the page fetch (HTTP 403, 405 and so on) nothing else is tried against it: the job gets the stage `intake`, the next action `posting text needed` and no variant; paste the text into `posting.md` and run `job-agent retry <job-id>`. `--variant` is kept by the fit step; without it the fit step chooses.
- `job-agent fit <job-id>`: one model call that writes eligibility, resume variant, fit and a keyword table into the job's notes.
- `job-agent propose <job-id>`: one model call that proposes resume changes (exact old text, new text, sources of the kit) into the job's notes; Python checks each change, and no resume file is changed.
- `job-agent answers <job-id>`: reads the public form of the job board, fills each field from the standing answers of the profile, then from the answer bank (`--no-bank` skips it), and drafts the rest with one model call; every draft cites its sources and Python flags what it cannot support. Salary, references, consent boxes and unknown required fields go to a "needs your answer" list. Writes `form.json`, `answers.json` and a section of the notes; nothing is entered or sent.
- `job-agent import-tracker <csv>` / `job-agent export-tracker <csv>`: tracker CSV round trip.
- `job-agent retry <job-id>`: prepare again a job whose `posting.md` was filled in by hand (stops with "posting text needed" while the text is missing or very short; same options as `prepare`).
- `job-agent prepare <job-id>` (or `--url <link>`, which runs intake first): fit, propose and answers (steps whose files exist are kept; `--redo` runs them again), then a preview build of the resume with every proposed change (an `APP:` comment each) through the PowerShell build tool. Writes `review1.md` and `review1.json` (link, fit, changes with sources and flags, gaps, form answers, what needs you, build result, page picture). A build that is NOT READY is reported with the tool's reason and the change that adds a line; nothing is cut. The real `resume.md` is not changed. Stage stays `proposal sent`.
- `job-agent approve <job-id> [--changes 1,3] [--skip 2]`: applies only the approved changes to `resume.md`, runs the final build, sets the stage `pdf approved`, and writes the final `answers.json` and `answers.txt`. No browser, no form input, no submit.
- `job-agent seed-answers <answers.txt> --application <id> --approved-on <date>`.

## Retrieval over the kit (RAG)

`fit`, `propose` and `answers` do not paste the whole fact bank and point library into the prompt. The kit and the answer bank are cut into entries that keep their source ids (`A1-05`, `R13`, `PL1`, `C:Kotlin`, `BANK12`), indexed, and the entries that match the post (and, for `answers`, each question) are retrieved: BM25 plus a character 3-gram ranker, fused with reciprocal rank fusion, all in Python with no network and no embedding model. The index is `rag-index.json` in the private data folder; it stores a hash of each kit file and of the answer bank and is rebuilt when one changes. The writing rules stay whole (rules, not facts). The Python checks still run against the whole kit, and a source id that was not among the retrieved entries is rejected (`propose`) or flagged (`answers`). Optional third ranker: local embeddings (`pip install -e ".[embeddings]"`, then `job-agent rag --download-model` once; `BAAI/bge-small-en-v1.5` through `fastembed`, an ONNX model of about 65 MB, no torch, cached in `<private data folder>/models`, never in the repository). The query is cut into short pieces, each chunk scores its best cosine over the pieces, and the ranking joins BM25 and 3-gram in the same reciprocal rank fusion. It is off by default (`--embeddings` turns it on for `fit`, `propose`, `answers`, `prepare`, `retry`, `rag`) because on the labelled jobs it did not beat BM25 + 3-gram; `job-agent eval --suite retrieval --embedder model` measures it. Without the package or the model nothing changes and nothing is downloaded. Tests and CI use a stub embedder. `--no-rag` gives the model the whole files again; `job-agent rag [words]` shows the index and what it retrieves.

## Evals

`job-agent eval [--dataset public|private|<folder>] [--suite grounding,retrieval,verdict|all]` measures the agent against labelled jobs and prints a results table (markdown; JSON and a dated copy go to `evals/history` in the private data folder, or to `--out`). Every run records the date and the commit hash (`+dirty` if the tree had changes).

- **grounding** (no model call): for each saved package (`review1.json`, `answers.json`), every change and every drafted answer must cite source ids that exist in the kit (`A1-05`, `R13`, `PL1`, `C:Kotlin`, `WR8`, `BANK12`, ...), and every number of the new text must appear in a cited source (for a change, in the text it replaces too). Reports the pass rate and the failing items.
- **retrieval** (no model call): recall of the kit entries a human used, per job: whole kit (the baseline: every entry, 100% recall, 100% of the prompt), BM25, 3-gram, hybrid at k 10, 20 and 40, and the entries that the prompt really holds (hits plus the always-on entries), each with the share of the kit it puts into the prompt. A label that matches no entry is reported, not silently dropped.
- **verdict** (model calls, opt-in): eligibility, fit and variant of the fit check against the human labels. `--live` uses the Claude Code CLI (one call per job and mode; `--modes rag,whole` compares retrieved entries with the whole kit and doubles the calls); `--stub` uses the canned replies of the public set, so the scoring runs in CI.

Two datasets. The public sample (`examples/eval-sample`: a made-up kit, five made-up postings with labels, three saved packages, one of them with three faults planted on purpose that the grounding suite must catch) runs in the tests and in CI (`.github/workflows/ci.yml`) against the thresholds in its `eval.json`; the command exits 1 when one is missed. A private set lives in `<data folder>/evals/private/eval.json` and points at real jobs where a human decision exists; nothing of it is copied into this repository. See `examples/eval-sample/eval.json` for the format.

## MCP server

`job-agent mcp` serves five read-only tools on stdio (Python `mcp` SDK 2.x), so that Claude Code, Claude Desktop or any MCP client can look things up in the agent's data:

| Tool | Returns |
| --- | --- |
| `search_kit(query, k)` | entries of the fact bank and the point library through the retriever of the RAG layer (BM25 + 3-gram), each with its source id (`A1-05`, `R13`, `PL1`, `C:Kotlin`), kind, topic and text |
| `search_answers(query, k)` | approved answers of earlier forms (`BANK12`) with question, answer and the job they came from |
| `list_jobs(stage, limit)` | the tracker, newest first, with a `has_review1` flag |
| `get_job(job_id)` | one tracker job with its link, stage, notes and recent events |
| `get_review(job_id)` | the Review 1 package: fit and variant with reasons, proposed changes with source ids and flags, rejected changes, gaps, drafted form answers |

There is no write tool: the database is opened read-only, the index is built in memory, no tool takes a path (job ids are checked), and every tool is marked `readOnlyHint`. No contact data leaves the server by default: e-mail addresses, phone numbers, profile-page links and the contact values of the profile are replaced by `[contact removed]`, and the standing answers of a package (they come from the profile) are withheld. `--include-personal` turns both off for the whole server; a tool call cannot. It reads the same private-data configuration as the other commands (`JOB_AGENT_DATA` and `JOB_AGENT_SEARCH_ROOT`, or `~/.job-agent.toml`).

Register it with Claude Code (path of your own virtual environment):

```
claude mcp add job-agent --scope user -- <repo>/.venv/Scripts/python.exe -m job_agent.cli mcp
```

or in the configuration of Claude Desktop (`claude_desktop_config.json`):

```json
{ "mcpServers": { "job-agent": { "command": "<repo>/.venv/Scripts/python.exe", "args": ["-m", "job_agent.cli", "mcp"] } } }
```

The model calls that `job-agent` makes itself (`claude -p`) run with `--strict-mcp-config`, so this server is never visible to them.

## Dashboard

`job-agent serve` starts a small phone-friendly web app: the queue by stage, the Review 1 card of each
job (changes with sources and flags, form answers, the page picture), and the actions approve (all, or the
ticked changes), edit a form answer, and skip. Approving runs the same code as `job-agent approve`.
It never fills a form and never submits anything.

```powershell
.venv\Scripts\python -m pip install -e ".[dev]"
job-agent serve                 # http://127.0.0.1:8765, this PC only, no token
job-agent serve --lan           # the home network address; a random access token is required
```

With `--lan` (or `--host`) the access token is made once and kept in the private data folder
(`dashboard-token.txt`); the console prints the address with the token. Open it once on the phone, then use
Safari's "Add to Home Screen". Only loopback, private home network and Tailscale addresses are accepted;
the server has no access log, so no job or token reaches the console.
