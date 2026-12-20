"""Command line entry point: `gigflow <command>`."""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from collections import Counter
from pathlib import Path

from . import __version__, answers, db, embed, fit, formanswers, guard, intake, keywords, propose, rag, review, tracker
from .brain import BrainError, ClaudeCodeBrain, find_claude_cli
from .config import REPO_ROOT, ROOT_ENV_VAR, ConfigError, load_settings
from .profile import ProfileError, load_profile


def cmd_doctor(_: argparse.Namespace) -> int:
    print(f"gigflow {__version__}, Python {sys.version.split()[0]}")
    try:
        s = load_settings()
    except ConfigError as e:
        print(f"config: ERROR {e}")
        return 1
    print(f"private data: {s.data_dir or 'not configured (sample profile only)'} [{s.source}]")
    print(f"profile: {s.profile_path} ({'found' if s.profile_path.is_file() else 'missing'})")
    if s.is_private:
        print(f"database: {s.db_path} ({'found' if s.db_path.is_file() else 'missing'})")
        bl = s.blocklist_path
        print(f"blocklist: {bl} ({'found' if bl and bl.is_file() else 'missing'})")
    if s.profile_path.is_file():
        load_profile(s.profile_path)
        print("profile: valid")
    print(f"job search folder: {s.job_search_root or 'not configured'}")
    cli = find_claude_cli()
    print(f"claude CLI: {cli or 'NOT on PATH'}")
    return 0


def _conn():
    return db.connect(load_settings().db_path)


def cmd_intake(a: argparse.Namespace) -> int:
    try:
        s = load_settings()
        if s.job_search_root is None:
            raise ConfigError(f"No job search folder configured. Set {ROOT_ENV_VAR} or job_search_root.")
        result = intake.intake(db.connect(s.db_path), s.job_search_root, a.url, variant=a.variant,
                               company=a.company, title=a.title, location=a.location, board=a.board)
    except (ConfigError, intake.IntakeError) as e:
        print(f"intake: ERROR {e}")
        return 1
    print(f"{result.application_id}: stage intake")
    print(f"folder: {result.folder}")
    print(f"posting text: {'saved in posting.md' if result.has_text else 'TODO, see archive folder'}")
    for line in result.messages:
        print(f"note: {line}")
    if not result.has_text:
        print(f"{intake.NEXT_TEXT}: paste it into {result.folder / 'posting.md'}, then run: "
              f"gigflow retry {result.application_id}")
        return 2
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
            raise ConfigError("The index needs the private data folder and the job search folder.")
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
        print(f"rag: ERROR {e}")
        return 1
    kinds = Counter(c.kind for c in index.chunks)
    print(f"index: {len(index.chunks)} entries ({', '.join(f'{k} {n}' for k, n in sorted(kinds.items()))}); "
          f"{'rebuilt now' if retriever.rebuilt else 'up to date'}; file {retriever.index_path}")
    print(f"embeddings: {index.embedder_name + ' (in use)' if index.has_dense else 'not in use (BM25 + 3-gram only)'}")
    if a.query:
        for chunk, score in index.search(" ".join(a.query), k_total=a.k, method=a.method):
            print(f"{score:.3f}  {chunk.id}: {chunk.text[:90]}")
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


def cmd_eval(a: argparse.Namespace) -> int:
    from .evals import runner, verdict
    from .evals.dataset import DatasetError, load

    suites = runner.SUITES if a.suite == "all" else tuple(x.strip() for x in a.suite.split(",") if x.strip())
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
            elif a.stub:
                brain = verdict.StubFitBrain(ds.jobs)
            else:
                raise DatasetError("The verdict suite calls a model: add --live (the Claude Code CLI) or --stub "
                                   "(the canned replies of a public set).")
        modes = tuple(x.strip() for x in a.modes.split(",") if x.strip())
        embedder = None
        if a.embedder == "stub":
            embedder = embed.HashEmbedder()
        elif a.embedder == "model":
            embedder = embed.load_embedder(load_settings().data_dir)
            if embedder is None:
                raise DatasetError("The embedding model is not available (package or cached files missing); "
                                   "run gigflow rag --download-model.")
        run = runner.run_eval(ds, suites, brain=brain, modes=modes, embedder=embedder)
        folder = a.out
        if folder is None and not a.no_save:
            s = load_settings()
            folder = s.data_dir / "evals" / "history" if s.data_dir else None
    except (ConfigError, DatasetError) as e:
        print(f"eval: ERROR {e}")
        return 2
    print(run.markdown)
    if folder is not None and not a.no_save:
        json_path, md_path = runner.save(run, Path(folder))
        print(f"saved: {json_path}")
    return 1 if run.failures else 0


def cmd_mcp(a: argparse.Namespace) -> int:
    from . import mcpserver  # the SDK is imported only here

    return mcpserver.run(include_personal=a.include_personal, jobs_dir=a.jobs_dir)


def cmd_fit(a: argparse.Namespace) -> int:
    try:
        s = load_settings()
        if s.job_search_root is None:
            raise ConfigError(f"No job search folder configured. Set {ROOT_ENV_VAR} or job_search_root.")
        conn = db.connect(s.db_path)
        result = fit.run_fit(conn, s.job_search_root, a.job_id, ClaudeCodeBrain(), jobs_dir=a.jobs_dir,
                             retriever=_retriever(s, conn, a))
    except (ConfigError, fit.FitError, BrainError) as e:
        print(f"fit: ERROR {e}")
        return 1
    r = result.report
    if not r.eligible:
        print(f"NOT ELIGIBLE: {r.eligibility_reason}")
    print(f"{a.job_id}: fit {r.fit}, variant {r.variant}, eligible {'yes' if r.eligible else 'no'}")
    print(f"fit reason: {r.fit_reason}")
    print(*keywords.render(keywords.coverage(r.keywords)), sep="\n")
    for gap in r.gaps:
        print(f"gap: {gap}")
    print(f"analysis: {result.notes}")
    for line in result.messages:
        print(f"note: {line}")
    return 0


def cmd_propose(a: argparse.Namespace) -> int:
    try:
        s = load_settings()
        if s.job_search_root is None:
            raise ConfigError(f"No job search folder configured. Set {ROOT_ENV_VAR} or job_search_root.")
        conn = db.connect(s.db_path)
        result = propose.run_propose(conn, s.job_search_root, a.job_id, ClaudeCodeBrain(), jobs_dir=a.jobs_dir,
                                     retriever=_retriever(s, conn, a))
    except (ConfigError, fit.FitError, BrainError) as e:
        print(f"propose: ERROR {e}")
        return 1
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
    print(f"proposal: {result.notes}")
    for line in result.messages:
        print(f"note: {line}")
    return 0


def cmd_answers(a: argparse.Namespace) -> int:
    try:
        s = load_settings()
        if s.job_search_root is None:
            raise ConfigError(f"No job search folder configured. Set {ROOT_ENV_VAR} or job_search_root.")
        conn = db.connect(s.db_path)
        result = formanswers.run_answers(conn, s.job_search_root, a.job_id, ClaudeCodeBrain(),
                                         load_profile(s.profile_path), jobs_dir=a.jobs_dir,
                                         use_bank=not a.no_bank, board=a.board, retriever=_retriever(s, conn, a))
    except (ConfigError, fit.FitError, BrainError, ProfileError) as e:
        print(f"answers: ERROR {e}")
        return 1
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
    print(f"answers: {result.notes}")
    for line in result.messages:
        print(f"note: {line}")
    return 0


def _search_root():
    s = load_settings()
    if s.job_search_root is None:
        raise ConfigError(f"No job search folder configured. Set {ROOT_ENV_VAR} or job_search_root.")
    return s


def cmd_prepare(a: argparse.Namespace) -> int:
    return _prepare(a)


def cmd_retry(a: argparse.Namespace) -> int:
    """Prepare again a job whose posting.md was filled in by hand."""
    a.url = None
    return _prepare(a, by_hand=True)


def _prepare(a: argparse.Namespace, by_hand: bool = False) -> int:
    try:
        s = _search_root()
        conn = db.connect(s.db_path)
        job_id = a.job_id
        if a.url:
            if job_id:
                raise ConfigError("Give a job id or --url, not both.")
            made = intake.intake(conn, s.job_search_root, a.url, variant=a.variant, company=a.company,
                                 title=a.title, location=a.location, board=a.board)
            job_id = made.application_id
            print(f"{job_id}: intake done, posting text {'saved' if made.has_text else 'TODO, see archive folder'}")
            for line in made.messages:
                print(f"note: {line}")
            if not made.has_text:
                print(f"prepare stopped: {intake.NEXT_TEXT}: paste it into {made.folder / 'posting.md'}, "
                      f"then run: gigflow retry {job_id}")
                return 2
        if not job_id:
            raise ConfigError("Give a job id or --url.")
        folder = review._folder(s.job_search_root, job_id, a.jobs_dir)
        posting_md = folder / "posting.md"
        if not posting_md.is_file() or intake.post_text_missing(
                posting_md, intake.MIN_PASTED_TEXT if by_hand else 1):
            print(f"prepare stopped: {intake.NEXT_TEXT}: paste it into {posting_md}, then run: "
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
        result = review.run_prepare(conn, s.job_search_root, job_id, ClaudeCodeBrain(), load_profile(s.profile_path),
                                    jobs_dir=a.jobs_dir, redo=a.redo, board=a.board, use_bank=not a.no_bank,
                                    retriever=_retriever(s, conn, a))
    except (ConfigError, intake.IntakeError, fit.FitError, BrainError, ProfileError) as e:
        print(f"prepare: ERROR {e}")
        return 1
    d, b = result.data, result.build
    print(*keywords.render(d.get("keywords", [])), sep="\n")
    print(f"{job_id}: Review 1 package, stage {d['stage']}; steps: {'; '.join(result.steps)}")
    print(f"fit {d['fit'] or '?'}, variant {d['variant']}, {len(d['changes'])} changes, {len(d['answers'])} form fields, "
          f"{len(d['needs_person'])} need you")
    if d["eligible"] is False:
        print(f"NOT ELIGIBLE: {d['eligibility_reason']}")
    if b is not None:
        if b.ready:
            print(f"preview READY: {b.pages}; {b.free_pt} pt free; {b.checks_pass} checks pass, {b.checks_fail} fail")
            print(f"picture: {b.picture}")
        else:
            print("preview NOT READY:")
            for problem in b.problems:
                print(f"  - {problem}")
            if b.explanation:
                print(b.explanation)
    print(f"review: {result.review_md}")
    for line in result.messages:
        print(f"note: {line}")
    return 0 if b is None or b.ready else 2


def cmd_approve(a: argparse.Namespace) -> int:
    try:
        s = _search_root()
        result = review.run_approve(db.connect(s.db_path), s.job_search_root, a.job_id,
                                    changes=review.parse_numbers(a.changes), skip=review.parse_numbers(a.skip),
                                    jobs_dir=a.jobs_dir)
    except (ConfigError, fit.FitError) as e:
        print(f"approve: ERROR {e}")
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
        print("next: look at the final page on the Review card of the dashboard and press 'The page is right' "
              f"(stage {review.APPROVED_STAGE})")
        print(f"build READY: {b.pages}; {b.free_pt} pt free; {b.checks_pass} checks pass, {b.checks_fail} fail")
        print(f"picture: {b.picture}")
        if result.answers_txt:
            print(f"answers: {result.answers_txt}")
        if result.attach:
            print(f"folder with only the resume: {result.attach}")
    for line in result.messages:
        print(f"note: {line}")
    return 0 if result.ready else 2


def cmd_fill(a: argparse.Namespace) -> int:
    from . import fill  # Playwright is imported only when the browser opens

    try:
        s = _search_root()
        if s.data_dir is None:
            raise ConfigError("The form filler keeps its browser profile and the Review 2 files in the private data "
                              "folder, which is not configured.")
        conn = db.connect(s.db_path)
        folder = review._folder(s.job_search_root, a.job_id, a.jobs_dir)
        result, path = fill.run_fill(conn, s.data_dir, folder, a.job_id, load_profile(s.profile_path),
                                     dry_run=a.dry_run, keep_open=not a.close, headless=a.headless)
    except (ConfigError, fit.FitError, fill.FillError, ProfileError) as e:
        print(f"fill: ERROR {e}")
        return 1
    filled = sum(f.status == "filled" for f in result.fields)
    wrong = [f for f in result.fields if f.status == "mismatch"]
    print(f"{a.job_id}: {filled} of {len(result.fields)} fields filled, {len(wrong)} differ, {len(result.stops)} "
          f"stops{' (dry run: nothing can be sent from it)' if result.dry_run else ''}")
    for f in wrong:
        print(f"differs: {f.label[:60]}: {f.why}")
    print(f"review 2: {path}")
    return 0


def cmd_serve(a: argparse.Namespace) -> int:
    from .web import serve  # FastAPI and uvicorn are imported only here: the other commands do not need them

    try:
        return serve.run(a)
    except (ConfigError, serve.ServeError) as e:
        print(f"serve: ERROR {e}")
        return 1


def cmd_discover(a: argparse.Namespace) -> int:
    """Read the public job boards of the discovery file, filter, skip what is handled, rank, write the list."""
    from datetime import date

    from . import discover, recheck, sources

    try:
        s = load_settings()
        if s.job_search_root is None or s.data_dir is None:
            raise ConfigError("discover needs the private data folder and the job search folder.")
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
        print(f"discover: ERROR {e}")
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
    print(f"list: {out}")
    return 0


def cmd_import_tracker(a: argparse.Namespace) -> int:
    n = tracker.import_csv(_conn(), a.csv)
    side = tracker.dismissed_path(a.csv)
    print(f"imported {n} rows" + (f", and the leads marked Not interested from {side.name}" if side.is_file() else ""))
    return 0


def cmd_export_tracker(a: argparse.Namespace) -> int:
    n = tracker.export_csv(_conn(), a.csv)
    side = tracker.dismissed_path(a.csv)
    print(f"exported {n} rows to {a.csv}" + (f"; leads marked Not interested: {side.name}" if side.is_file() else ""))
    return 0


def cmd_seed_answers(a: argparse.Namespace) -> int:
    n = answers.seed_from_file(_conn(), a.file, a.approved_on, a.application)
    print(f"added {n} answers")
    return 0


def cmd_install_hooks(_: argparse.Namespace) -> int:
    git_dir = Path(subprocess.run(["git", "rev-parse", "--git-dir"], cwd=REPO_ROOT, check=True,
                                  capture_output=True, text=True).stdout.strip())
    hooks_dir = (REPO_ROOT / git_dir if not git_dir.is_absolute() else git_dir) / "hooks"
    hooks_dir.mkdir(parents=True, exist_ok=True)
    for name in ("pre-commit", "commit-msg"):
        shutil.copyfile(REPO_ROOT / "hooks" / name, hooks_dir / name)
        (hooks_dir / name).chmod(0o755)
        print(f"installed {hooks_dir / name}")
    return 0


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="gigflow")
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("doctor", help="show configuration and checks").set_defaults(fn=cmd_doctor)
    s = sub.add_parser("intake", help="make the job folder for a posting link (no model call)")
    s.add_argument("url")
    s.add_argument("--variant", choices=intake.VARIANTS, default=None,
                   help="base resume; the fit step keeps it (default: the fit step chooses)")
    s.add_argument("--company", default="")
    s.add_argument("--title", default="")
    s.add_argument("--location", default="")
    s.add_argument("--board", default="", help="Greenhouse board name, for links on a company site")
    s.set_defaults(fn=cmd_intake)
    s = sub.add_parser("fit", help="check how well a job fits (one model call)")
    s.add_argument("job_id")
    s.add_argument("--jobs-dir", type=Path, help="folder of the job folders, if not the one of the workspace")
    s.add_argument("--no-rag", action="store_true", help="give the model the whole kit files, not retrieved entries")
    s.add_argument("--embeddings", action="store_true", help="add the local embedding model to the ranking (off by default: no gain measured)")
    s.set_defaults(fn=cmd_fit)
    s = sub.add_parser("propose", help="propose resume changes for a job (one model call)")
    s.add_argument("job_id")
    s.add_argument("--jobs-dir", type=Path, help="folder of the job folders, if not the one of the workspace")
    s.add_argument("--no-rag", action="store_true", help="give the model the whole kit files, not retrieved entries")
    s.add_argument("--embeddings", action="store_true", help="add the local embedding model to the ranking (off by default: no gain measured)")
    s.set_defaults(fn=cmd_propose)
    s = sub.add_parser("answers", help="draft the answers of the application form (one model call at most)")
    s.add_argument("job_id")
    s.add_argument("--jobs-dir", type=Path, help="folder of the job folders, if not the one of the workspace")
    s.add_argument("--no-bank", action="store_true", help="do not reuse answers of the answer bank")
    s.add_argument("--board", default="", help="Greenhouse board name, for links on a company site")
    s.add_argument("--no-rag", action="store_true", help="give the model the whole kit files, not retrieved entries")
    s.add_argument("--embeddings", action="store_true", help="add the local embedding model to the ranking (off by default: no gain measured)")
    s.set_defaults(fn=cmd_answers)
    s = sub.add_parser("prepare", help="fit, proposal, answers and a resume preview: the Review 1 package")
    s.add_argument("job_id", nargs="?", help="a job id, or use --url")
    s.add_argument("--url", help="posting link: runs intake first")
    s.add_argument("--variant", choices=intake.VARIANTS, default=None,
                   help="base resume; the fit step keeps it (default: the fit step chooses; "
                        "for a job whose fit already ran, add --redo)")
    s.add_argument("--company", default="")
    s.add_argument("--title", default="")
    s.add_argument("--location", default="")
    s.add_argument("--redo", action="store_true", help="run the steps again even if their files exist")
    s.add_argument("--no-bank", action="store_true", help="do not reuse answers of the answer bank")
    s.add_argument("--board", default="", help="Greenhouse board name, for links on a company site")
    s.add_argument("--jobs-dir", type=Path, help="folder of the job folders, if not the one of the workspace")
    s.add_argument("--no-rag", action="store_true", help="give the model the whole kit files, not retrieved entries")
    s.add_argument("--embeddings", action="store_true", help="add the local embedding model to the ranking (off by default: no gain measured)")
    s.set_defaults(fn=cmd_prepare)
    s = sub.add_parser("retry", help="prepare again a job whose posting.md you filled in by hand")
    s.add_argument("job_id")
    s.add_argument("--variant", choices=intake.VARIANTS, default=None, help="base resume; the fit step keeps it")
    s.add_argument("--redo", action="store_true", help="run the steps again even if their files exist")
    s.add_argument("--no-bank", action="store_true", help="do not reuse answers of the answer bank")
    s.add_argument("--board", default="", help="Greenhouse board name, for links on a company site")
    s.add_argument("--jobs-dir", type=Path, help="folder of the job folders, if not the one of the workspace")
    s.add_argument("--company", default="", help=argparse.SUPPRESS)
    s.add_argument("--title", default="", help=argparse.SUPPRESS)
    s.add_argument("--location", default="", help=argparse.SUPPRESS)
    s.add_argument("--no-rag", action="store_true", help="give the model the whole kit files, not retrieved entries")
    s.add_argument("--embeddings", action="store_true", help="add the local embedding model to the ranking (off by default: no gain measured)")
    s.set_defaults(fn=cmd_retry, url=None)
    s = sub.add_parser("rag", help="show the retrieval index of the kit; with words, show what it retrieves")
    s.add_argument("query", nargs="*", help="words to search")
    s.add_argument("--k", type=int, default=10, help="entries to show")
    s.add_argument("--method", choices=("auto", "all", "hybrid", "bm25", "trigram", "dense"), default="auto",
                   help="hybrid is BM25 + 3-gram; all adds the embeddings; auto = all if the model is there")
    s.add_argument("--embeddings", action="store_true", help="add the local embedding model to the ranking (it must be downloaded)")
    s.add_argument("--download-model", action="store_true",
                   help="download the embedding model into the private data folder (needs gigflow[embeddings])")
    s.add_argument("--rebuild", action="store_true", help="build the index again")
    s.set_defaults(fn=cmd_rag)
    s = sub.add_parser("eval", help="run the evals: grounding, retrieval and (opt-in) verdict, over a labelled dataset")
    s.add_argument("--dataset", default="public", help="public (the sample set, default), private, or a folder with an eval.json")
    s.add_argument("--suite", default="grounding,retrieval", help="grounding, retrieval, verdict (comma list) or all")
    s.add_argument("--live", action="store_true", help="the verdict suite calls the Claude Code CLI (real model calls)")
    s.add_argument("--stub", action="store_true", help="the verdict suite uses the canned replies of the dataset (no model)")
    s.add_argument("--modes", default="rag", help="verdict prompts: rag, whole or rag,whole (whole doubles the calls)")
    s.add_argument("--out", type=Path, help="folder for the result files (default: evals/history in the private data folder)")
    s.add_argument("--no-save", action="store_true", help="print only: no result files")
    s.add_argument("--embedder", choices=("off", "model", "stub"), default="off",
                   help="retrieval suite: add the dense ranker: the cached local model, or a deterministic stub (tests)")
    s.set_defaults(fn=cmd_eval)
    s = sub.add_parser("mcp", help="MCP server on stdio: read-only tools over the kit, the answer bank, the tracker and the Review 1 packages")
    s.add_argument("--include-personal", action="store_true",
                   help="do not remove contact data and standing answers from the output (default: removed)")
    s.add_argument("--jobs-dir", type=Path, help="folder of the job folders, if not the one of the workspace")
    s.set_defaults(fn=cmd_mcp)
    s = sub.add_parser("approve", help="apply the approved changes, build the final PDF, write the answers")
    s.add_argument("job_id")
    s.add_argument("--changes", help="numbers of the changes to apply, for example 1,3 (default: all)")
    s.add_argument("--skip", help="numbers of the changes to leave out, for example 2")
    s.add_argument("--jobs-dir", type=Path, help="folder of the job folders, if not the one of the workspace")
    s.set_defaults(fn=cmd_approve)
    s = sub.add_parser("fill", help="fill the application form in Chrome up to Review 2 (never submits)")
    s.add_argument("job_id")
    s.add_argument("--dry-run", action="store_true",
                   help="any stage, standing and bank answers only (unapproved drafts stay empty); for a test")
    s.add_argument("--close", action="store_true", help="close the browser after the screenshots (default: it stays open for you)")
    s.add_argument("--headless", action="store_true", help="no browser window (tests)")
    s.add_argument("--jobs-dir", type=Path, help="folder of the job folders, if not the one of the workspace")
    s.set_defaults(fn=cmd_fill)
    s = sub.add_parser("serve", help="the dashboard: queue and Review 1 cards in a phone-friendly web page")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--lan", action="store_true", help="serve on the home network address (an access token is required)")
    s.add_argument("--host", help="serve on this address instead (a non-loopback address needs the access token)")
    s.add_argument("--require-token", action="store_true", help="ask for the access token on loopback too")
    s.add_argument("--jobs-dir", type=Path, help="folder of the job folders, if not the one of the workspace")
    s.set_defaults(fn=cmd_serve)
    s = sub.add_parser("discover", help="find open postings on public job boards, filter, rank and write a job list")
    s.add_argument("--config", type=Path, help="discovery file (default: discover.toml in the private data folder)")
    s.add_argument("--out", type=Path, help="the Markdown list (default: applications/job-list-<today>.md)")
    s.add_argument("--fit-limit", type=int, default=None, help="new fit checks in this run (default: fit_limit of the file, 15)")
    s.add_argument("--no-fit", action="store_true", help="no model call: the list is ranked by date only")
    s.add_argument("--company", action="append", default=[], help="only this company (repeatable)")
    s.add_argument("--recheck", action="append", type=Path, default=[],
                   help="an older job list (CSV or Markdown) whose postings are checked again (repeatable)")
    s.add_argument("--delay", type=float, default=1.0, help="seconds between two requests to the same host")
    s.add_argument("--sort-pay", action="store_true", help="order the list by stated pay, highest first (no pay last)")
    s.add_argument("--min-pay", action="append", default=[], metavar="[CUR:]AMOUNT",
                   help="hide posts whose stated yearly pay tops out below this (e.g. 120k, CAD:120000, USD:150k; "
                        "repeatable); posts with no stated pay stay listed")
    s.add_argument("--verbose", action="store_true", help="print each step")
    s.add_argument("--no-rag", action="store_true", help="give the model the whole kit files, not retrieved entries")
    s.add_argument("--embeddings", action="store_true", help=argparse.SUPPRESS)
    s.set_defaults(fn=cmd_discover)
    s = sub.add_parser("import-tracker", help="import a tracker CSV into the database")
    s.add_argument("csv", type=Path)
    s.set_defaults(fn=cmd_import_tracker)
    s = sub.add_parser("export-tracker", help="export the database to a tracker CSV")
    s.add_argument("csv", type=Path)
    s.set_defaults(fn=cmd_export_tracker)
    s = sub.add_parser("seed-answers", help="add approved answers from an answers file")
    s.add_argument("file", type=Path)
    s.add_argument("--application", required=True)
    s.add_argument("--approved-on", required=True)
    s.set_defaults(fn=cmd_seed_answers)
    sub.add_parser("install-hooks", help="install the privacy guard git hooks").set_defaults(fn=cmd_install_hooks)
    s = sub.add_parser("guard", help="run the privacy guard", add_help=False)
    s.set_defaults(fn=None)
    args, rest = p.parse_known_args(argv)
    if args.command == "guard":
        sys.exit(guard.run(rest))
    sys.exit(args.fn(args))


if __name__ == "__main__":
    main()
