"""Where the private data lives.

One setting points the app at a private folder outside this repository:
the environment variable JOB_AGENT_DATA, or else `data_dir` in ~/.job-agent.toml.
Without either, the app runs on the public sample profile only.

The job-search workspace (PowerShell tools and job folders) is a second setting:
`job_search_root` in the same file, or JOB_AGENT_SEARCH_ROOT. When the data folder comes
from the environment, only the environment is read, so a test run on temporary data
never writes into the workspace named in the file.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

ENV_VAR = "JOB_AGENT_DATA"
ROOT_ENV_VAR = "JOB_AGENT_SEARCH_ROOT"
CONFIG_FILE_ENV_VAR = "JOB_AGENT_CONFIG"
DEFAULT_CONFIG_FILE = Path.home() / ".job-agent.toml"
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
        return self.data_dir / "job-agent.sqlite3"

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
    root = env.get(ROOT_ENV_VAR, "").strip()
    value = env.get(ENV_VAR, "").strip()
    if value:
        return Settings(_checked_dir(Path(value), ENV_VAR), "env", _checked_root(root, ROOT_ENV_VAR))
    if config_file is None:
        override = env.get(CONFIG_FILE_ENV_VAR, "").strip()
        config_file = Path(override) if override else DEFAULT_CONFIG_FILE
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
