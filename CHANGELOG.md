# Changelog

One entry per finished milestone, newest first.

## 0.1.0 (unreleased)

- Embeddings: optional local third ranker for the retrieval (off by default; no gain on the labelled jobs).
- MCP server: five read-only tools over the kit, answer bank, tracker and Review 1 packages.
- Evals: grounding, retrieval and verdict suites, public sample set, CI workflow.
- RAG: BM25 + 3-gram retrieval with reciprocal rank fusion for fit, propose and answers.
- Dashboard: phone-friendly queue and Review 1 cards (`job-agent serve`).
- Review 1: `prepare` and `approve`, resume change proposals with Python checks, form answers.
- Pipeline: intake, fit check, posting text from saved pages, tool-less isolated `claude -p` calls.
- Foundation: data model, answer bank, brain interface, privacy guard with git hooks.
