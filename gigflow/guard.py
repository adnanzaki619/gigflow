"""Privacy guard: refuse a commit that contains contact data or a blocklisted term.

The blocklist and the profile live in the private data folder, never in this repository.
Blocklist format: one term per line (case-insensitive, whole word), `re:<regex>` for a
regular expression, `#` for comments.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from .config import ConfigError, Settings, load_settings
from .profile import contact_terms, load_profile


@dataclass(frozen=True)
class Rule:
    label: str  # never the term itself, so the guard's own output leaks nothing
    pattern: re.Pattern[str]


@dataclass(frozen=True)
class Finding:
    where: str
    line: int
    label: str


def term_pattern(term: str) -> re.Pattern[str]:
    return re.compile(r"(?<![A-Za-z0-9])" + re.escape(term) + r"(?![A-Za-z0-9])", re.IGNORECASE)


def phone_pattern(phone: str) -> re.Pattern[str] | None:
    digits = re.sub(r"\D", "", phone)[-10:]
    if len(digits) < 7:
        return None
    return re.compile(r"(?<!\d)" + r"[\s().+-]*".join(digits) + r"(?!\d)")


def parse_blocklist(text: str) -> list[Rule]:
    rules = []
    for n, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("re:"):
            rules.append(Rule(f"blocklist line {n} (regex)", re.compile(line[3:])))
        else:
            rules.append(Rule(f"blocklist line {n}", term_pattern(line)))
    return rules


def contact_rules(terms: dict[str, str]) -> list[Rule]:
    rules = []
    for key, value in terms.items():
        if key == "phone":
            p = phone_pattern(value)
            if p:
                rules.append(Rule("contact: phone", p))
        elif key == "linkedin":
            handle = value.rstrip("/").rsplit("/", 1)[-1]
            rules.append(Rule("contact: linkedin", term_pattern(handle)))
        else:
            rules.append(Rule(f"contact: {key}", term_pattern(value)))
    return rules


def load_rules(settings: Settings, say=None) -> list[Rule]:
    """The blocklist terms and the contact data of the profile.

    A configured private data folder without its blocklist is an error, not a quieter check: a moved or renamed
    blocklist must never let private names through unnoticed. `gigflow init` creates an empty blocklist.
    """
    blocklist = settings.blocklist_path
    if blocklist is None or not blocklist.is_file():
        raise ConfigError(f"Blocklist not found: {blocklist}. Restore it, or run `gigflow init` to create an "
                          "empty one (an empty blocklist checks contact data only).")
    rules = parse_blocklist(blocklist.read_text(encoding="utf-8"))
    if settings.profile_path.is_file():
        rules += contact_rules(contact_terms(load_profile(settings.profile_path)))
    return rules


def scan_text(where: str, text: str, rules: list[Rule]) -> list[Finding]:
    found = []
    for n, line in enumerate(text.splitlines(), start=1):
        for rule in rules:
            if rule.pattern.search(line):
                found.append(Finding(where, n, rule.label))
    return found


def _git(*args: str) -> bytes:
    return subprocess.run(["git", *args], check=True, capture_output=True).stdout


def staged_files() -> list[tuple[str, str]]:
    names = _git("diff", "--cached", "--name-only", "-z", "--diff-filter=ACMR").decode("utf-8").split("\0")
    out = []
    for name in filter(None, names):
        out.append((name, _git("show", f":{name}").decode("utf-8", errors="replace")))
    return out


def tracked_files() -> list[tuple[str, str]]:
    names = _git("ls-files", "-z").decode("utf-8").split("\0")
    return [(n, Path(n).read_text(encoding="utf-8", errors="replace")) for n in filter(None, names) if Path(n).is_file()]


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--staged", action="store_true", help="scan the staged files (pre-commit)")
    parser.add_argument("--all", action="store_true", help="scan all tracked files")
    parser.add_argument("--message-file", type=Path, help="scan a commit message file (commit-msg)")
    parser.add_argument("paths", nargs="*", type=Path, help="scan these files")


def run(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="gigflow guard", description=__doc__)
    add_arguments(parser)
    return check(parser.parse_args(argv))


def check(args: argparse.Namespace) -> int:
    try:
        settings = load_settings()
    except ConfigError as e:
        print(f"privacy guard: {e}", file=sys.stderr)
        return 1
    if not settings.is_private:
        print("privacy guard: no private data folder configured; skipped", file=sys.stderr)
        return 0
    try:
        rules = load_rules(settings, say=lambda m: print(m, file=sys.stderr))
    except ConfigError as e:
        print(f"privacy guard: {e}", file=sys.stderr)
        return 1

    items: list[tuple[str, str]] = []
    if args.staged:
        items += staged_files()
    if args.all:
        items += tracked_files()
    if args.message_file:
        items.append(("commit message", args.message_file.read_text(encoding="utf-8", errors="replace")))
    items += [(str(p), p.read_text(encoding="utf-8", errors="replace")) for p in args.paths]

    findings = [f for where, text in items for f in scan_text(where, text, rules)]
    # A path name can leak too.
    findings += [f for where, _ in items if where != "commit message" for f in scan_text(f"path {where}", where, rules)]
    if findings:
        print("privacy guard: BLOCKED. Private terms found:", file=sys.stderr)
        for f in findings:
            print(f"  {f.where}:{f.line}: {f.label}", file=sys.stderr)
        return 1
    return 0


def main() -> None:
    sys.exit(run())


if __name__ == "__main__":
    main()
