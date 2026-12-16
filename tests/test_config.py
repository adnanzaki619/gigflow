from pathlib import Path

import pytest

from gigflow.config import SAMPLE_PROFILE, ConfigError, load_settings


def test_env_var_wins(tmp_path):
    s = load_settings(env={"GIGFLOW_DATA": str(tmp_path)}, config_file=tmp_path / "none.toml")
    assert s.data_dir == tmp_path.resolve()
    assert s.source == "env"
    assert s.db_path.name == "gigflow.sqlite3"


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
        load_settings(env={"GIGFLOW_DATA": str(tmp_path / "nope")})


def test_folder_inside_repo_is_refused():
    repo = Path(__file__).resolve().parent.parent
    with pytest.raises(ConfigError):
        load_settings(env={"GIGFLOW_DATA": str(repo / "examples")})


def test_old_job_agent_names_still_work(tmp_path, monkeypatch):
    from gigflow import config

    data, root = tmp_path / "data", tmp_path / "root"
    data.mkdir()
    root.mkdir()
    s = load_settings(env={"JOB_AGENT_DATA": str(data), "JOB_AGENT_SEARCH_ROOT": str(root)})
    assert (s.data_dir, s.job_search_root, s.source) == (data.resolve(), root.resolve(), "env")
    new = tmp_path / "new"
    new.mkdir()
    assert load_settings(env={"GIGFLOW_DATA": str(new), "JOB_AGENT_DATA": str(data)}).data_dir == new.resolve()
    # The database keeps its old file name until a new one exists.
    assert s.db_path.name == "gigflow.sqlite3"
    (data / "job-agent.sqlite3").write_bytes(b"")
    assert s.db_path.name == "job-agent.sqlite3"
    (data / "gigflow.sqlite3").write_bytes(b"")
    assert s.db_path.name == "gigflow.sqlite3"
    # The old config file is read when the new one does not exist, and JOB_AGENT_CONFIG still points elsewhere.
    old = tmp_path / ".job-agent.toml"
    old.write_text(f'data_dir = "{data.as_posix()}"\n', encoding="utf-8")
    monkeypatch.setattr(config, "DEFAULT_CONFIG_FILE", tmp_path / ".gigflow.toml")
    monkeypatch.setattr(config, "LEGACY_CONFIG_FILE", old)
    assert load_settings(env={}).source == "file"
    assert load_settings(env={"JOB_AGENT_CONFIG": str(tmp_path / "none.toml")}).source == "none"
