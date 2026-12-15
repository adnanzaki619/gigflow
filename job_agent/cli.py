"""Command line entry point: `job-agent <command>`."""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

from . import __version__, answers, db, fit, formanswers, guard, intake, propose, tracker
from .brain import BrainError, ClaudeCodeBrain, find_claude_cli
from .config import REPO_ROOT, ROOT_ENV_VAR, ConfigError, load_settings
from .profile import ProfileError, load_profile


def cmd_doctor(_: argparse.Namespace) -> int:
    print(f"job-agent {__version__}, Python {sys.version.split()[0]}")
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
    return 0


def cmd_fit(a: argparse.Namespace) -> int:
    try:
        s = load_settings()
        if s.job_search_root is None:
            raise ConfigError(f"No job search folder configured. Set {ROOT_ENV_VAR} or job_search_root.")
        result = fit.run_fit(db.connect(s.db_path), s.job_search_root, a.job_id, ClaudeCodeBrain(),
                             jobs_dir=a.jobs_dir)
    except (ConfigError, fit.FitError, BrainError) as e:
        print(f"fit: ERROR {e}")
        return 1
    r = result.report
    if not r.eligible:
        print(f"NOT ELIGIBLE: {r.eligibility_reason}")
    print(f"{a.job_id}: fit {r.fit}, variant {r.variant}, eligible {'yes' if r.eligible else 'no'}")
    print(f"fit reason: {r.fit_reason}")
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
        result = propose.run_propose(db.connect(s.db_path), s.job_search_root, a.job_id, ClaudeCodeBrain(),
                                     jobs_dir=a.jobs_dir)
    except (ConfigError, fit.FitError, BrainError) as e:
        print(f"propose: ERROR {e}")
        return 1
    p = result.proposal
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
        result = formanswers.run_answers(db.connect(s.db_path), s.job_search_root, a.job_id, ClaudeCodeBrain(),
                                         load_profile(s.profile_path), jobs_dir=a.jobs_dir,
                                         use_bank=not a.no_bank, board=a.board)
    except (ConfigError, fit.FitError, BrainError, ProfileError) as e:
        print(f"answers: ERROR {e}")
        return 1
    rows = result.rows
    count = lambda src: sum(1 for r in rows if r.source == src and not r.needs)
    needs = [r for r in rows if r.needs]
    print(f"{a.job_id}: {len(rows)} fields ({result.form.board or 'form not read'}); standing {count('standing')}, "
          f"bank {count('bank')}, draft {count('draft')}, need an answer {len(needs)}; {result.model_calls} model calls")
    for r in rows:
        for flag in r.flags:
            print(f"CHECK {r.field.index}. {r.field.label[:50]}: {flag}")
    for r in needs:
        print(f"needs you: {r.field.label[:70]}: {r.needs}")
    print(f"answers: {result.notes}")
    for line in result.messages:
        print(f"note: {line}")
    return 0


def cmd_import_tracker(a: argparse.Namespace) -> int:
    n = tracker.import_csv(_conn(), a.csv)
    print(f"imported {n} rows")
    return 0


def cmd_export_tracker(a: argparse.Namespace) -> int:
    n = tracker.export_csv(_conn(), a.csv)
    print(f"exported {n} rows to {a.csv}")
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
    p = argparse.ArgumentParser(prog="job-agent")
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("doctor", help="show configuration and checks").set_defaults(fn=cmd_doctor)
    s = sub.add_parser("intake", help="make the job folder for a posting link (no model call)")
    s.add_argument("url")
    s.add_argument("--variant", choices=intake.VARIANTS, default="android")
    s.add_argument("--company", default="")
    s.add_argument("--title", default="")
    s.add_argument("--location", default="")
    s.add_argument("--board", default="", help="Greenhouse board name, for links on a company site")
    s.set_defaults(fn=cmd_intake)
    s = sub.add_parser("fit", help="check how well a job fits (one model call)")
    s.add_argument("job_id")
    s.add_argument("--jobs-dir", type=Path, help="folder of the job folders, if not the one of the workspace")
    s.set_defaults(fn=cmd_fit)
    s = sub.add_parser("propose", help="propose resume changes for a job (one model call)")
    s.add_argument("job_id")
    s.add_argument("--jobs-dir", type=Path, help="folder of the job folders, if not the one of the workspace")
    s.set_defaults(fn=cmd_propose)
    s = sub.add_parser("answers", help="draft the answers of the application form (one model call at most)")
    s.add_argument("job_id")
    s.add_argument("--jobs-dir", type=Path, help="folder of the job folders, if not the one of the workspace")
    s.add_argument("--no-bank", action="store_true", help="do not reuse answers of the answer bank")
    s.add_argument("--board", default="", help="Greenhouse board name, for links on a company site")
    s.set_defaults(fn=cmd_answers)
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
