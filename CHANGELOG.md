# Changelog

One entry per finished milestone, newest first.

## 0.1.0 (unreleased)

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
