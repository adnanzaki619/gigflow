"""The command line: first run (init, doctor), jobs and next, job ids, the error wrapper, the old names, output."""

from __future__ import annotations

import io
import tomllib

import pytest

from gigflow import cli, config, db, guard, joblist, onboard, ui


def run(*argv):
    with pytest.raises(SystemExit) as e:
        cli.main(list(argv))
    return e.value.code


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A fresh machine: no settings file, nothing configured. `init` writes the settings file of this test."""
    cfg = tmp_path / "home" / ".gigflow.toml"
    monkeypatch.setenv("GIGFLOW_CONFIG", str(cfg))
    monkeypatch.setattr(onboard, "DEFAULT_DATA", tmp_path / "home" / "gigflow-data")
    return tmp_path / "home"


@pytest.fixture
def ready(home):
    """After `gigflow init`."""
    assert run("init") == 0
    return config.load_settings()


def add_job(s, app_id, stage="intake", company="Acme", title="Android Developer", next_action=""):
    conn = db.connect(s.db_path)
    with conn:
        conn.execute("INSERT INTO postings (id, company, title) VALUES (?, ?, ?)", (app_id, company, title))
        conn.execute("INSERT INTO applications (id, posting_id, stage, next_action) VALUES (?, ?, ?, ?)",
                     (app_id, app_id, stage, next_action))
    (s.job_search_root / "applications" / "jobs" / app_id).mkdir(parents=True, exist_ok=True)
    return conn


# --- init and doctor -------------------------------------------------------------------------------

def test_doctor_on_a_fresh_machine_fails_and_names_init(home, capsys):
    assert run("doctor") == 1
    out = capsys.readouterr().out
    assert "MISSING  data folder" in out and "MISSING  workspace" in out
    assert out.rstrip().splitlines()[-1] == "Next: gigflow init"


def test_init_makes_a_working_setup(home, capsys):
    assert run("init") == 0
    out = capsys.readouterr().out
    data = home / "gigflow-data"
    assert (data / "profile.yaml").read_text(encoding="utf-8") == config.SAMPLE_PROFILE.read_text(encoding="utf-8")
    assert (data / "blocklist.txt").is_file() and (data / config.DB_FILE).is_file()
    assert (data / "workspace" / "applications" / "FACT-BANK.md").is_file()  # the sample kit
    assert (data / "workspace" / "applications" / "jobs").is_dir()
    settings = tomllib.loads((home / ".gigflow.toml").read_text(encoding="utf-8"))
    assert settings == {"data_dir": data.resolve().as_posix(), "workspace": (data / "workspace").resolve().as_posix()}
    assert "created" in out and "Next: gigflow doctor" in out


def test_doctor_after_init_is_ready_and_says_where_values_came_from(ready, home, capsys):
    capsys.readouterr()
    assert run("doctor") == 0
    out = capsys.readouterr().out
    assert "OK       data folder" in out and f"(from config {home / '.gigflow.toml'})" in out
    assert "OK       workspace" in out and "OK       database" in out and "OK       profile" in out
    assert "OPTIONAL build tools" in out  # not in this repository
    assert out.rstrip().splitlines()[-1].startswith("Ready. Next: gigflow eval")


def test_doctor_names_the_environment_as_the_source(ready, monkeypatch, capsys):
    monkeypatch.setenv("GIGFLOW_DATA", str(ready.data_dir))
    monkeypatch.setenv("GIGFLOW_SEARCH_ROOT", str(ready.job_search_root))  # the old name still works
    capsys.readouterr()
    assert run("doctor") == 0
    out = capsys.readouterr().out
    assert "(from env GIGFLOW_DATA)" in out and "(from env GIGFLOW_SEARCH_ROOT)" in out


def test_doctor_with_the_build_tools_and_claude_says_intake(ready, monkeypatch, capsys):
    tools = ready.job_search_root / "tools"
    tools.mkdir()
    for name in ("new-application.ps1", "archive-posting.ps1", "build-application.ps1"):
        (tools / name).write_text("", encoding="utf-8")
    monkeypatch.setattr(onboard, "find_claude_cli", lambda: "claude.exe")
    capsys.readouterr()
    assert run("doctor") == 0
    assert capsys.readouterr().out.rstrip().endswith("Ready. Next: gigflow intake <url>")


def test_doctor_reports_a_missing_database(ready, capsys):
    ready.db_path.unlink()
    capsys.readouterr()
    assert run("doctor") == 1
    out = capsys.readouterr().out
    assert "MISSING  database" in out and out.rstrip().endswith("Next: gigflow init")


def test_workspace_env_var_wins_and_the_old_names_are_aliases(tmp_path):
    data, ws = tmp_path / "d", tmp_path / "w"
    data.mkdir()
    ws.mkdir()
    for name in ("GIGFLOW_WORKSPACE", "GIGFLOW_SEARCH_ROOT", "JOB_AGENT_SEARCH_ROOT"):
        s = config.load_settings(env={"GIGFLOW_DATA": str(data), name: str(ws)})
        assert s.workspace == ws.resolve() and s.workspace_from == f"env {name}"


def test_init_twice_keeps_everything(ready, home, capsys):
    profile = ready.data_dir / "profile.yaml"
    profile.write_text(profile.read_text(encoding="utf-8") + "\n# mine\n", encoding="utf-8")
    capsys.readouterr()
    assert run("init") == 0
    out = capsys.readouterr().out
    assert "created" not in out and "# mine" in profile.read_text(encoding="utf-8")


def test_init_keeps_a_settings_file_that_names_other_folders(home, tmp_path, capsys):
    other = tmp_path / "other"
    other.mkdir()
    cfg = home / ".gigflow.toml"
    cfg.parent.mkdir(parents=True)
    cfg.write_text(f'data_dir = "{other.as_posix()}"\n[extra]\nkeep = 1\n', encoding="utf-8")
    assert run("init", "--data", str(tmp_path / "new")) == 0
    text = cfg.read_text(encoding="utf-8")
    assert other.as_posix() in text and "keep = 1" in text and "give --force" in capsys.readouterr().out
    assert tomllib.loads(text)["extra"] == {"keep": 1}  # the new key went above the table
    assert run("init", "--data", str(tmp_path / "new"), "--force") == 0
    assert tomllib.loads(cfg.read_text(encoding="utf-8"))["data_dir"] == (tmp_path / "new").resolve().as_posix()


def test_init_refuses_a_folder_inside_the_repository(home, capsys):
    assert run("init", "--data", str(config.REPO_ROOT / "private")) == 1
    assert "outside the repository" in capsys.readouterr().err
    assert not (config.REPO_ROOT / "private").exists()


def test_moved_workspace_keeps_existing_guard_and_data(home, tmp_path, capsys):
    data, ws, moved = tmp_path / "private", tmp_path / "ws", tmp_path / "moved"
    assert run("init", "--data", str(data), "--workspace", str(ws)) == 0
    target = tmp_path / "note.txt"
    target.write_text("syntheticname", encoding="utf-8")
    (data / "blocklist.txt").write_text("syntheticname", encoding="utf-8")
    assert run("dev", "guard", str(target)) == 1
    ws.rename(moved)
    assert run("doctor") == 1
    assert "init --force" not in capsys.readouterr().out
    assert run("init", "--force") == 1
    assert not onboard.DEFAULT_DATA.exists()
    assert run("init", "--force", "--workspace", str(moved)) == 0
    assert config.load_settings().data_dir == data.resolve()
    assert config.load_settings().workspace == moved.resolve()
    assert run("guard", str(target)) == 1
    assert "BLOCKED" in capsys.readouterr().err


def test_moved_data_requires_explicit_path_and_preserves_workspace(home, tmp_path):
    data, ws, moved = tmp_path / "private", tmp_path / "ws", tmp_path / "moved"
    assert run("init", "--data", str(data), "--workspace", str(ws)) == 0
    data.rename(moved)
    assert run("init", "--force", "--workspace", str(ws)) == 1
    assert not data.exists() and not onboard.DEFAULT_DATA.exists()
    assert run("init", "--force", "--data", str(moved)) == 0
    assert config.load_settings().workspace == ws.resolve()
    assert config.load_settings().data_dir == moved.resolve()


def test_demo_and_private_settings_are_separate(ready, monkeypatch, tmp_path):
    private = ready.config_path.read_bytes()
    demo = tmp_path / "demo"
    data, ws = demo / "data", demo / "workspace"
    with monkeypatch.context() as m:
        m.setenv("GIGFLOW_CONFIG", str(demo / "demo.toml"))
        m.setenv("GIGFLOW_DATA", str(data))
        m.setenv("GIGFLOW_WORKSPACE", str(ws))
        assert run("init", "--data", str(data), "--workspace", str(ws)) == 0
        assert run("doctor") == 0
        assert config.load_settings().workspace == ws.resolve()
        assert config.load_settings().data_dir == data.resolve()
    assert ready.config_path.read_bytes() == private
    assert config.load_settings() == ready


def test_doctor_explains_environment_only_workspace(ready, monkeypatch, capsys):
    monkeypatch.setenv("GIGFLOW_DATA", str(ready.data_dir))
    assert run("doctor") == 1
    assert "set GIGFLOW_WORKSPACE" in capsys.readouterr().out


# --- jobs, next, job ids -----------------------------------------------------------------------------

def test_jobs_lists_stage_and_next_step(ready, capsys):
    add_job(ready, "2026-12-20-acme-android", stage="pdf sent")
    add_job(ready, "2026-12-19-globex-backend", stage="intake", company="Globex", title="Backend")
    add_job(ready, "2026-12-18-old", stage="rejected")
    capsys.readouterr()
    assert run("jobs") == 0
    out = capsys.readouterr().out
    assert "2026-12-20-acme-android" in out and "Check final PDF" in out and "NEEDS YOU: Check final PDF" in out
    assert "Globex" in out and "Preparing" in out and "2026-12-18-old" not in out and "1 archived" in out
    assert run("jobs", "--all") == 0 and "2026-12-18-old" in capsys.readouterr().out


def test_jobs_without_jobs(ready, capsys):
    capsys.readouterr()
    assert run("jobs") == 0
    assert "No jobs yet. Create one with: gigflow intake <url>" in capsys.readouterr().out


@pytest.mark.parametrize("stage,expect", [
    ("intake", "gigflow job prepare 2026-12-20-acme"),
    ("proposal sent", "gigflow serve"),
    ("proposal approved", "Check the PDF build status"),
    ("pdf sent", "Check final PDF"),
    ("pdf approved", "gigflow job fill 2026-12-20-acme"),
    ("applied", "gigflow job outcome 2026-12-20-acme"),
    ("rejected", "nothing left to do"),
])
def test_next_follows_the_flow(ready, capsys, stage, expect):
    add_job(ready, "2026-12-20-acme", stage=stage)
    if stage == "proposal sent":
        (ready.job_search_root / "applications" / "jobs" / "2026-12-20-acme" / "review1.json").write_text("{}")
    capsys.readouterr()
    assert run("next", "2026-12-20-acme") == 0
    out = capsys.readouterr().out
    assert expect in out
    if stage == "proposal sent":
        assert "--changes <numbers>" in out and "--changes 1,3" not in out
    elif stage == "proposal approved":
        assert "job approve" not in out


def test_next_asks_for_the_posting_text(ready, capsys):
    add_job(ready, "2026-12-20-acme", next_action="posting text needed")
    capsys.readouterr()
    assert run("next", "2026-12-20") == 0  # a unique prefix
    out = capsys.readouterr().out
    assert "paste the text of the posting" in out and "gigflow job retry 2026-12-20-acme" in out


def test_unknown_job_lists_the_known_ones(ready, capsys):
    add_job(ready, "2026-12-20-acme")
    add_job(ready, "2026-12-19-globex")
    assert run("job", "fit", "nope") == 1
    err = capsys.readouterr().err
    assert "No job 'nope'. Known jobs: " in err and "2026-12-20-acme" in err and "2026-12-19-globex" in err
    assert "(gigflow jobs). Create one with: gigflow intake <url>" in err
    assert run("next", "2026-12") == 1  # two jobs start with it
    assert "matches 2 jobs" in capsys.readouterr().err


def test_resolve():
    ids = ["2026-12-20-acme", "2026-12-19-globex"]
    assert joblist.resolve("2026-12-20", ids) == "2026-12-20-acme"
    assert joblist.resolve("2026-12-19-globex", ids) == "2026-12-19-globex"
    with pytest.raises(joblist.JobNotFound, match="there are no jobs yet"):
        joblist.resolve("x", [])


def test_retry_reports_its_own_name(ready, monkeypatch, capsys):
    add_job(ready, "2026-12-20-acme")
    monkeypatch.setattr(cli.review, "_folder", lambda *a: (_ for _ in ()).throw(cli.fit.FitError("boom")))
    assert run("job", "retry", "2026-12-20-acme") == 1
    out = capsys.readouterr().out
    assert "retry: ERROR boom" in out and "prepare:" not in out


def test_applied_and_outcome_from_the_command_line(ready, capsys):
    conn = add_job(ready, "2026-12-20-acme", stage="pdf approved")
    assert run("job", "applied", "2026-12-20", "--on", "2026-12-18", "--note", "on the site") == 0
    out = capsys.readouterr().out
    assert "Applied on 2026-12-18; follow up on 2026-12-25" in out and "gigflow job outcome" in out
    assert run("job", "outcome", "2026-12-20-acme", "interview", "--on", "2026-12-19") == 0
    row = conn.execute("SELECT stage, result, notes FROM applications").fetchone()
    assert row["stage"] == "interview" and row["result"] == "interview on 2026-12-19" and "on the site" in row["notes"]
    assert run("job", "outcome", "2026-12-20-acme", "interview") == 1  # already there: a clear error
    assert "already" in capsys.readouterr().err


# --- the error wrapper ---------------------------------------------------------------------------

def test_a_missing_file_is_one_line_not_a_traceback(ready, capsys):
    assert run("import-tracker", "nofile.csv") == 1
    captured = capsys.readouterr()
    assert captured.err.startswith("gigflow: ERROR No tracker file: nofile.csv")
    assert "Traceback" not in captured.err + captured.out


def test_an_os_error_is_one_line(ready, monkeypatch, capsys):
    def boom(*a):
        raise FileNotFoundError(2, "No such file or directory", "x.csv")
    monkeypatch.setattr(cli.tracker, "export_csv", boom)
    assert run("data", "export-tracker", "x.csv") == 1
    assert "gigflow: ERROR No such file or directory: x.csv" in capsys.readouterr().err


def test_debug_shows_the_traceback(ready):
    with pytest.raises(config.ConfigError):
        cli.main(["import-tracker", "nofile.csv", "--debug"])
    with pytest.raises(config.ConfigError):
        cli.main(["--debug", "import-tracker", "nofile.csv"])


def test_no_data_folder_is_a_clear_error(home, capsys):
    assert run("data", "export-tracker") == 1
    assert "run gigflow init" in capsys.readouterr().err


def test_usage_errors_stay_argparse_errors(capsys):
    assert run("job", "fit") == 2
    assert "required: job" in capsys.readouterr().err


# --- groups and the old names -----------------------------------------------------------------------

OLD = {"intake": ("job", "cmd_intake"), "fit": ("job", "cmd_fit"), "propose": ("job", "cmd_propose"),
       "answers": ("job", "cmd_answers"), "prepare": ("job", "cmd_prepare"), "retry": ("job", "cmd_retry"),
       "approve": ("job", "cmd_approve"), "fill": ("job", "cmd_fill"), "import-tracker": ("data", "cmd_import_tracker"),
       "export-tracker": ("data", "cmd_export_tracker"), "seed-answers": ("data", "cmd_seed_answers"),
       "eval": ("dev", "cmd_eval"), "rag": ("dev", "cmd_rag"), "mcp": ("dev", "cmd_mcp"),
       "install-hooks": ("dev", "cmd_install_hooks")}
ARGS = {"intake": ["https://x.example/1"], "fit": ["j"], "propose": ["j"], "answers": ["j"], "retry": ["j"],
        "approve": ["j"], "fill": ["j"], "seed-answers": ["f.md"]}


@pytest.mark.parametrize("name", sorted(OLD))
def test_every_old_name_still_works(name):
    group, fn = OLD[name]
    parser = cli.build_parser()
    old = parser.parse_args([name, *ARGS.get(name, [])])
    new = parser.parse_args([group, name, *ARGS.get(name, [])])
    assert old.fn is new.fn is getattr(cli, fn)


def test_old_names_are_hidden_from_the_help(capsys):
    assert run("--help") == 0
    out = capsys.readouterr().out
    listed = out.split("commands:")[1].split("typical flow")[0]
    assert "\n    job " in listed and "\n    data " in listed and "\n    dev " in listed
    assert "\n    import-tracker" not in listed and "\n    fit " not in listed and "\n    eval " not in listed
    assert "Review changes" in out and "Check filled form" in out and "typical flow" in out


@pytest.mark.parametrize("prefix", [("guard",), ("dev", "guard"), ("--debug", "guard"),
                                    ("dev", "--debug", "guard"), ("--debug", "dev", "guard")])
def test_old_guard_and_new_guard(ready, monkeypatch, capsys, prefix):
    ready.blocklist_path.write_text("privateword", encoding="utf-8")
    monkeypatch.setattr(guard, "staged_files", lambda: [("a.txt", "privateword")])
    monkeypatch.setattr(guard, "tracked_files", lambda: [("b.txt", "public")])
    assert run(*prefix, "--staged") == 1
    assert "BLOCKED" in capsys.readouterr().err
    assert run(*prefix, "--all") == 0
    assert run(*prefix, "--help") == 0
    assert "--message-file" in capsys.readouterr().out


def test_every_argument_has_help_and_every_command_an_example():
    parser = cli.build_parser()
    seen = 0
    for action in parser._subparsers._group_actions[0].choices.values():
        for p in [action] + [c for a in action._actions if hasattr(a, "choices") and isinstance(a.choices, dict)
                             for c in a.choices.values()]:
            if p.prog.split()[-1] in ("job", "data", "dev"):
                continue
            assert p.epilog and "example:" in p.epilog, p.prog
            for a in p._actions:
                assert a.help, f"{p.prog} {a.dest}"
            seen += 1
    assert seen >= len(cli.COMMANDS)


def test_serve_help_states_the_address(capsys):
    assert run("serve", "--help") == 0
    assert "http://127.0.0.1:8765" in capsys.readouterr().out


def test_jobs_dir_is_global(tmp_path):
    p = cli.build_parser()
    assert p.parse_args(["--jobs-dir", str(tmp_path), "jobs"]).jobs_dir == tmp_path
    assert p.parse_args(["job", "fit", "x", "--jobs-dir", str(tmp_path)]).jobs_dir == tmp_path
    assert p.parse_args(["job", "fit", "x"]).jobs_dir is None


def test_prepare_takes_a_link_directly(ready, monkeypatch, capsys):
    seen = []

    def fake_intake(conn, root, url, **kw):
        seen.append(url)
        raise cli.intake.IntakeError("stop here")
    monkeypatch.setattr(cli.intake, "intake", fake_intake)
    assert run("prepare", "https://x.example/job/1") == 1
    assert seen == ["https://x.example/job/1"] and "prepare: ERROR stop here" in capsys.readouterr().out


def test_intake_without_the_build_tools_says_so(ready, capsys):
    assert run("job", "intake", "https://x.example/job/1") == 1
    out = capsys.readouterr().out
    assert "resume build tools are not in this workspace" in out and "not part of this repository" in out


def test_seed_answers_defaults(ready, capsys):
    folder = ready.job_search_root / "applications" / "jobs" / "2026-12-20-acme"
    add_job(ready, "2026-12-20-acme")
    f = folder / "answers.md"
    f.write_text("## Why us?\n\nBecause.\n", encoding="utf-8")
    assert run("data", "seed-answers", str(f)) == 0
    out = capsys.readouterr().out
    assert "job 2026-12-20-acme" in out and "approved on 20" in out
    other = ready.data_dir / "a.md"
    other.write_text("## Q\n\nA.\n", encoding="utf-8")
    assert run("data", "seed-answers", str(other)) == 1
    assert "Give --application" in capsys.readouterr().err


# --- eval ---------------------------------------------------------------------------------------------

def test_eval_prints_a_short_summary(capsys):
    assert run("eval", "--no-save") == 0
    out = capsys.readouterr().out.strip().splitlines()
    assert len(out) == 4 and out[1].split()[:2] == ["grounding", "PASS"] and out[-1].startswith("Result: PASS")
    assert "###" not in "\n".join(out)


def test_eval_report_file(tmp_path, capsys):
    assert run("eval", "--no-save", "--suite", "grounding", "--report", str(tmp_path / "r.md")) == 0
    assert "### Grounding" in (tmp_path / "r.md").read_text(encoding="utf-8")


def test_eval_refuses_an_unknown_suite_before_writing_history(tmp_path, capsys):
    assert run("eval", "--suite", "grounding,nonsense", "--out", str(tmp_path / "h")) == 2
    assert "unknown suite nonsense" in capsys.readouterr().err
    assert not (tmp_path / "h").exists()
    assert cli.suite_list("all") == cli.SUITE_NAMES and cli.suite_list("verdict, grounding") == ("verdict", "grounding")


def test_eval_summary_shows_a_failed_threshold():
    from gigflow.evals.runner import EvalRun

    run_ = EvalRun("x", "c", "now", suites={"grounding": {"pass_rate": 0.5}},
                   failures=["grounding.pass_rate = 0.500, minimum 1.000"])
    lines = cli.eval_summary(run_, {"grounding.pass_rate": 1.0}, ("grounding",), "")
    assert "FAIL" in lines[1] and "pass_rate 50% (min 100%)" in lines[1] and "0 of 1" in lines[-1]


# --- guard, hooks, colour --------------------------------------------------------------------------

def test_guard_with_an_empty_blocklist_checks_contact_data(ready, tmp_path, capsys):
    ready.blocklist_path.write_text("", encoding="utf-8")
    clean, leak = tmp_path / "clean.txt", tmp_path / "leak.txt"
    clean.write_text("nothing private here\n", encoding="utf-8")
    from gigflow.profile import contact_terms, load_profile

    email = contact_terms(load_profile(ready.profile_path))["email"]
    leak.write_text(f"mail me at {email}\n", encoding="utf-8")
    assert guard.run([str(clean)]) == 0
    assert guard.run([str(leak)]) == 1
    assert "contact: email" in capsys.readouterr().err


def test_install_hooks_dry_run_and_uninstall_change_nothing(capsys, tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(cli.subprocess, "run", lambda *a, **kw: cli.subprocess.CompletedProcess(a, 0, ".git"))
    assert run("dev", "install-hooks", "--dry-run") == 0
    assert "would install" in capsys.readouterr().out
    assert run("install-hooks", "--uninstall", "--dry-run") == 0
    out = capsys.readouterr().out
    assert "would remove" in out or "left alone" in out


class Tty(io.StringIO):
    def isatty(self):
        return True


def test_colour_only_on_a_terminal_and_never_with_no_color(monkeypatch):
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.setattr(ui, "_enable_windows", lambda: True)
    assert ui.word("ERROR", stream=Tty()) == "\033[31mERROR\033[0m"
    assert ui.word("OK", stream=Tty()).startswith("\033[32m")
    assert ui.word("NEEDS YOU", stream=Tty()).startswith("\033[33m")
    assert ui.word("ERROR", stream=io.StringIO()) == "ERROR"  # not a terminal
    monkeypatch.setenv("TERM", "dumb")
    assert ui.word("ERROR", stream=Tty()) == "ERROR"
    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.setenv("NO_COLOR", "1")
    assert ui.word("ERROR", stream=Tty()) == "ERROR"


def test_paths_are_shown_relative(tmp_path):
    assert ui.rel(tmp_path / "a" / "b.md", None, tmp_path) == str(config.Path("a") / "b.md")
    assert ui.rel(tmp_path / "x", tmp_path / "other") == str(tmp_path / "x")
