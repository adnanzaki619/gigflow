from pathlib import Path

import pytest

from job_agent.config import SAMPLE_PROFILE, ConfigError, load_settings


def test_env_var_wins(tmp_path):
    s = load_settings(env={"JOB_AGENT_DATA": str(tmp_path)}, config_file=tmp_path / "none.toml")
    assert s.data_dir == tmp_path.resolve()
    assert s.source == "env"
    assert s.db_path.name == "job-agent.sqlite3"


def test_config_file(tmp_path):
    data = tmp_path / "private"
    data.mkdir()
    cfg = tmp_path / "c.toml"
    cfg.write_text(f'data_dir = "{data.as_posix()}"\n', encoding="utf-8")
    s = load_settings(env={}, config_file=cfg)
    assert s.data_dir == data.resolve() and s.source == "file"


def test_nothing_configured_uses_sample(tmp_path):
    s = load_settings(env={}, config_file=tmp_path / "missing.toml")
    assert not s.is_private
    assert s.profile_path == SAMPLE_PROFILE
    assert s.blocklist_path is None
    with pytest.raises(ConfigError):
        _ = s.db_path


def test_missing_folder_is_an_error(tmp_path):
    with pytest.raises(ConfigError):
        load_settings(env={"JOB_AGENT_DATA": str(tmp_path / "nope")})


def test_folder_inside_repo_is_refused():
    repo = Path(__file__).resolve().parent.parent
    with pytest.raises(ConfigError):
        load_settings(env={"JOB_AGENT_DATA": str(repo / "examples")})
