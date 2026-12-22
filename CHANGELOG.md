# Changelog

One entry per finished milestone, newest first.

## 0.1.0 (unreleased)

- Dashboard: a **daily briefing** on the queue page, written always and spoken on request. `briefing.py` turns the rows
  of the queue and the new high and medium fit leads of the latest discover run into a few sentences, most urgent
  first (a fixed template, no model call; at most 700 characters). The screen names companies; the text for the audio
  holds counts only, unless `GIGFLOW_BRIEFING_NAMES=1`. `speech.py` makes the audio with ElevenLabs over the standard
  library, only when "Create audio" is pressed, under the exact text it sends: one request at a time, no retry, no
  redirect, saved in the data folder by a hash of text, voice, model and format, plain messages for its errors, and
  the key in no page, log or file. Play, pause and replay work by keyboard; nothing plays by itself. Settings are
  environment variables only (`ELEVENLABS_API_KEY`, `ELEVENLABS_VOICE_ID`); without them the written briefing stays,
  and `doctor` lists `elevenlabs` as OPTIONAL. Tested against a fake of the API, and live on the Free plan with a Voice Design voice.
- Command line and first run. **`gigflow init`** makes a working setup: the data folder with a copy of the sample
  profile, an empty blocklist and the database, a workspace with the made-up sample kit (only when the folder is new
  or empty) and `~/.gigflow.toml` (a key the file already sets to another folder is kept unless `--force`; other
  lines are kept). **`doctor`** marks each item OK, MISSING or OPTIONAL, says where the data folder and the
  workspace came from (env or settings file), exits 1 when something required is missing and ends with the next
  command ("Next: gigflow init", "Ready. Next: ..."). The workspace setting is now `GIGFLOW_WORKSPACE` /
  `workspace`; `GIGFLOW_SEARCH_ROOT` and `job_search_root` still work. **`gigflow jobs`** lists every job with the
  dashboard's stage name, next step and age; **`gigflow next <job>`** names the command to run. Job ids accept a
  unique prefix; an unknown id lists the known ones and how to make one. Commands are grouped as `gigflow job ...`
  (intake, fit, propose, answers, prepare, retry, approve, fill, and the new `applied` and `outcome`, which mirror
  the dashboard's controls), `gigflow data ...` (import-tracker, export-tracker, seed-answers) and `gigflow dev ...`
  (eval, rag, mcp, guard, install-hooks); every old flat name still works and is hidden from the help. `--help`
  has a typical-flow epilog and defines Review changes, Check final PDF and Check filled form; every argument has
  a help string and every command an example; `serve --help` states the default address. Errors: one line
  ("gigflow: ERROR <message>", exit 1) instead of a traceback for file, value and GigFlow errors; `--debug` shows
  the traceback; `retry` no longer reports itself as "prepare". Defaults: `prepare <url>` runs intake first;
  `seed-answers` takes today and the job folder of the file; `--jobs-dir` is global; the tracker CSV defaults to the
  data folder; `eval --suite` is checked before anything runs and `--stub` is implied without `--live`. Output:
  `eval` prints a four-line PASS/FAIL summary against the thresholds (tables with `--verbose` or `--report
  FILE.md`; CI keeps the tables with `--verbose`); model commands print step lines ("[1/1] fit (one model call) ...
  done 12s") and a Next line; paths relative to the workspace or data folder (full paths in doctor); colour (red
  ERROR, yellow NEEDS YOU, green OK) only on a terminal and never with `NO_COLOR`. The privacy guard still refuses a
  commit when the data folder has no blocklist, now with a hint to restore it or run `gigflow init`; `install-hooks --dry-run` and `--uninstall`
  (it now installs into the common git folder, so worktrees share the hooks). `intake` says the PowerShell build
  tools are not in this repository instead of "Tool not found". Tests no longer read the settings of the machine
  they run on.
- Dashboard: the ends of the flow. A **Leads** tab next to the queue lists the open leads of `gigflow discover` (not
  dropped, closed, dismissed or already a job): fit tag, company, title, place and remote rule, pay, posted date, age
  and the fit reason on one line; filter by fit (high, medium, low, not checked) and kind, sort by fit then newest or
  by pay. Per lead: "Open the posting", "Not interested" (stored in the new `leads.dismissed_on`; the next discover
  run keeps it out; Undo brings it back) and "Prepare this one": a page says it makes model calls, then intake and
  the Review 1 package run in a background thread, one at a time, with a progress page, a link to the new job when
  ready and errors in a Callout. Discover now stores each lead's pay (`leads.pay`, `pay_top`). **Mark applied** works
  on any job from "Fill the form" on, with or without a Review 2 (date, default today, and an optional note; the
  Review 2 records are kept when there is one), with the same confirm question. After applying: a **follow-up date**
  (7 days after the applied date, editable or removable) shows on the queue row as the next step ("Follow up
  Dec 27", attention when due, and a due one counts in "jobs need you") and on the job page; an **outcome menu**
  records interview, offer, rejected or withdrawn (or back to no answer yet) with its date and an event, with a
  history on the job page. Rejected and withdrawn move to Archived and end the follow-up; interview and offer stay
  in Applied with their own tone. The tracker CSV keeps its 16 columns: the follow-up travels in "Next action"
  ("follow up on 2026-12-27"), the outcome in "Stage" and "Result" ("interview on 2026-12-22"); `export-tracker`
  also writes the dismissed leads to `<tracker>.dismissed-leads.csv`, which `import-tracker` reads back. Old
  databases get the new columns on open (schema 4).
  Fix: the dashboard sent `Referrer-Policy: no-referrer`, so browsers sent `Origin: null` on its own form posts and
  the same-origin check refused every button with "Not allowed from another site" (since M3; the tests sent no
  Origin header). The policy is now `same-origin` (still no address to other sites), and `Origin: null` passes
  only with `Sec-Fetch-Site: same-origin`.
- Dashboard: clearer queue and job page, and fixes. Approving now applies exactly the ticked changes: one button
  whose label follows the ticks ("Approve 2 changes", "Approve 1 of 2 changes", "Approve without changes") replaces
  "Approve all", "Approve ticked" and the hidden "Approve, no changes"; the server skips every unticked change and
  refuses a page whose change count no longer matches the package (before, "Approve all" applied unticked changes).
  The bottom bar names the answers that still need you and asks before approving while any are open; typed but
  unsaved answers raise a warning. One wording map (`gigflow/web/view.py`) names stages everywhere ("Review
  changes", "Check final PDF", "Check filled form", "Skipped"), sources in plain words ("Approved resume line",
  "Your profile: salary", "Written by GigFlow", id in a tooltip), the build ("Fits on 1 page · all 27 checks pass")
  and dropped changes. Queue rows show company, title, a coloured next step, fit and age; the count at the top
  covers every job that needs you (also a final PDF or a filled form to check); rows are grouped Needs you, In
  progress, Applied and Archived (collapsed). The job page reads in the order of the work: the job, the step of its
  stage, Needs you (open answers, keywords to confirm and gaps, each once), keyword coverage folded to a summary, the
  changes with the page preview after them, the answers; past the review it folds away. A job without a package
  takes its header from the database, says per stage what comes next and keeps Skip. Answers get an "Edit" link
  with a one-line or growing field, a live length counter, and open where input is needed. Undo: "Not right: back
  to review" on the final PDF (new `review.run_back_to_review`: resume.md back to its base, the build set aside in
  `old-build-<time>\`, approvals cleared) and "Restore to queue" / "Undo" for a skipped job. HTML error pages with
  "Back to queue" replace raw JSON and plain text; an empty queue says how to start. Status and type tokens for
  both themes (the Review 2 table now follows dark mode), 44 px tap targets, focus outlines, a labelled token
  field, copy buttons for commands to run on your computer.
  Then, from a design pass: a System / Light / Dark switch in the header (a blocking `theme-init.js` applies the
  choice before the page is drawn), six text roles that differ by colour step, case or surface and not by size
  alone, gray surfaces and status tones defined once for both themes with `light-dark()` (WCAG AA checked), and one
  component per job: a callout for every message, key-value rows, BEFORE / AFTER change blocks, one tone tag for
  every status, one source-tag style.
- Fill: Workday applications (`gigflow/workdayfill.py`). `gigflow fill` opens the job's `/apply/applyManually`
  page directly (no Apply button is clicked) and goes step by step: a sign-in or account page (a password field, a
  "Sign In" or "Create Account" heading, a verification code) stops it before anything is typed, it never creates an
  account or types a password; each step is filled with the rules of the other boards (approved answers, standing
  answers, the rule table); a required field left for him keeps it on that step; otherwise it clicks only a button
  that says "Save and Continue", "Next" or "Continue" (a second guard besides the submit guard) and stops on the
  review page, whose Submit is his click. Approval rules are those of `gigflow fill` (`--dry-run` works without a
  saved form: the profile's rules fill what they can). review2.json gains `steps` (name, fields filled, outcome) and
  one screenshot per step. The page scan reads listbox buttons (Workday "Select One"), the buttons and the active
  step. The rule table also knows the phone device type (`contact.phone_type` in the profile) and Workday's
  `countryRegion` (the province or state). Read-back after filling now covers only the fields of the current step.
  Tested on saved, made-up Workday pages (also in Chrome); not tested against a live tenant (it needs an account).
- Forms: a rule table for common fields (`gigflow/fieldmap.py`), no model call. It recognizes first, last and full
  name, email, phone, LinkedIn, GitHub, website, street address, city, province or state, country, postal code, work
  authorization, sponsorship, "how did you hear" and pronouns by the `autocomplete` token, then `name`, `id`,
  `data-automation-id`, `aria-label`, the label and the placeholder, and answers from the profile (questions whose
  answer depends on their wording go through the standing-answer rules; a missing profile value gives no answer).
  The filler's page scan now carries those attributes; a field without an approved answer is answered by the label
  rules or the table, and Review 2 (`paths` in review2.json, the log and the event) counts the fields filled by
  approved answers, standing answers and the rule table. `gigflow answers` uses the table after the standing answers
  and before the bank and the model, marks such rows `rules`, and says how many fields were answered without the
  model and how many the model drafted. MCP output withholds `rules` answers like standing ones. New
  `gigflow/formscan.py` reads the fields of a saved form page without a browser (used by the tests on recorded,
  made-up forms).
- Discovery: pay range from the post text (`gigflow/pay.py`), replacing the narrower reader in `filters.py`. Reads
  currency (CAD, USD, GBP, EUR; a bare `$` takes the region's dollar), low, high and period (year or hour) from forms
  such as "$120,000 - $145,000", "CAD 120K-145K", "$120-145k", "120 000 $ à 145 000 $", "£50,000 - £60,000",
  "€60.000 - €70.000" and "$45 - $60 per hour". Conservative: no range without a currency mark, none per month, none
  when "$45-60" could be hourly or in thousands, none when two different ranges are left for the region. The Pay
  column of the list is filled from it (hourly as "CAD 45-60/hour"; only a yearly CAD or USD range is compared with
  the "pay below range" floor). New `discover` options: `--sort-pay` (highest stated yearly top first, hourly x 2080,
  each in its own currency, no pay last) and `--min-pay [CUR:]AMOUNT` (repeatable; hides posts whose stated pay tops
  out below it, posts with no stated pay stay listed). Pay is still never a filter of the run itself.
- Discovery: a refused Workday post page no longer loses the company's list. Before, one HTTP 429 on a post page
  dropped the whole board. Now the posts already listed are kept, the refused post (and any wanted post after it:
  no further page of that site is asked for once it refuses) carries `text_missing` and the Blockers note "text of
  the post not read", a failed (non-refusal) post page is skipped and the others are still read, and a refused list
  page after the first keeps the pages before it. Such a board is reported under "Boards read in part" and, like a
  refused, failed or searched board, never closes leads.
- Discovery: four more boards. New keys in the discovery file: `workable` (the account's public jobs widget,
  `apply.workable.com/api/v1/widget/accounts/<name>`, every post with its text), `recruitee` (the offers list of
  `<name>.recruitee.com`, with text, pay range and closing day), `bamboohr` (the openings list of
  `<name>.bamboohr.com/careers`; the detail JSON of a post is read only for a title worth reading, and an opening that
  is no longer open or whose detail is gone is closed) and `rippling` (the public board API of
  `ats.rippling.com/<name>/jobs`, no token; the detail is read the same way). All four list every open post, so a lead
  missing from a board read in full is closed. robots.txt and refusals are obeyed as for every other source.
- Discovery: more sources and a liveness check. New board keys in the discovery file: `jazzhr` (the plain listing
  page of `<name>.applytojob.com` and the JSON-LD of each post page), `smartrecruiters` (the public posting API;
  its robots.txt is obeyed like any other) and `workday` (a career-site link; the career site's own JSON, with
  `workday_search` terms for a large site, a page limit and a 3-second pause per Workday host). The page of a post
  is read only when its title is an engineering title worth reading. A board read only in part (a search or a page
  limit) never closes leads. Liveness: before the fit check and the list, a kept post is dropped as expired when its
  source says it is closed (Workday "can apply" false, SmartRecruiters inactive, a JazzHR page gone), its
  `validThrough` day has passed, or its own page (for posts found on a careers listing page) is gone or says it is
  closed; a check that cannot be made is marked in Blockers. `[sources] liveness = false` turns it off. `--recheck`
  also asks Workday's job JSON for Workday links.
- Renamed to GigFlow: distribution and package `gigflow` (was `job-agent` / `job_agent`), command `gigflow`, MCP
  server name `gigflow`, settings `GIGFLOW_DATA`, `GIGFLOW_SEARCH_ROOT`, `GIGFLOW_CONFIG` and `~/.gigflow.toml`,
  database `gigflow.sqlite3`. The old names keep working when the new ones are not set, and `job-agent` stays as an
  alias of the command. Repository: github.com/adnanzaki619/gigflow.
- Discovery: excluded industries / employers. `[exclude]` of the discovery file lists employers (whole words of the
  company name), industries (matched against the `industry` of a company entry) and words in a company name (for
  shared sources such as a "Who is hiring" thread). An excluded employer's board is not read, its open leads are
  dropped, its posts never reach the list or the fit check, and older lists skip it in the re-check; the run summary
  counts them.
- Job discovery (M7, part): `job-agent discover` reads the public Greenhouse, Ashby and Lever board APIs and
  JSON-LD careers pages of the companies in a discovery file (robots.txt per RFC 9309 with Crawl-delay; HTTP
  401/403/429/451 respected, never retried); rules for role, level, place and visa sponsorship, clearance; dedupe
  against the tracker and the database; one post per city collapsed; employer application limits shown; fit check
  on the likely best posts with a limit per run and earlier results reused; ranked Markdown list. New `leads` table:
  a lead gone from a fully read board is `closed`. `--recheck` checks older job lists (CSV or Markdown) and sets
  closed ones to `closed`. Kind priority (AI-first and FDE before Android by default) orders the list and the fit
  checks; the stated pay range is read (Ashby compensation summary, ranges in the text) and a range below the
  floor of the file is marked, never dropped; a "startup / growth" mark from the file or the a16z portfolio board
  (cached 30 days). Experimental source: the newest Hacker News "Who is hiring" thread through the official Algolia
  HN API (`[sources] hn = true`). No age penalty: a post still on its board ranks by fit, kind and place only; a
  rule pre-pass skips the fit check for clear mismatches (US citizens or permanent residents only, another language
  required, a general post in a stack not held); reposts and an explicit "no visa sponsorship" are marked.
- Form filler (M4): `job-agent fill` fills Greenhouse and Ashby forms in the installed Chrome (Playwright, dedicated
  profile) and stops at the file picker, consent boxes, CAPTCHA, sign-in and account walls, undecided required
  fields and Submit, which it never clicks. Review 2 card: screenshots, field-by-field check, files to attach,
  consent boxes; "I submitted it" writes the records (applied date, follow-up in 7 days, exact PDF and answers).
- iCIMS and BambooHR: posting text (iCIMS frame data, BambooHR detail JSON), BambooHR form fields, iCIMS form as a
  sign-in todo; per-field text limits stored and enforced in drafts.
- Review 1 fixes: `prepare --redo` re-runs the fit; a stale resume copy is refreshed; the PDF counts as approved only
  after the final page is checked on the card; changes that add a line to the page are rejected; proposals see his
  approved choices of earlier posts and may not reword for style; log ids with a label in parentheses resolve.
- Embeddings: optional local third ranker for the retrieval (off by default; no gain on the labelled jobs).
- MCP server: five read-only tools over the kit, answer bank, tracker and Review 1 packages.
- Evals: grounding, retrieval and verdict suites, public sample set, CI workflow.
- RAG: BM25 + 3-gram retrieval with reciprocal rank fusion for fit, propose and answers.
- Dashboard: phone-friendly queue and Review 1 cards (`job-agent serve`).
- Review 1: `prepare` and `approve`, resume change proposals with Python checks, form answers.
- Pipeline: intake, fit check, posting text from saved pages, tool-less isolated `claude -p` calls.
- Foundation: data model, answer bank, brain interface, privacy guard with git hooks.
