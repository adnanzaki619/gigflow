"""Where the private data lives.

One setting points the app at a private folder outside this repository:
the environment variable GIGFLOW_DATA, or else `data_dir` in ~/.gigflow.toml.
Without either, the app runs on the public sample profile only.

The workspace (the kit, the job folders and, for the full pipeline, the PowerShell resume
build tools) is a second setting: `workspace` in the same file (or its older name
`job_search_root`), or GIGFLOW_WORKSPACE (or its older name GIGFLOW_SEARCH_ROOT). When the data
folder comes from the environment, only the environment is read, so a test run on temporary
data never writes into the workspace named in the file. `gigflow init` writes the file.

The project was called job-agent before: the old names still work when the new ones are not
set (JOB_AGENT_DATA, JOB_AGENT_SEARCH_ROOT, JOB_AGENT_CONFIG, ~/.job-agent.toml, and a
database file job-agent.sqlite3 in the data folder).
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

ENV_VAR = "GIGFLOW_DATA"
WORKSPACE_ENV_VAR = "GIGFLOW_WORKSPACE"
ROOT_ENV_VAR = WORKSPACE_ENV_VAR  # the name the code used before; the variable it read is now an alias
OLD_WORKSPACE_ENV_VAR = "GIGFLOW_SEARCH_ROOT"
CONFIG_FILE_ENV_VAR = "GIGFLOW_CONFIG"
DEFAULT_CONFIG_FILE = Path.home() / ".gigflow.toml"
LEGACY_CONFIG_FILE = Path.home() / ".job-agent.toml"
LEGACY_ENV = {ENV_VAR: ("JOB_AGENT_DATA",), WORKSPACE_ENV_VAR: (OLD_WORKSPACE_ENV_VAR, "JOB_AGENT_SEARCH_ROOT"),
              CONFIG_FILE_ENV_VAR: ("JOB_AGENT_CONFIG",)}
DB_FILE = "gigflow.sqlite3"
LEGACY_DB_FILE = "job-agent.sqlite3"
REPO_ROOT = Path(__file__).resolve().parent.parent
SAMPLE_PROFILE = REPO_ROOT / "examples" / "sample-profile.yaml"


class ConfigError(Exception):
    pass


NO_DATA = "No private data folder configured: run gigflow init (or set GIGFLOW_DATA)."
NO_WORKSPACE = "No workspace configured: run gigflow init (or set GIGFLOW_WORKSPACE)."


@dataclass(frozen=True)
class Settings:
    data_dir: Path | None
    source: str  # "env", "file", or "none"
    job_search_root: Path | None = None
    data_from: str = ""  # where the data folder came from, for doctor: "env GIGFLOW_DATA", "config <file>", ""
    workspace_from: str = ""
    config_path: Path | None = None  # the settings file that was read, if any

    @property
    def workspace(self) -> Path | None:
        return self.job_search_root

    @property
    def is_private(self) -> bool:
        return self.data_dir is not None

    @property
    def db_path(self) -> Path:
        if self.data_dir is None:
            raise ConfigError(NO_DATA)
        path = self.data_dir / DB_FILE
        legacy = self.data_dir / LEGACY_DB_FILE
        return legacy if not path.exists() and legacy.exists() else path

    @property
    def profile_path(self) -> Path:
        if self.data_dir is None:
            return SAMPLE_PROFILE
        return self.data_dir / "profile.yaml"

    @property
    def blocklist_path(self) -> Path | None:
        return None if self.data_dir is None else self.data_dir / "blocklist.txt"


def config_file_path(env: Mapping[str, str] | None = None) -> Path:
    """The settings file that is read (and that `gigflow init` writes): GIGFLOW_CONFIG, ~/.gigflow.toml, or the old
    ~/.job-agent.toml when only that one exists."""
    env = os.environ if env is None else env
    override, _ = _env(env, CONFIG_FILE_ENV_VAR)
    if override:
        return Path(override).expanduser()
    if not DEFAULT_CONFIG_FILE.is_file() and LEGACY_CONFIG_FILE.is_file():
        return LEGACY_CONFIG_FILE
    return DEFAULT_CONFIG_FILE


def file_paths(config_file: Path) -> tuple[str, str]:
    """Read the two configured paths independently of whether either directory still exists."""
    with config_file.open("rb") as f:
        try:
            data = tomllib.load(f)
        except tomllib.TOMLDecodeError as e:
            raise ConfigError(f"Settings file {config_file} is not valid TOML: {e}") from None
    return (str(data.get("data_dir", "")).strip(),
            str(data.get("workspace", "") or data.get("job_search_root", "")).strip())


def load_settings(env: Mapping[str, str] | None = None, config_file: Path | None = None) -> Settings:
    env = os.environ if env is None else env
    root, root_name = _env(env, WORKSPACE_ENV_VAR)
    value, value_name = _env(env, ENV_VAR)
    if value:
        ws = _checked_root(root, root_name)
        return Settings(_checked_dir(Path(value), value_name), "env", ws, f"env {value_name}",
                        f"env {root_name}" if ws else "")
    if config_file is None:
        config_file = config_file_path(env)
    if config_file.is_file():
        raw, file_root = file_paths(config_file)
        origin = root_name if root else str(config_file)
        search_root = _checked_root(root or file_root, origin)
        ws_from = (f"env {root_name}" if root else f"config {config_file}") if search_root else ""
        if raw:
            return Settings(_checked_dir(Path(raw).expanduser(), str(config_file)), "file", search_root,
                            f"config {config_file}", ws_from, config_file)
        return Settings(None, "none", search_root, "", ws_from, config_file)
    ws = _checked_root(root, root_name)
    return Settings(None, "none", ws, "", f"env {root_name}" if ws else "")


def _env(env: Mapping[str, str], name: str) -> tuple[str, str]:
    """(value, the name it was read from): the variable, or one of its older names when the new one is not set."""
    for n in (name, *LEGACY_ENV[name]):
        v = env.get(n, "").strip()
        if v:
            return v, n
    return "", name


def _checked_root(raw: str, origin: str) -> Path | None:
    if not raw:
        return None
    path = Path(raw).expanduser().resolve()
    if not path.is_dir():
        raise ConfigError(f"Workspace from {origin} does not exist: {path}")
    if _is_inside(path, REPO_ROOT):
        raise ConfigError(f"Workspace must be outside the repository: {path}")
    return path


def _checked_dir(path: Path, origin: str) -> Path:
    path = path.resolve()
    if not path.is_dir():
        raise ConfigError(f"Private data folder from {origin} does not exist: {path}")
    if _is_inside(path, REPO_ROOT):
        raise ConfigError(f"Private data folder must be outside the repository: {path}")
    return path


def _is_inside(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent.resolve())
        return True
    except ValueError:
        return False
