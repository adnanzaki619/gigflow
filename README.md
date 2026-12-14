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
- `job-agent import-tracker <csv>` / `job-agent export-tracker <csv>`: tracker CSV round trip.
- `job-agent seed-answers <answers.txt> --application <id> --approved-on <date>`.
