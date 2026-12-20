"""Command line entry point: `gigflow <command>`."""

from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
import traceback
from collections import Counter
from datetime import date
from pathlib import Path

from . import __version__, answers, db, embed, fit, formanswers, guard, intake, joblist, keywords, onboard, propose, rag
from . import review, tracker, ui
from .brain import BrainError, ClaudeCodeBrain
from .config import NO_DATA, NO_WORKSPACE, REPO_ROOT, ConfigError, load_settings
from .profile import ProfileError, load_profile

URL = re.compile(r"^https?://", re.IGNORECASE)


def _rel(path, s=None) -> str:
    """A path as the person reads it: relative to the workspace or the data folder (full paths only in doctor)."""
    s = s or _settings_or_none()
    return ui.rel(path, getattr(s, "job_search_root", None), getattr(s, "data_dir", None))


def _settings_or_none():
    try:
        return load_settings()
    except ConfigError:
        return None


def _next(*lines: str) -> None:
    print("Next: " + lines[0])
    for line in lines[1:]:
        print("      " + line)


def cmd_init(a: argparse.Namespace) -> int:
    result = onboard.init(a.data, a.workspace, a.config, force=a.force)
    print("gigflow init")
    print(*result.lines, sep="\n")
    _next("gigflow doctor")
    return 0


def cmd_doctor(_: argparse.Namespace) -> int:
    return onboard.doctor()


def cmd_jobs(a: argparse.Namespace) -> int:
    return joblist.print_jobs(_workspace(), a.jobs_dir, show_all=a.all)


def cmd_next(a: argparse.Namespace) -> int:
    return joblist.print_next(_workspace(), a.job_id, a.jobs_dir)


def _conn():
    return db.connect(load_settings().db_path)


def _model_step(what: str):
    steps = ui.Steps(1)
    steps.start(what)
    return steps


def cmd_intake(a: argparse.Namespace) -> int:
    try:
        s = _workspace()
        result = intake.intake(db.connect(s.db_path), s.job_search_root, a.url, variant=a.variant,
                               company=a.company, title=a.title, location=a.location, board=a.board)
    except (ConfigError, intake.IntakeError) as e:
        print(ui.error("intake", e))
        return 1
    print(f"{result.application_id}: stage intake (no model call)")
    print(f"wrote: {_rel(result.folder, s)}")
    print(f"posting text: {'saved in posting.md' if result.has_text else 'TODO, see archive folder'}")
    for line in result.messages:
        print(f"note: {line}")
    if not result.has_text:
        print(f"{ui.word('NEEDS YOU')} {intake.NEXT_TEXT}: paste it into {_rel(result.folder / 'posting.md', s)}, "
              f"then run: gigflow job retry {result.application_id}")
        return 2
    _next(f"gigflow job prepare {result.application_id}")
    return 0


def _retriever(s, conn, a: argparse.Namespace) -> rag.Retriever | None:
    """The retrieval over the kit, unless --no-rag (then the prompts carry the whole kit files)."""
    data_dir = getattr(s, "data_dir", None)  # a test stand-in for the settings may lack it
    if getattr(a, "no_rag", False) or data_dir is None or s.job_search_root is None:
        return None
    # Opt-in: on the labelled jobs the embeddings did not beat BM25 + 3-gram (evals-mcp-report.md). The model is read from
    # the cache of the data folder and never downloaded here.
    embedder = embed.load_embedder(data_dir) if getattr(a, "embeddings", False) else None
    return rag.Retriever(data_dir / rag.INDEX_NAME, s.job_search_root / "applications", conn, embedder=embedder)


def cmd_rag(a: argparse.Namespace) -> int:
    """Show the index of the kit (rebuilt if a kit file changed) and, with words, what it retrieves."""
    try:
        s = load_settings()
        if s.job_search_root is None or s.data_dir is None:
            raise ConfigError("The index needs the data folder and the workspace: run gigflow init.")
        embedder = embed.load_embedder(s.data_dir, download=a.download_model) if (a.embeddings or a.download_model) else None
        if a.embeddings and embedder is None:
            raise ConfigError("The embedding model is not available (package or cached files missing): "
                              "run gigflow rag --download-model.")
        if a.download_model and embedder is None:
            raise ConfigError("The embedding model could not be loaded: install it with pip install \"gigflow[embeddings]\".")
        retriever = rag.Retriever(s.data_dir / rag.INDEX_NAME, s.job_search_root / "applications", db.connect(s.db_path),
                                  method=a.method, embedder=embedder)
        if a.rebuild:
            retriever.index_path.unlink(missing_ok=True)
        index = retriever.index()
    except (ConfigError, OSError) as e:
        print(ui.error("rag", e))
        return 1
    kinds = Counter(c.kind for c in index.chunks)
    print(f"index: {len(index.chunks)} entries ({', '.join(f'{k} {n}' for k, n in sorted(kinds.items()))}); "
          f"{'rebuilt now' if retriever.rebuilt else 'up to date'}; file {_rel(retriever.index_path, s)}")
    print(f"embeddings: {index.embedder_name + ' (in use)' if index.has_dense else 'not in use (BM25 + 3-gram only)'}")
    if a.query:
        for chunk, score in index.search(" ".join(a.query), k_total=a.k, method=a.method):
            print(f"{score:.3f}  {chunk.id}: {chunk.text[:90]}")
    else:
        _next("gigflow dev rag <words>   (shows what the drafts would cite for those words)")
    return 0


def _eval_dataset(name: str):
    """`public` (the sample set of this repository), `private` (the set in the private data folder) or a path."""
    from .config import REPO_ROOT

    if name == "public":
        return REPO_ROOT / "examples" / "eval-sample"
    if name == "private":
        s = load_settings()
        if s.data_dir is None:
            raise ConfigError("The private eval set lives in the private data folder, which is not configured.")
        return s.data_dir / "evals" / "private"
    return Path(name)


SUITE_NAMES = ("grounding", "retrieval", "verdict")
PERCENT_WORDS = ("rate", "recall", "accuracy", "caught")


def suite_list(value: str) -> tuple[str, ...]:
    """--suite: all, or a comma list of grounding, retrieval, verdict. Checked before anything runs."""
    if value.strip() == "all":
        return SUITE_NAMES
    names = tuple(x.strip() for x in value.split(",") if x.strip())
    bad = [n for n in names if n not in SUITE_NAMES]
    if bad or not names:
        raise argparse.ArgumentTypeError(f"unknown suite {', '.join(bad) or repr(value)} "
                                         f"(choose from {', '.join(SUITE_NAMES)}, a comma list, or all)")
    return names


def _metric(key: str, value) -> str:
    if value is None:
        return "missing"
    return f"{value:.0%}" if any(w in key for w in PERCENT_WORDS) else f"{value:g}"


def eval_summary(run, thresholds: dict, suites: tuple[str, ...], brain_note: str) -> list[str]:
    """Four lines or so: the run, one line per suite with PASS or FAIL against the thresholds, the result."""
    lines = [f"eval {run.dataset}: {', '.join(suites)}{brain_note}"]
    met = total = 0
    for suite in suites:
        not_run = [f for f in run.failures if f.startswith(f"suite {suite} did not run")]
        if not_run:
            lines.append(f"  {suite:<10} {ui.word('FAIL', 5)} {not_run[0].split(': ', 1)[-1]}")
            continue
        parts, ok = [], True
        for key, minimum in sorted(thresholds.items()):
            name, _, metric = key.partition(".")
            if name != suite:
                continue
            value = run.suites.get(suite, {}).get(metric)
            total += 1
            good = value is not None and value + 1e-9 >= minimum
            met += good
            ok = ok and good
            parts.append(f"{metric} {_metric(metric, value)}" + ("" if good else f" (min {_metric(metric, minimum)})"))
        lines.append(f"  {suite:<10} {ui.word('PASS' if ok else 'FAIL', 5)} {', '.join(parts) or 'no thresholds'}")
    passed = not run.failures
    lines.append(f"Result: {ui.word('PASS' if passed else 'FAIL')}, {met} of {total} thresholds met. "
                 "Full tables: --verbose, or --report FILE.md")
    return lines


def cmd_eval(a: argparse.Namespace) -> int:
    from .evals import runner, verdict
    from .evals.dataset import DatasetError, load

    suites = a.suite if isinstance(a.suite, tuple) else suite_list(a.suite)
    brain_note = ""
    try:
        ds = load(_eval_dataset(a.dataset))
        brain = None
        if "verdict" in suites:
            if a.live and a.stub:
                raise DatasetError("Give --live or --stub, not both.")
            if a.live:
                brain = ClaudeCodeBrain()
                if not brain.available():
                    raise DatasetError("The Claude Code CLI is not on PATH: --live cannot run.")
                brain_note = " (verdict: live model calls)"
            else:  # --stub, said or not: no model call unless --live
                brain = verdict.StubFitBrain(ds.jobs)
                brain_note = " (verdict: stub model, no model call)"
        else:
            brain_note = " (no model call)"
        modes = tuple(x.strip() for x in a.modes.split(",") if x.strip())
        embedder = None
        if a.embedder == "stub":
            embedder = embed.HashEmbedder()
        elif a.embedder == "model":
            embedder = embed.load_embedder(load_settings().data_dir)
            if embedder is None:
                raise DatasetError("The embedding model is not available (package or cached files missing); "
                                   "run gigflow dev rag --download-model.")
        run = runner.run_eval(ds, suites, brain=brain, modes=modes, embedder=embedder)
        folder = a.out
        s = None
        if folder is None and not a.no_save:
            s = load_settings()
            folder = s.data_dir / "evals" / "history" if s.data_dir else None
    except (ConfigError, DatasetError) as e:
        print(ui.error("eval", e))
        return 2
    if getattr(a, "verbose", False):
        print(run.markdown)
    print(*eval_summary(run, ds.thresholds, suites, brain_note), sep="\n")
    if getattr(a, "report", None):
        Path(a.report).write_text(run.markdown, encoding="utf-8")
        print(f"report: {a.report}")
    if folder is not None and not a.no_save:
        json_path, md_path = runner.save(run, Path(folder))
        print(f"saved: {_rel(json_path, s)}")
    return 1 if run.failures else 0


def cmd_mcp(a: argparse.Namespace) -> int:
    from . import mcpserver  # the SDK is imported only here

    return mcpserver.run(include_personal=a.include_personal, jobs_dir=a.jobs_dir)


def cmd_fit(a: argparse.Namespace) -> int:
    try:
        s = _workspace()
        conn = db.connect(s.db_path)
        steps = _model_step("fit (one model call)")
        result = fit.run_fit(conn, s.job_search_root, a.job_id, ClaudeCodeBrain(), jobs_dir=a.jobs_dir,
                             retriever=_retriever(s, conn, a))
    except (ConfigError, fit.FitError, BrainError) as e:
        print(ui.error("fit", e))
        return 1
    steps.done()
    r = result.report
    if not r.eligible:
        print(f"NOT ELIGIBLE: {r.eligibility_reason}")
    print(f"{a.job_id}: fit {r.fit}, variant {r.variant}, eligible {'yes' if r.eligible else 'no'}")
    print(f"fit reason: {r.fit_reason}")
    print(*keywords.render(keywords.coverage(r.keywords)), sep="\n")
    for gap in r.gaps:
        print(f"gap: {gap}")
    print(f"wrote: {_rel(result.notes, s)}")
    for line in result.messages:
        print(f"note: {line}")
    _next(f"gigflow job prepare {a.job_id}")
    return 0


def cmd_propose(a: argparse.Namespace) -> int:
    try:
        s = _workspace()
        conn = db.connect(s.db_path)
        steps = _model_step("propose (one model call)")
        result = propose.run_propose(conn, s.job_search_root, a.job_id, ClaudeCodeBrain(), jobs_dir=a.jobs_dir,
                                     retriever=_retriever(s, conn, a))
    except (ConfigError, fit.FitError, BrainError) as e:
        print(ui.error("propose", e))
        return 1
    steps.done()
    p = result.proposal
    print(*keywords.render(result.coverage), sep="\n")
    print(f"{a.job_id}: variant {result.variant}, {len(p.accepted)} changes, {len(p.rejected)} rejected by the checks")
    for number, c in enumerate(p.accepted, 1):
        print(f"{number}. {c.where}: {c.keyword} [{', '.join(c.sources)}]")
        for flag in c.flags:
            print(f"   CHECK: {flag}")
    for c in p.rejected:
        print(f"rejected: {c.where or c.kind}: {'; '.join(c.rejected)}")
    for gap in p.gaps:
        print(f"gap: {gap}")
    if p.question:
        print(f"question: {p.question}")
    print(f"wrote: {_rel(result.notes, s)}")
    for line in result.messages:
        print(f"note: {line}")
    _next(f"gigflow job prepare {a.job_id}   (adds the answers and a preview)")
    return 0


def cmd_answers(a: argparse.Namespace) -> int:
    try:
        s = _workspace()
        conn = db.connect(s.db_path)
        steps = _model_step("answers (one model call at most)")
        result = formanswers.run_answers(conn, s.job_search_root, a.job_id, ClaudeCodeBrain(),
                                         load_profile(s.profile_path), jobs_dir=a.jobs_dir,
                                         use_bank=not a.no_bank, board=a.board, retriever=_retriever(s, conn, a))
    except (ConfigError, fit.FitError, BrainError, ProfileError) as e:
        print(ui.error("answers", e))
        return 1
    steps.done()
    rows = result.rows
    count = lambda src: sum(1 for r in rows if r.source == src and not r.needs)
    needs = [r for r in rows if r.needs]
    print(f"{a.job_id}: {len(rows)} fields ({result.form.board or 'form not read'}); standing {count('standing')}, "
          f"rule table {count('rules')}, bank {count('bank')}, draft {count('draft')}, need an answer {len(needs)}; {result.model_calls} model calls")
    for r in rows:
        for flag in r.flags:
            print(f"CHECK {r.field.index}. {r.field.label[:50]}: {flag}")
    for r in needs:
        print(f"needs you: {r.field.label[:70]}: {r.needs}")
    print(f"wrote: {_rel(result.notes, s)}")
    for line in result.messages:
        print(f"note: {line}")
    _next(f"gigflow job prepare {a.job_id}")
    return 0


def _workspace():
    s = load_settings()
    if s.job_search_root is None:
        raise ConfigError(NO_WORKSPACE)
    return s


_search_root = _workspace  # the old name


def cmd_prepare(a: argparse.Namespace) -> int:
    return _prepare(a)


def cmd_retry(a: argparse.Namespace) -> int:
    """Prepare again a job whose posting.md was filled in by hand."""
    a.url = None
    return _prepare(a, by_hand=True, label="retry")


def _prepare(a: argparse.Namespace, by_hand: bool = False, label: str = "prepare") -> int:
    steps = None
    try:
        s = _workspace()
        conn = db.connect(s.db_path)
        job_id = a.job_id
        if job_id and URL.match(job_id) and not a.url:  # `gigflow prepare <url>`: intake first
            a.url, job_id = job_id, None
        if a.url:
            if job_id:
                raise ConfigError("Give a job id or --url, not both.")
            steps = ui.Steps(2)
            steps.start("intake (no model call)")
        if a.url:
            if job_id:
                raise ConfigError("Give a job id or --url, not both.")
            made = intake.intake(conn, s.job_search_root, a.url, variant=a.variant, company=a.company,
                                 title=a.title, location=a.location, board=a.board)
            job_id = made.application_id
            steps.done()
            print(f"{job_id}: intake done, posting text {'saved' if made.has_text else 'TODO, see archive folder'}")
            for line in made.messages:
                print(f"note: {line}")
            if not made.has_text:
                print(f"prepare stopped: {intake.NEXT_TEXT}: paste it into {_rel(made.folder / 'posting.md', s)}, "
                      f"then run: gigflow retry {job_id}")
                return 2
        if not job_id:
            raise ConfigError("Give a job id or --url.")
        folder = review._folder(s.job_search_root, job_id, a.jobs_dir)
        posting_md = folder / "posting.md"
        if not posting_md.is_file() or intake.post_text_missing(
                posting_md, intake.MIN_PASTED_TEXT if by_hand else 1):
            print(f"{label} stopped: {intake.NEXT_TEXT}: paste it into {_rel(posting_md, s)}, then run: "
                  f"gigflow retry {job_id}")
            return 2
        if a.variant and not a.url:
            intake.set_variant_choice(folder, a.variant)
        if by_hand:
            with conn:
                if not conn.execute("SELECT 1 FROM applications WHERE id = ?", (job_id,)).fetchone():
                    # A job folder that the database does not know: the fit check is still to come.
                    fit.ensure_application(conn, job_id, fit._read(posting_md))
                    conn.execute("UPDATE applications SET stage = 'intake' WHERE id = ?", (job_id,))
                db.add_event(conn, job_id, "intake", "text added by hand")
        steps = steps or ui.Steps(1)
        steps.start("prepare: fit, changes, answers, preview (model calls)")
        result = review.run_prepare(conn, s.job_search_root, job_id, ClaudeCodeBrain(), load_profile(s.profile_path),
                                    jobs_dir=a.jobs_dir, redo=a.redo, board=a.board, use_bank=not a.no_bank,
                                    retriever=_retriever(s, conn, a))
    except (ConfigError, intake.IntakeError, fit.FitError, BrainError, ProfileError) as e:
        if steps is not None and steps.started:
            steps.failed()
        print(ui.error(label, e))
        return 1
    steps.done()
    d, b = result.data, result.build
    print(*keywords.render(d.get("keywords", [])), sep="\n")
    print(f"{job_id}: package for Review changes, stage {d['stage']}; steps: {'; '.join(result.steps)}")
    print(f"fit {d['fit'] or '?'}, variant {d['variant']}, {len(d['changes'])} changes, {len(d['answers'])} form fields, "
          f"{len(d['needs_person'])} need you")
    if d["eligible"] is False:
        print(f"{ui.word('NEEDS YOU')} NOT ELIGIBLE: {d['eligibility_reason']}")
    if b is not None:
        if b.ready:
            print(f"preview READY: {b.pages}; {b.free_pt} pt free; {b.checks_pass} checks pass, {b.checks_fail} fail")
            print(f"picture: {_rel(b.picture, s)}")
        else:
            print(f"preview NOT READY ({ui.word('NEEDS YOU')}):")
            for problem in b.problems:
                print(f"  - {problem}")
            if b.explanation:
                print(b.explanation)
    print(f"wrote: {_rel(result.review_md, s)}")
    for line in result.messages:
        print(f"note: {line}")
    _next("gigflow serve   (Review changes on the job's page), or",
          f"gigflow job approve {job_id} --changes 1,3")
    return 0 if b is None or b.ready else 2


def cmd_approve(a: argparse.Namespace) -> int:
    try:
        s = _workspace()
        result = review.run_approve(db.connect(s.db_path), s.job_search_root, a.job_id,
                                    changes=review.parse_numbers(a.changes), skip=review.parse_numbers(a.skip),
                                    jobs_dir=a.jobs_dir)
    except (ConfigError, fit.FitError) as e:
        print(ui.error("approve", e))
        return 1
    b = result.build
    if not result.ready:
        print("final build NOT READY:")
        for problem in b.problems:
            print(f"  - {problem}")
        if b.explanation:
            print(b.explanation)
    else:
        print(f"{a.job_id}: stage {review.BUILT_STAGE}; changes applied {result.approved or 'none'}, "
              f"skipped {result.skipped or 'none'}")
        print(f"build READY: {b.pages}; {b.free_pt} pt free; {b.checks_pass} checks pass, {b.checks_fail} fail")
        print(f"picture: {_rel(b.picture, s)}")
        if result.answers_txt:
            print(f"answers: {_rel(result.answers_txt, s)}")
        if result.attach:
            print(f"folder with only the resume: {_rel(result.attach, s)}")
    for line in result.messages:
        print(f"note: {line}")
    if result.ready:
        _next("gigflow serve   (Check final PDF on the job's page, then press 'The page is right')",
              f"then: gigflow job fill {a.job_id}")
    return 0 if result.ready else 2


def cmd_fill(a: argparse.Namespace) -> int:
    from . import fill  # Playwright is imported only when the browser opens

    try:
        s = _workspace()
        if s.data_dir is None:
            raise ConfigError("The form filler keeps its browser profile and the Review 2 files in the private data "
                              "folder, which is not configured.")
        conn = db.connect(s.db_path)
        folder = review._folder(s.job_search_root, a.job_id, a.jobs_dir)
        result, path = fill.run_fill(conn, s.data_dir, folder, a.job_id, load_profile(s.profile_path),
                                     dry_run=a.dry_run, keep_open=not a.close, headless=a.headless)
    except (ConfigError, fit.FitError, fill.FillError, ProfileError) as e:
        print(ui.error("fill", e))
        return 1
    filled = sum(f.status == "filled" for f in result.fields)
    wrong = [f for f in result.fields if f.status == "mismatch"]
    print(f"{a.job_id}: {filled} of {len(result.fields)} fields filled, {len(wrong)} differ, {len(result.stops)} "
          f"stops{' (dry run: nothing can be sent from it)' if result.dry_run else ''}")
    for f in wrong:
        print(f"differs: {f.label[:60]}: {f.why}")
    print(f"wrote: {_rel(path, s)}")
    _next("gigflow serve   (Check filled form), click Submit yourself in Chrome, then:",
          f"gigflow job applied {a.job_id}")
    return 0


def cmd_serve(a: argparse.Namespace) -> int:
    from .web import serve  # FastAPI and uvicorn are imported only here: the other commands do not need them

    try:
        return serve.run(a)
    except (ConfigError, serve.ServeError) as e:
        print(ui.error("serve", e))
        return 1


def cmd_discover(a: argparse.Namespace) -> int:
    """Read the public job boards of the discovery file, filter, skip what is handled, rank, write the list."""
    from datetime import date

    from . import discover, recheck, sources

    try:
        s = load_settings()
        if s.job_search_root is None or s.data_dir is None:
            raise ConfigError("discover needs the data folder and the workspace: run gigflow init.")
        config_path = a.config or s.data_dir / discover.FILE_NAME
        if not config_path.is_file():
            raise ConfigError(f"No discovery file: {config_path} (a sample is examples/discover-sample.toml).")
        config = discover.load_config(config_path)
        min_pay = discover.parse_min_pay(a.min_pay)
        conn = db.connect(s.db_path)
        tracker_csv = s.job_search_root / "applications" / "tracker.csv"
        fetcher = sources.Fetcher(delay=a.delay)
        fit_fn = None
        if not a.no_fit:
            brain = ClaudeCodeBrain()
            if not brain.available():
                raise ConfigError("The Claude Code CLI is not on PATH: run with --no-fit, or install it.")
            fit_fn = discover.make_fit_fn(s.job_search_root, brain, _retriever(s, conn, a))
        today = date.today()
        say = (lambda m: print(m, flush=True)) if a.verbose else (lambda _: None)
        result = discover.run(conn, config, fetcher, tracker_csv=tracker_csv, fit_fn=fit_fn, fit_limit=a.fit_limit,
                              today=today, only=a.company, progress=say)
        checked = None
        if a.recheck:
            known = discover.load_known(conn, tracker_csv)
            boards = {discover.norm(t.name): t.greenhouse for t in config.targets if t.greenhouse}
            skipped: list[str] = []

            def excluded(company: str) -> str:
                why = config.excluded(company)
                if why:
                    skipped.append(company)
                return why

            checked = recheck.run(conn, fetcher, a.recheck, known, boards, today, progress=say, excluded=excluded)
            result.excluded_listed = len(skipped)
        out = a.out or s.job_search_root / "applications" / f"job-list-{today.isoformat()}.md"
        text = discover.render(result, today, checked, sort_pay=a.sort_pay, min_pay=min_pay)
        Path(out).write_bytes(text.replace("\n", "\r\n").encode("utf-8"))
    except (ConfigError, discover.DiscoverError, OSError) as e:
        print(ui.error("discover", e))
        return 1
    kept = result.kept
    print(f"postings found: {result.found}; kept: {len(kept)}; high: {sum(1 for l in kept if l.fit == 'high')}; "
          f"fit checks now: {result.fit_checked}; requests: {fetcher.requests}")
    if result.excluded or result.excluded_companies:
        print(f"excluded employers or industries: {result.excluded} postings dropped, "
              f"{len(result.excluded_companies)} companies not read")
    for b in result.boards:
        if b.error:
            print(f"board not read: {b.target.name} {b.source} {b.board}: {b.error}")
    for e in result.fit_errors:
        print(f"fit check failed: {e}")
    if checked is not None:
        print(f"re-check: {len(checked)} postings, closed {sum(1 for c in checked if c.status == recheck.CLOSED)}, "
              f"excluded employers or industries skipped {len(skipped)}")
    print(f"wrote: {_rel(out, s)}")
    _next("gigflow serve   (the Leads tab), or gigflow prepare <posting url>")
    return 0


def _tracker_csv(a: argparse.Namespace) -> Path:
    if a.csv:
        return a.csv
    s = load_settings()
    if s.data_dir is None:
        raise ConfigError(NO_DATA)
    return s.data_dir / "tracker.csv"


def cmd_import_tracker(a: argparse.Namespace) -> int:
    csv = _tracker_csv(a)
    if not Path(csv).is_file():
        raise ConfigError(f"No tracker file: {csv}")
    n = tracker.import_csv(_conn(), csv)
    side = tracker.dismissed_path(csv)
    print(f"imported {n} rows from {_rel(csv)}"
          + (f", and the leads marked Not interested from {side.name}" if side.is_file() else ""))
    return 0


def cmd_export_tracker(a: argparse.Namespace) -> int:
    csv = _tracker_csv(a)
    n = tracker.export_csv(_conn(), csv)
    side = tracker.dismissed_path(csv)
    print(f"exported {n} rows to {_rel(csv)}" + (f"; leads marked Not interested: {side.name}" if side.is_file() else ""))
    return 0


def _application_of(file: Path, given: str | None) -> str:
    """--application, or the job whose folder holds the answers file."""
    if given:
        return given
    s = load_settings()
    if s.job_search_root is not None:
        jobs = (s.job_search_root / "applications" / "jobs").resolve()
        try:
            return Path(file).resolve().relative_to(jobs).parts[0]
        except (ValueError, IndexError):
            pass
    raise ConfigError("Give --application <job id>: the answers file is not inside a job folder.")


def cmd_seed_answers(a: argparse.Namespace) -> int:
    if not Path(a.file).is_file():
        raise ConfigError(f"No answers file: {a.file}")
    application = _application_of(a.file, a.application)
    approved_on = a.approved_on or date.today().isoformat()
    n = answers.seed_from_file(_conn(), a.file, approved_on, application)
    print(f"added {n} answers (job {application}, approved on {approved_on})")
    return 0


def cmd_applied(a: argparse.Namespace) -> int:
    from . import records

    s = _workspace()
    jobs = joblist.jobs_dir_of(s, a.jobs_dir)
    rec = records.mark_applied(db.connect(s.db_path), jobs, s.data_dir, a.job_id, applied_on=a.on, note=a.note)
    print(f"{a.job_id}: Applied on {a.on or date.today().isoformat()}; follow up on {rec.follow_up}")
    for line in rec.notes:
        print(f"note: {line}")
    _next(f"gigflow job outcome {a.job_id} interview|offer|rejected|withdrawn   (when you hear back)")
    return 0


def cmd_outcome(a: argparse.Namespace) -> int:
    from . import records

    s = _workspace()
    outcome = "applied" if a.outcome == "no-answer" else a.outcome
    notes = records.set_outcome(db.connect(s.db_path), joblist.jobs_dir_of(s, a.jobs_dir), a.job_id, outcome, on=a.on)
    print(f"{a.job_id}: {a.outcome} on {a.on or date.today().isoformat()}")
    for line in notes:
        print(f"note: {line}")
    return 0


HOOK_MARK = "gigflow privacy guard"


def cmd_install_hooks(a: argparse.Namespace) -> int:
    git_dir = Path(subprocess.run(["git", "rev-parse", "--git-common-dir"], cwd=REPO_ROOT, check=True,
                                  capture_output=True, text=True).stdout.strip())
    hooks_dir = (REPO_ROOT / git_dir if not git_dir.is_absolute() else git_dir) / "hooks"
    for name in ("pre-commit", "commit-msg"):
        target = hooks_dir / name
        if a.uninstall:
            if target.is_file() and HOOK_MARK in target.read_text(encoding="utf-8", errors="replace"):
                if not a.dry_run:
                    target.unlink()
                print(f"{'would remove' if a.dry_run else 'removed'} {target}")
            else:
                print(f"left alone {target} ({'not a gigflow hook' if target.is_file() else 'not there'})")
            continue
        if a.dry_run:
            print(f"would install {target}" + (" (replacing the file there)" if target.is_file() else ""))
            continue
        hooks_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPO_ROOT / "hooks" / name, target)
        target.chmod(0o755)
        print(f"installed {target}")
    return 0


# --- the parser ------------------------------------------------------------------------------------

DESCRIPTION = "GigFlow: tailor a resume and draft form answers from your own records; you approve and submit."
EPILOG = """typical flow:
  gigflow init                      make the data folder, the workspace and ~/.gigflow.toml (first run)
  gigflow doctor                    what is set up, and the next command
  gigflow discover                  find open postings (or start from a link you have)
  gigflow job prepare <url>         intake, fit, changes, answers, preview (model calls)
  gigflow serve                     Review changes on the dashboard, then Check final PDF
  gigflow job fill <job>            fill the form in Chrome; it stops before Submit
                                    Check filled form, click Submit yourself, then:
  gigflow job applied <job>         record it; later: gigflow job outcome <job> interview
  gigflow jobs / gigflow next <job> where each job stands and what to run next

words used here and on the dashboard:
  Review changes     you read the proposed resume changes (each with its sources) and approve the ones you want
  Check final PDF    you look at the built resume page before anything is filled
  Check filled form  you look at the form GigFlow filled in Chrome, before you click Submit yourself

"(no model call)" and "(one model call)" in the help say which commands use the claude CLI.
Old command names (gigflow fit, gigflow eval, ...) still work. Add --debug to see a full traceback."""


class _Formatter(argparse.RawDescriptionHelpFormatter):
    def __init__(self, prog):
        super().__init__(prog, max_help_position=30, width=118)


def _common() -> argparse.ArgumentParser:
    """Options every command takes; given after the command they still count (defaults stay on the top parser)."""
    c = argparse.ArgumentParser(add_help=False)
    c.add_argument("--jobs-dir", type=Path, default=argparse.SUPPRESS,
                   help="folder of the job folders (default: applications/jobs in the workspace)")
    c.add_argument("--debug", action="store_true", default=argparse.SUPPRESS,
                   help="show the full traceback of an error")
    return c


COMMON = _common()


def _rag_flags(s: argparse.ArgumentParser) -> None:
    s.add_argument("--no-rag", action="store_true", help="give the model the whole kit files, not retrieved entries")
    s.add_argument("--embeddings", action="store_true",
                   help="add the local embedding model to the ranking (off by default: no gain measured)")


def _job_arg(s: argparse.ArgumentParser) -> None:
    s.add_argument("job_id", metavar="job", help="a job id, or the start of one (gigflow jobs lists them)")


def _posting_flags(s: argparse.ArgumentParser, hidden: bool = False) -> None:
    h = (lambda text: argparse.SUPPRESS) if hidden else (lambda text: text)
    s.add_argument("--company", default="", help=h("company name, when the page does not give it"))
    s.add_argument("--title", default="", help=h("job title, when the page does not give it"))
    s.add_argument("--location", default="", help=h("place of the job, when the page does not give it"))


def b_init(s):
    s.add_argument("--data", type=Path, help="the private data folder (default: the configured one, or ~/gigflow-data)")
    s.add_argument("--workspace", type=Path,
                   help="the workspace with the kit and job folders (default: the configured one, or <data>/workspace "
                        "with the made-up sample kit)")
    s.add_argument("--config", type=Path, help="settings file to write (default: GIGFLOW_CONFIG or ~/.gigflow.toml)")
    s.add_argument("--force", action="store_true", help="change settings that the file already sets to other folders")


def b_doctor(s):
    pass


def b_jobs(s):
    s.add_argument("--all", action="store_true", help="also list archived jobs (skipped, closed, rejected, withdrawn)")


def b_next(s):
    _job_arg(s)


def b_intake(s):
    s.add_argument("url", help="link to the job posting")
    s.add_argument("--variant", choices=intake.VARIANTS, default=None,
                   help="base resume; the fit step keeps it (default: the fit step chooses)")
    _posting_flags(s)
    s.add_argument("--board", default="", help="Greenhouse board name, for links on a company site")


def b_fit(s):
    _job_arg(s)
    _rag_flags(s)


def b_propose(s):
    _job_arg(s)
    _rag_flags(s)


def b_answers(s):
    _job_arg(s)
    s.add_argument("--no-bank", action="store_true", help="do not reuse answers of the answer bank")
    s.add_argument("--board", default="", help="Greenhouse board name, for links on a company site")
    _rag_flags(s)


def b_prepare(s):
    s.add_argument("job_id", nargs="?", metavar="job-or-url",
                   help="a job id (or the start of one), or a posting link: then intake runs first")
    s.add_argument("--url", help="posting link (same as giving the link as the argument)")
    s.add_argument("--variant", choices=intake.VARIANTS, default=None,
                   help="base resume; the fit step keeps it (default: the fit step chooses; "
                        "for a job whose fit already ran, add --redo)")
    _posting_flags(s)
    s.add_argument("--redo", action="store_true", help="run the steps again even if their files exist")
    s.add_argument("--no-bank", action="store_true", help="do not reuse answers of the answer bank")
    s.add_argument("--board", default="", help="Greenhouse board name, for links on a company site")
    _rag_flags(s)


def b_retry(s):
    _job_arg(s)
    s.add_argument("--variant", choices=intake.VARIANTS, default=None, help="base resume; the fit step keeps it")
    s.add_argument("--redo", action="store_true", help="run the steps again even if their files exist")
    s.add_argument("--no-bank", action="store_true", help="do not reuse answers of the answer bank")
    s.add_argument("--board", default="", help="Greenhouse board name, for links on a company site")
    _posting_flags(s, hidden=True)
    _rag_flags(s)
    s.set_defaults(url=None)


def b_approve(s):
    _job_arg(s)
    s.add_argument("--changes", help="numbers of the changes to apply, for example 1,3 (default: all)")
    s.add_argument("--skip", help="numbers of the changes to leave out, for example 2")


def b_fill(s):
    _job_arg(s)
    s.add_argument("--dry-run", action="store_true",
                   help="any stage, standing and bank answers only (unapproved drafts stay empty); for a test")
    s.add_argument("--close", action="store_true",
                   help="close the browser after the screenshots (default: it stays open for you)")
    s.add_argument("--headless", action="store_true", help="no browser window (tests)")


def b_applied(s):
    _job_arg(s)
    s.add_argument("--on", help="the day you submitted, YYYY-MM-DD (default: today)")
    s.add_argument("--note", default="", help="a note kept with the job, for example where you applied")


def b_outcome(s):
    _job_arg(s)
    s.add_argument("outcome", choices=("interview", "offer", "rejected", "withdrawn", "no-answer"),
                   help="what came of it; no-answer goes back to waiting")
    s.add_argument("--on", help="the day, YYYY-MM-DD (default: today)")


def b_rag(s):
    s.add_argument("query", nargs="*", help="words to search")
    s.add_argument("--k", type=int, default=10, help="entries to show (default 10)")
    s.add_argument("--method", choices=("auto", "all", "hybrid", "bm25", "trigram", "dense"), default="auto",
                   help="hybrid is BM25 + 3-gram; all adds the embeddings; auto = all if the model is there")
    s.add_argument("--embeddings", action="store_true",
                   help="add the local embedding model to the ranking (it must be downloaded)")
    s.add_argument("--download-model", action="store_true",
                   help="download the embedding model into the private data folder (needs gigflow[embeddings])")
    s.add_argument("--rebuild", action="store_true", help="build the index again")


def b_eval(s):
    s.add_argument("--dataset", default="public",
                   help="public (the sample set, default), private, or a folder with an eval.json")
    s.add_argument("--suite", type=suite_list, default=("grounding", "retrieval"),
                   help="grounding, retrieval, verdict (a comma list) or all (default: grounding,retrieval)")
    s.add_argument("--live", action="store_true", help="the verdict suite calls the Claude Code CLI (real model calls)")
    s.add_argument("--stub", action="store_true",
                   help="the verdict suite uses the canned replies of the dataset (the default without --live)")
    s.add_argument("--modes", default="rag", help="verdict prompts: rag, whole or rag,whole (whole doubles the calls)")
    s.add_argument("--verbose", action="store_true", help="print the full tables, not only the summary")
    s.add_argument("--report", type=Path, metavar="FILE.md", help="write the full tables to this Markdown file")
    s.add_argument("--out", type=Path,
                   help="folder for the result files (default: evals/history in the private data folder)")
    s.add_argument("--no-save", action="store_true", help="print only: no result files")
    s.add_argument("--embedder", choices=("off", "model", "stub"), default="off",
                   help="retrieval suite: add the dense ranker: the cached local model, or a deterministic stub (tests)")


def b_mcp(s):
    s.add_argument("--include-personal", action="store_true",
                   help="do not remove contact data and standing answers from the output (default: removed)")


def b_serve(s):
    s.add_argument("--port", type=int, default=8765, help="port (default 8765)")
    s.add_argument("--lan", action="store_true", help="serve on the home network address (an access token is required)")
    s.add_argument("--host", help="serve on this address instead (a non-loopback address needs the access token)")
    s.add_argument("--require-token", action="store_true", help="ask for the access token on loopback too")


def b_discover(s):
    s.add_argument("--config", type=Path, help="discovery file (default: discover.toml in the private data folder)")
    s.add_argument("--out", type=Path, help="the Markdown list (default: applications/job-list-<today>.md)")
    s.add_argument("--fit-limit", type=int, default=None,
                   help="new fit checks in this run (default: fit_limit of the file, 15)")
    s.add_argument("--no-fit", action="store_true", help="no model call: the list is ranked by date only")
    s.add_argument("--company", action="append", default=[], help="only this company (repeatable)")
    s.add_argument("--recheck", action="append", type=Path, default=[],
                   help="an older job list (CSV or Markdown) whose postings are checked again (repeatable)")
    s.add_argument("--delay", type=float, default=1.0, help="seconds between two requests to the same host (default 1)")
    s.add_argument("--sort-pay", action="store_true", help="order the list by stated pay, highest first (no pay last)")
    s.add_argument("--min-pay", action="append", default=[], metavar="[CUR:]AMOUNT",
                   help="hide posts whose stated yearly pay tops out below this (e.g. 120k, CAD:120000, USD:150k; "
                        "repeatable); posts with no stated pay stay listed")
    s.add_argument("--verbose", action="store_true", help="print each step")
    s.add_argument("--no-rag", action="store_true", help="give the model the whole kit files, not retrieved entries")
    s.add_argument("--embeddings", action="store_true", help=argparse.SUPPRESS)


def b_tracker(s):
    s.add_argument("csv", type=Path, nargs="?", help="the tracker CSV (default: tracker.csv in the data folder)")


def b_seed(s):
    s.add_argument("file", type=Path, help="an answers file (questions and approved answers)")
    s.add_argument("--application", help="the job the answers were approved for (default: the job folder of the file)")
    s.add_argument("--approved-on", help="the day they were approved, YYYY-MM-DD (default: today)")


def b_hooks(s):
    s.add_argument("--dry-run", action="store_true", help="say what would be installed or removed; change nothing")
    s.add_argument("--uninstall", action="store_true", help="remove the gigflow hooks (other hooks are left alone)")


def b_guard(s):
    s.add_argument("args", nargs=argparse.REMAINDER, help="--staged, --all, --message-file FILE or paths (see --help)")


# name, group, help, builder, fn, example. Group None = top level.
COMMANDS = (
    ("init", None, "make the data folder, profile, database, workspace and settings file (no model call)",
     b_init, "cmd_init", "gigflow init --data D:\\gigflow-data"),
    ("doctor", None, "what is set up (OK / MISSING / OPTIONAL) and the next command (no model call)",
     b_doctor, "cmd_doctor", "gigflow doctor"),
    ("jobs", None, "list the jobs: company, title, stage, next step, age (no model call)",
     b_jobs, "cmd_jobs", "gigflow jobs --all"),
    ("next", None, "the next command for one job (no model call)", b_next, "cmd_next", "gigflow next 2026-12-20-acme"),
    ("discover", None, "find open postings on public job boards and write a ranked list (model calls unless --no-fit)",
     b_discover, "cmd_discover", "gigflow discover --no-fit --sort-pay"),
    ("serve", None, "the dashboard on http://127.0.0.1:8765, this PC only (no model call; Prepare there makes some)",
     b_serve, "cmd_serve", "gigflow serve --port 8765"),
    ("intake", "job", "make the job folder for a posting link (no model call)",
     b_intake, "cmd_intake", "gigflow job intake https://boards.greenhouse.io/acme/jobs/123"),
    ("fit", "job", "check how well a job fits (one model call)", b_fit, "cmd_fit", "gigflow job fit 2026-12-20-acme"),
    ("propose", "job", "propose resume changes for a job (one model call)",
     b_propose, "cmd_propose", "gigflow job propose 2026-12-20-acme"),
    ("answers", "job", "draft the answers of the application form (one model call at most)",
     b_answers, "cmd_answers", "gigflow job answers 2026-12-20-acme"),
    ("prepare", "job", "fit, changes, answers and a preview, ready for Review changes (model calls)",
     b_prepare, "cmd_prepare", "gigflow job prepare https://jobs.ashbyhq.com/acme/123"),
    ("retry", "job", "prepare again a job whose posting.md you filled in by hand (model calls)",
     b_retry, "cmd_retry", "gigflow job retry 2026-12-20-acme"),
    ("approve", "job", "apply the approved changes and build the final PDF (no model call)",
     b_approve, "cmd_approve", "gigflow job approve 2026-12-20-acme --changes 1,3"),
    ("fill", "job", "fill the application form in Chrome up to Check filled form; never submits (no model call)",
     b_fill, "cmd_fill", "gigflow job fill 2026-12-20-acme"),
    ("applied", "job", "record that you submitted the application yourself (no model call)",
     b_applied, "cmd_applied", "gigflow job applied 2026-12-20-acme --on 2026-12-20"),
    ("outcome", "job", "record what came of an application: interview, offer, rejected, withdrawn (no model call)",
     b_outcome, "cmd_outcome", "gigflow job outcome 2026-12-20-acme interview"),
    ("import-tracker", "data", "import a tracker CSV into the database (no model call)",
     b_tracker, "cmd_import_tracker", "gigflow data import-tracker tracker.csv"),
    ("export-tracker", "data", "export the database to a tracker CSV (no model call)",
     b_tracker, "cmd_export_tracker", "gigflow data export-tracker"),
    ("seed-answers", "data", "add approved answers from an answers file to the answer bank (no model call)",
     b_seed, "cmd_seed_answers", "gigflow data seed-answers answers.md --application 2026-12-20-acme"),
    ("eval", "dev", "run the evals on a labelled dataset: grounding, retrieval, verdict (no model call without --live)",
     b_eval, "cmd_eval", "gigflow dev eval --suite all"),
    ("rag", "dev", "show the retrieval index of the kit; with words, what it retrieves (no model call)",
     b_rag, "cmd_rag", "gigflow dev rag screen reader accessibility"),
    ("mcp", "dev", "read-only MCP server on stdio over the kit, answer bank, tracker and packages (no model call)",
     b_mcp, "cmd_mcp", "gigflow dev mcp"),
    ("guard", "dev", "the privacy check the git hooks run (no model call)",
     b_guard, None, "gigflow dev guard --all"),
    ("install-hooks", "dev", "install the privacy guard git hooks (no model call)",
     b_hooks, "cmd_install_hooks", "gigflow dev install-hooks --dry-run"),
)
GROUPS = (
    ("job", "one job, step by step: intake, fit, propose, answers, prepare, retry, approve, fill, applied, outcome"),
    ("data", "move data in and out: import-tracker, export-tracker, seed-answers"),
    ("dev", "for developers: eval, rag, mcp, guard, install-hooks"),
)
JOB_COMMANDS = {"fit", "propose", "answers", "prepare", "retry", "approve", "fill", "applied", "outcome", "next"}


def _add(sub, name: str, help_text: str | None, builder, fn_name, example: str, prog_name: str):
    kw = {"help": help_text} if help_text else {}  # no help: a hidden alias (not listed)
    desc = COMMANDS_BY_NAME[name][2]
    if name == "serve":
        desc += ("\nDefault address: http://127.0.0.1:8765 (loopback, this PC only, no token). --lan opens it to the "
                 "home network and then requires the access token it prints.")
    p = sub.add_parser(name, parents=[COMMON], description=desc, epilog=f"example:\n  {example}",
                       formatter_class=_Formatter, **kw)
    builder(p)
    p.set_defaults(fn=globals()[fn_name] if fn_name else None, command_name=name)
    return p


COMMANDS_BY_NAME = {c[0]: c for c in COMMANDS}


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="gigflow", description=DESCRIPTION, epilog=EPILOG, formatter_class=_Formatter)
    p.add_argument("--version", action="version", version=f"gigflow {__version__}")
    p.add_argument("--jobs-dir", type=Path, default=None,
                   help="folder of the job folders (default: applications/jobs in the workspace)")
    p.add_argument("--debug", action="store_true", default=False, help="show the full traceback of an error")
    sub = p.add_subparsers(dest="command", required=True, metavar="<command>", title="commands")
    groups = {}
    top = [c for c in COMMANDS if c[1] is None]
    for name, _, help_text, builder, fn, example in top:
        _add(sub, name, help_text, builder, fn, example, name)
    for gname, ghelp in GROUPS:
        g = sub.add_parser(gname, help=ghelp, description=ghelp, formatter_class=_Formatter, parents=[COMMON])
        groups[gname] = g.add_subparsers(dest="subcommand", required=True, metavar=f"<{gname} command>",
                                         title=f"{gname} commands")
    for name, group, help_text, builder, fn, example in COMMANDS:
        if group:
            _add(groups[group], name, help_text, builder, fn, example, name)
            _add(sub, name, None, builder, fn, example, name)  # the old flat name: works, not listed
    return p


def _message(e: BaseException) -> str:
    if isinstance(e, OSError) and e.strerror and e.filename:
        return f"{e.strerror}: {e.filename}"
    return str(e) or type(e).__name__


def _ours(e: BaseException) -> bool:
    return isinstance(e, (OSError, ValueError, joblist.JobNotFound)) or type(e).__module__.startswith("gigflow")


def _resolve_job(args: argparse.Namespace) -> None:
    """Accept a unique prefix of a job id; an unknown id gets a message that lists the known ones."""
    given = getattr(args, "job_id", None)
    if getattr(args, "command_name", "") not in JOB_COMMANDS or not given or URL.match(given):
        return
    try:
        s = load_settings()
        jobs = joblist.jobs_dir_of(s, args.jobs_dir)
        if s.data_dir is None or not s.db_path.is_file():
            return  # the command says what is missing
    except ConfigError:
        return
    args.job_id = joblist.resolve(given, joblist.known_ids(db.connect(s.db_path), jobs))


def main(argv: list[str] | None = None) -> None:
    argv = list(sys.argv[1:] if argv is None else argv)
    # The guard parses its own options (the git hooks call it): `gigflow guard ...` and `gigflow dev guard ...`.
    for prefix in (["guard"], ["dev", "guard"]):
        if argv[:len(prefix)] == prefix:
            sys.exit(guard.run(argv[len(prefix):]))
    args = build_parser().parse_args(argv)
    try:
        _resolve_job(args)
        code = args.fn(args)
    except KeyboardInterrupt:
        print("gigflow: stopped", file=sys.stderr)
        sys.exit(130)
    except Exception as e:
        if args.debug or not _ours(e):
            raise
        print(f"gigflow: {ui.word('ERROR', stream=sys.stderr)} {_message(e)}", file=sys.stderr)
        print("(add --debug for the full traceback)", file=sys.stderr)
        sys.exit(1)
    sys.exit(code)


if __name__ == "__main__":
    main()
