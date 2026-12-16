"""Where the private data lives.

One setting points the app at a private folder outside this repository:
the environment variable GIGFLOW_DATA, or else `data_dir` in ~/.gigflow.toml.
Without either, the app runs on the public sample profile only.

The job-search workspace (PowerShell tools and job folders) is a second setting:
`job_search_root` in the same file, or GIGFLOW_SEARCH_ROOT. When the data folder comes
from the environment, only the environment is read, so a test run on temporary data
never writes into the workspace named in the file.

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
ROOT_ENV_VAR = "GIGFLOW_SEARCH_ROOT"
CONFIG_FILE_ENV_VAR = "GIGFLOW_CONFIG"
DEFAULT_CONFIG_FILE = Path.home() / ".gigflow.toml"
LEGACY_CONFIG_FILE = Path.home() / ".job-agent.toml"
LEGACY_ENV = {ENV_VAR: "JOB_AGENT_DATA", ROOT_ENV_VAR: "JOB_AGENT_SEARCH_ROOT", CONFIG_FILE_ENV_VAR: "JOB_AGENT_CONFIG"}
DB_FILE = "gigflow.sqlite3"
LEGACY_DB_FILE = "job-agent.sqlite3"
REPO_ROOT = Path(__file__).resolve().parent.parent
SAMPLE_PROFILE = REPO_ROOT / "examples" / "sample-profile.yaml"


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Settings:
    data_dir: Path | None
    source: str  # "env", "file", or "none"
    job_search_root: Path | None = None

    @property
    def is_private(self) -> bool:
        return self.data_dir is not None

    @property
    def db_path(self) -> Path:
        if self.data_dir is None:
            raise ConfigError(
                f"No private data folder configured. Set {ENV_VAR} or data_dir in {DEFAULT_CONFIG_FILE}."
            )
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


def load_settings(env: Mapping[str, str] | None = None, config_file: Path | None = None) -> Settings:
    env = os.environ if env is None else env
    root = _env(env, ROOT_ENV_VAR)
    value = _env(env, ENV_VAR)
    if value:
        return Settings(_checked_dir(Path(value), ENV_VAR), "env", _checked_root(root, ROOT_ENV_VAR))
    if config_file is None:
        override = _env(env, CONFIG_FILE_ENV_VAR)
        if override:
            config_file = Path(override)
        else:
            config_file = DEFAULT_CONFIG_FILE
            if not config_file.is_file() and LEGACY_CONFIG_FILE.is_file():
                config_file = LEGACY_CONFIG_FILE
    if config_file.is_file():
        with config_file.open("rb") as f:
            data = tomllib.load(f)
        raw = str(data.get("data_dir", "")).strip()
        origin = ROOT_ENV_VAR if root else str(config_file)
        search_root = _checked_root(root or str(data.get("job_search_root", "")).strip(), origin)
        if raw:
            return Settings(_checked_dir(Path(raw).expanduser(), str(config_file)), "file", search_root)
        return Settings(None, "none", search_root)
    return Settings(None, "none", _checked_root(root, ROOT_ENV_VAR))


def _env(env: Mapping[str, str], name: str) -> str:
    """The variable, or its old job-agent name when the new one is not set."""
    return env.get(name, "").strip() or env.get(LEGACY_ENV[name], "").strip()


def _checked_root(raw: str, origin: str) -> Path | None:
    if not raw:
        return None
    path = Path(raw).expanduser().resolve()
    if not path.is_dir():
        raise ConfigError(f"Job search folder from {origin} does not exist: {path}")
    if _is_inside(path, REPO_ROOT):
        raise ConfigError(f"Job search folder must be outside the repository: {path}")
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
