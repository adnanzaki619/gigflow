"""Command line entry point: `job-agent <command>`."""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

from . import __version__, answers, db, guard, tracker
from .brain import find_claude_cli
from .config import REPO_ROOT, ConfigError, load_settings
from .profile import load_profile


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
    cli = find_claude_cli()
    print(f"claude CLI: {cli or 'NOT on PATH'}")
    return 0


def _conn():
    return db.connect(load_settings().db_path)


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
