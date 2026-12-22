"""First run: `gigflow init` makes a working setup, `gigflow doctor` says what is there and what to run next.

Neither one touches the network or calls a model.
"""

from __future__ import annotations

import importlib.util
import os
import re
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path

from . import __version__, config, db, intake, speech, ui
from .brain import find_claude_cli
from .config import REPO_ROOT, SAMPLE_PROFILE, ConfigError, load_settings
from .profile import ProfileError, load_profile

DEFAULT_DATA = Path.home() / "gigflow-data"
SAMPLE_WORKSPACE = REPO_ROOT / "examples" / "eval-sample" / "workspace"
BLOCKLIST_HEADER = """# Privacy guard blocklist: one term per line (whole word, any case), re:<regex> for a pattern, # for comments.
# A commit that contains a term listed here is refused. Your contact data from profile.yaml is checked too.
"""


# --- init ----------------------------------------------------------------------------------------

def _outside_repo(path: Path, what: str) -> Path:
    path = path.expanduser().resolve()
    if config._is_inside(path, REPO_ROOT):
        raise ConfigError(f"The {what} must be outside the repository (it holds private data): {path}")
    return path


def _toml_path(p: Path) -> str:
    return '"' + p.as_posix().replace('"', '\\"') + '"'


def write_config(path: Path, values: dict[str, Path], replace: set[str]) -> list[str]:
    """Add the settings to the file (made if missing). A key that the file sets to another value is kept, unless
    explicitly requested. Other lines of the file are kept. Returns what was done, one line each."""
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    current = {}
    if text:
        import tomllib

        try:
            current = tomllib.loads(text)
        except tomllib.TOMLDecodeError as e:
            raise ConfigError(f"Settings file {path} is not valid TOML: {e}") from None
    done, add = [], []
    for key, value in values.items():
        old = str(current.get(key, "")).strip()
        if key == "workspace" and not old:
            old = str(current.get("job_search_root", "")).strip()
            if old and key in replace:
                text = re.sub(r"(?m)^job_search_root\s*=.*$", f"workspace = {_toml_path(value)}", text, count=1)
                done.append(f"{key} set to {value}")
                continue
        if not old:
            add.append(f"{key} = {_toml_path(value)}")
            done.append(f"{key} set to {value}")
        elif Path(old).expanduser().resolve() == value.resolve():
            continue
        elif key in replace:
            text = re.sub(rf"(?m)^{key}\s*=.*$", f"{key} = {_toml_path(value)}", text, count=1)
            done.append(f"{key} changed from {old} to {value}")
        else:
            done.append(f"{key} kept: the file names {old} (give --force to change it to {value})")
    if add:
        head = "# GigFlow settings (written by gigflow init). Environment variables win over this file.\n" \
            if not text else ""
        # Keys at the top: after a [table] header they would belong to that table.
        text = head + "\n".join(add) + "\n" + text
    if add or any(d.startswith(("workspace set", "data_dir changed", "workspace changed")) for d in done):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return done


@dataclass
class InitResult:
    data: Path
    workspace: Path
    config: Path
    lines: list[str]


def init(data: Path | None = None, workspace: Path | None = None, config_file: Path | None = None,
         force: bool = False) -> InitResult:
    """Make the data folder (profile, blocklist, database), the workspace (the sample kit when it is new or empty)
    and the settings file. Nothing that exists is overwritten."""
    cfg = Path(config_file).expanduser() if config_file else config.config_file_path()
    # A moved workspace must never switch the profile, database or privacy guard to sample data.
    env_data, data_name = config._env(os.environ, config.ENV_VAR)
    env_ws, ws_name = config._env(os.environ, config.WORKSPACE_ENV_VAR)
    file_data, file_ws = config.file_paths(cfg) if cfg.is_file() and not env_data else ("", "")
    replace = {key for key, arg in (("data_dir", data), ("workspace", workspace)) if force and arg}

    def destination(arg: Path | None, existing: str, default: Path, what: str, option: str) -> Path:
        path = _outside_repo(Path(arg or existing or default), what)
        if existing and not arg and not path.is_dir():
            raise ConfigError(f"Configured {what} is missing: {path}. Restore it or explicitly set {option}.")
        return path

    data = destination(data, env_data or file_data, DEFAULT_DATA, "data folder", "--data")
    ws = destination(workspace, env_ws or file_ws, data / "workspace", "workspace", "--workspace")
    lines = []

    def did(what: str, path: Path, made: bool) -> None:
        lines.append(f"  {ui.word('created' if made else 'kept', 8)} {what:<12} {path}")

    made = not data.is_dir()
    data.mkdir(parents=True, exist_ok=True)
    did("data folder", data, made)
    profile = data / "profile.yaml"
    made = not profile.is_file()
    if made:
        shutil.copyfile(SAMPLE_PROFILE, profile)
    did("profile", profile, made)
    if made:
        lines.append("           a copy of examples/sample-profile.yaml (made-up person): put your own details in it")
    blocklist = data / "blocklist.txt"
    made = not blocklist.is_file()
    if made:
        blocklist.write_text(BLOCKLIST_HEADER, encoding="utf-8")
    did("blocklist", blocklist, made)
    database = config.Settings(data, "file").db_path
    made = not database.is_file()
    db.connect(database).close()
    did("database", database, made)
    made = not ws.is_dir() or not any(ws.iterdir())
    if made:
        shutil.copytree(SAMPLE_WORKSPACE, ws, dirs_exist_ok=True)
        (ws / "applications" / "jobs").mkdir(parents=True, exist_ok=True)
    did("workspace", ws, made)
    if made:
        lines.append("           the sample kit of examples/eval-sample (made-up facts): replace it with your own")
    for line in write_config(cfg, {"data_dir": data, "workspace": ws}, replace):
        lines.append(f"  settings     {cfg}: {line}")
    if not any(line.startswith("  settings") for line in lines):
        lines.append(f"  {ui.word('kept', 8)} {'settings':<12} {cfg}")
    for name in (data_name, ws_name):
        if name:
            lines.append(f"  note: {name} is set in this shell and wins over the settings file")
    if env_data and not env_ws:
        lines.append(f"  note: set GIGFLOW_WORKSPACE too. {data_name} disables the workspace in the settings file.")
    if cfg.resolve() != config.config_file_path().resolve():
        lines.append(f"  note: set GIGFLOW_CONFIG to {cfg} before running other commands.")
    return InitResult(data, ws, cfg, lines)


# --- doctor --------------------------------------------------------------------------------------

@dataclass
class Check:
    status: str  # OK, MISSING, OPTIONAL
    name: str
    value: str
    note: str = ""


def _from(origin: str) -> str:
    return f"(from {origin})" if origin else ""


def checks() -> tuple[list[Check], str, bool]:
    """(the checks, the next command, ready)."""
    out: list[Check] = []
    try:
        s = load_settings()
    except ConfigError as e:
        out.append(Check("MISSING", "settings", str(e)))
        return out, "Restore the missing folder or correct the setting above, then run gigflow doctor.", False
    cfg = s.config_path or config.config_file_path()
    out.append(Check("OK" if cfg.is_file() else "OPTIONAL", "settings file", str(cfg),
                     "" if cfg.is_file() else "not made yet (gigflow init writes it)"))
    if s.data_dir is None:
        out.append(Check("MISSING", "data folder", "not set", "gigflow init makes one (default ~/gigflow-data)"))
        out.append(Check("OK", "profile", str(SAMPLE_PROFILE), "(default: the made-up sample)"))
    else:
        out.append(Check("OK", "data folder", str(s.data_dir), _from(s.data_from)))
        p = s.profile_path
        if not p.is_file():
            out.append(Check("MISSING", "profile", str(p)))
        else:
            try:
                load_profile(p)
                out.append(Check("OK", "profile", str(p), "valid"))
            except ProfileError as e:
                out.append(Check("MISSING", "profile", str(p), f"not valid: {e}"))
        dbp = s.db_path
        out.append(Check("OK" if dbp.is_file() else "MISSING", "database", str(dbp)))
        bl = s.blocklist_path
        out.append(Check("OK" if bl and bl.is_file() else "MISSING", "blocklist", str(bl),
                         "" if bl and bl.is_file() else "the privacy guard refuses commits until it exists "
                                                        "(gigflow init makes an empty one)"))
    ws = s.job_search_root
    if ws is None:
        out.append(Check("MISSING", "workspace", "not set", "gigflow init makes one with the sample kit"))
    else:
        out.append(Check("OK", "workspace", str(ws), _from(s.workspace_from)))
        kit = ws / "applications"
        out.append(Check("OK" if kit.is_dir() else "OPTIONAL", "kit", str(kit),
                         "" if kit.is_dir() else "no kit: rag and the drafts have nothing to cite"))
    tools_missing = intake.missing_tools(ws) if ws else list(intake.BUILD_TOOLS)
    out.append(Check("OK" if not tools_missing else "OPTIONAL", "build tools",
                     str(ws / "tools") if ws else "-",
                     "" if not tools_missing else "not in this repository: intake, prepare, approve need them"))
    cli = find_claude_cli()
    out.append(Check("OK" if cli else "OPTIONAL", "claude CLI", cli or "not on PATH",
                     "" if cli else "model commands (fit, propose, answers, prepare) need it"))
    disc = s.data_dir / "discover.toml" if s.data_dir else None
    out.append(Check("OK" if disc and disc.is_file() else "OPTIONAL", "discover.toml", str(disc) if disc else "-",
                     "" if disc and disc.is_file() else "discover needs it (sample: examples/discover-sample.toml)"))
    pw = importlib.util.find_spec("playwright") is not None
    out.append(Check("OK" if pw else "OPTIONAL", "playwright", "installed" if pw else "not installed",
                     "" if pw else 'fill needs it: pip install -e ".[fill]"'))
    voice = speech.load()
    out.append(Check("OK" if voice.ready else "OPTIONAL", "elevenlabs", voice.problem or f"key and voice set, {voice.model}",
                     "company names are in the audio" if voice.ready and voice.companies else
                     "" if voice.ready else "only the audio of the dashboard briefing needs it"))
    ready = not any(c.status == "MISSING" for c in out)
    if ws is None and s.source == "env":
        nxt = "Next: set GIGFLOW_WORKSPACE too. An environment data folder disables file settings."
    elif not ready:
        nxt = "Next: gigflow init"
    elif not tools_missing and cli:
        nxt = "Ready. Next: gigflow intake <url>"
    else:
        need = " and ".join(x for x, gone in (("the build tools", tools_missing), ("the claude CLI", not cli)) if gone)
        nxt = f"Ready. Next: gigflow eval, then gigflow rag <words> (intake needs {need}: OPTIONAL above)"
    return out, nxt, ready


def doctor(stream=None) -> int:
    stream = stream or sys.stdout
    print(f"gigflow {__version__}, Python {sys.version.split()[0]}", file=stream)
    found, nxt, ready = checks()
    for c in found:
        line = f"  {ui.word(c.status, 9, stream)}{c.name:<14}{c.value}"
        print(line + (f"  {c.note}" if c.note else ""), file=stream)
    print(ui.paint(nxt, "green", stream) if ready else nxt, file=stream)
    return 0 if ready else 1
