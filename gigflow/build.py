"""Resume build through the PowerShell tools of the job-search workspace (kept as they are).

`tools\\build-application.ps1` builds the PDF, runs its 27 checks and tests the page. This
module only starts it as a subprocess and reads what it prints: it never rewrites a check.
The `Runner` is a parameter, so tests run without PowerShell.
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Sequence

Runner = Callable[[Sequence[str], Path], tuple[int, str]]

POWERSHELL = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File"]
TIMEOUT = 600
DETAIL_LINE = re.compile(r"^\s+(\d+)\s+(\w+)\s+(\d+)\s+(\d+)\s+(\d+)\s+([\d.]+)\s*$")


class BuildError(Exception):
    pass


@dataclass
class BuildResult:
    ready: bool
    exit_code: int = 0
    pages: str = ""
    free_pt: float | None = None
    checks_pass: int | None = None
    checks_fail: int | None = None
    first_job_points: int | None = None
    pdf: str = ""  # path relative to the workspace, as the tool prints it
    picture: str = ""  # absolute path of the page picture
    out_lines: list[str] = field(default_factory=list)
    in_lines: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    adds_lines: list[int] = field(default_factory=list)  # numbers of the changes that add lines
    explanation: str = ""

    def to_dict(self) -> dict:
        return {
            "ready": self.ready, "pages": self.pages, "free_pt": self.free_pt,
            "checks_pass": self.checks_pass, "checks_fail": self.checks_fail,
            "first_job_points": self.first_job_points, "pdf": self.pdf, "picture": self.picture,
            "lines_out": self.out_lines, "lines_in": self.in_lines, "problems": self.problems,
            "changes_that_add_lines": self.adds_lines, "explanation": self.explanation,
        }


def default_runner(command: Sequence[str], cwd: Path) -> tuple[int, str]:
    try:
        done = subprocess.run(list(command), cwd=cwd, capture_output=True, encoding="utf-8", errors="replace",
                              timeout=TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise BuildError(f"{Path(command[-1]).name if command else 'command'} did not run: {e}") from None
    return done.returncode, (done.stdout or "") + (done.stderr or "")


def run_tool(root: Path, script: str, args: Sequence[str], runner: Runner | None = None) -> tuple[int, str]:
    path = root / "tools" / script
    if not path.is_file():
        raise BuildError(f"Tool not found: {path}")
    return (runner or default_runner)([*POWERSHELL, str(path), *args], root)


def parse_output(text: str, code: int) -> BuildResult:
    """Read the printed result of build-application.ps1."""
    lines = [ln.rstrip() for ln in text.replace("\r\n", "\n").split("\n")]
    result = BuildResult(ready=False, exit_code=code)
    problems_started = False
    for ln in lines:
        if m := re.match(r"PDF pages:\s*(.*)", ln):
            result.pages = m.group(1).strip()
        elif m := re.search(r"last page:\s*([\d.]+)\s*pt", ln):
            if ln.startswith("Free space"):
                result.free_pt = float(m.group(1))
        elif m := re.match(r"Checks:\s*(\d+) pass,\s*(\d+) fail", ln):
            result.checks_pass, result.checks_fail = int(m.group(1)), int(m.group(2))
        elif m := re.match(r"First job:\s*(\d+) points", ln):
            result.first_job_points = int(m.group(1))
        elif ln.startswith("READY."):
            result.ready = True
            if m := re.search(r"Files to upload:\s*(\S+\.pdf)", ln):
                result.pdf = m.group(1)
        elif m := re.match(r"Picture:\s*(.+)", ln):
            result.picture = m.group(1).strip()
        elif m := re.match(r"\s+OUT:\s?(.*)", ln):
            result.out_lines.append(m.group(1).strip())
        elif m := re.match(r"\s+IN:\s+(.*)", ln):
            result.in_lines.append(m.group(1).strip())
        elif ln.startswith("NOT READY"):
            problems_started = True
        elif problems_started and (m := re.match(r"\s+- (.+)", ln)):
            result.problems.append(m.group(1).strip())
        elif ln.startswith("ERROR") and not problems_started:
            result.problems.append(ln.strip())
    if code != 0:
        result.ready = False
        if not result.problems:
            result.problems.append(f"the build tool ended with exit code {code}: {text.strip()[-300:]}")
    elif not result.ready:
        result.problems.append("the build tool did not print READY")
    return result


def run_build(root: Path, build_id: str, runner: Runner | None = None) -> BuildResult:
    """Build `applications\\jobs\\<build_id>\\resume.md`. `build_id` may be `<job>\\preview`."""
    code, text = run_tool(root, "build-application.ps1", ["-Id", build_id], runner)
    return parse_output(text, code)


def line_counts(root: Path, source_rel: str, out_rel: str, runner: Runner | None = None) -> dict[int, tuple[str, int]]:
    """Lines of the PDF for each source line: {source line: (kind, PDF lines)}, from build-resume.ps1 -Detail."""
    code, text = run_tool(root, "build-resume.ps1", ["-Source", source_rel, "-OutDir", out_rel, "-Detail"], runner)
    counts: dict[int, tuple[str, int]] = {}
    for ln in text.splitlines():
        if m := DETAIL_LINE.match(ln):
            counts[int(m.group(1))] = (m.group(2), int(m.group(3)))
    return counts


def explain_overflow(
    root: Path,
    result: BuildResult,
    *,
    base_rel: str,
    draft_rel: str,
    out_rel: str,
    old_lines: dict[int, int],
    new_lines: dict[int, int],
    runner: Runner | None = None,
) -> None:
    """Name the changes that make a line longer than the line they replace. No change is made."""
    try:
        before = line_counts(root, base_rel, out_rel + "\\base", runner)
        after = line_counts(root, draft_rel, out_rel + "\\draft", runner)
    except BuildError as e:
        result.explanation = f"The changes that add lines could not be found: {e}"
        return
    if not before or not after:
        result.explanation = "The changes that add lines could not be found: the tool printed no line detail."
        return
    for number in sorted(new_lines):
        old, new = before.get(old_lines.get(number, -1)), after.get(new_lines[number])
        if old and new and new[1] > old[1]:
            result.adds_lines.append(number)
    if result.adds_lines:
        names = ", ".join(str(n) for n in result.adds_lines)
        result.explanation = f"Change {names} makes a line longer than the text it replaces (one more line on the page)."
    else:
        result.explanation = "No single change adds a line; the total length of the changes is what the page cannot hold."
