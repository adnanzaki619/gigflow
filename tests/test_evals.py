"""The eval harness: grounding, retrieval and verdict suites, the results table, the CLI and the public sample set.

Everything here runs on the made-up sample set (`examples/eval-sample`) or on small sets made in a temp folder.
"""

import json
import shutil
from pathlib import Path

import pytest

from gigflow import cli
from gigflow.brain import StubBrain
from gigflow.config import REPO_ROOT
from gigflow.evals import grounding, retrieval, runner, verdict
from gigflow.evals.dataset import DatasetError, Spec, load

SAMPLE = REPO_ROOT / "examples" / "eval-sample"


@pytest.fixture
def sample(tmp_path):
    """A writable copy of the public sample set."""
    dest = tmp_path / "eval-sample"
    shutil.copytree(SAMPLE, dest)
    return dest


def edit(path: Path, fn):
    data = json.loads(path.read_text(encoding="utf-8"))
    fn(data)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def package(tmp, name, data):
    path = tmp / name
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


# --- the dataset ------------------------------------------------------------------------------

def test_sample_set_loads():
    ds = load(SAMPLE)
    assert ds.name == "sample"
    assert len(ds.jobs) == 5 and len(ds.packages) == 3
    assert ds.kit_dir.is_dir() and ds.bank[0]["id"] == 1
    assert sum(p.planted for p in ds.packages) == 3
    assert all(j.posting.strip() for j in ds.jobs)


def test_dataset_errors(tmp_path):
    with pytest.raises(DatasetError, match="No eval.json"):
        load(tmp_path)
    (tmp_path / "eval.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(DatasetError, match="not valid JSON"):
        load(tmp_path)
    (tmp_path / "eval.json").write_text(json.dumps({"root": "nowhere"}), encoding="utf-8")
    with pytest.raises(DatasetError, match="no 'applications' folder"):
        load(tmp_path)


def test_missing_package_file_is_an_error(sample):
    edit(sample / "eval.json", lambda d: d["packages"].append("packages/nope.json"))
    with pytest.raises(DatasetError, match="Package file not found"):
        load(sample)


def test_package_globs_and_targets_from_notes(sample):
    notes = sample / "notes.md"
    notes.write_text(
        "# Notes\n\nVariant: android.\n\n## Analysis\n\nVariant `android`.\n\n"
        "| Item | Class | Where |\n| --- | --- | --- |\n| Code review | B | none |\n| Kotlin | A | Skills |\n",
        encoding="utf-8")

    def change(d):
        d["packages"] = []
        d["package_globs"] = ["packages/review*.json"]
        d["jobs"][0].pop("targets")
        d["jobs"][0]["notes"] = "notes.md"

    edit(sample / "eval.json", change)
    ds = load(sample)
    assert [p.path.name for p in ds.packages] == ["review1-android.json"]
    assert ds.jobs[0].targets == ("Code review",)


def test_private_bank_is_read_from_a_database(sample, conn, tmp_path):
    conn.execute("INSERT INTO postings (id, company, title) VALUES ('x', 'c', 't')")
    conn.execute("INSERT INTO applications (id, posting_id, stage) VALUES ('x', 'x', 'intake')")
    conn.execute("INSERT INTO answers (question, answer, source_application_id, approved_on) "
                 "VALUES ('Q?', 'A 7.', 'x', '2026-01-01')")
    conn.commit()
    db_file = tmp_path / "bank.sqlite3"
    import sqlite3
    disk = sqlite3.connect(db_file)
    conn.backup(disk)
    disk.close()
    edit(sample / "eval.json", lambda d: (d.pop("bank"), d.__setitem__("bank_db", str(db_file))))
    ds = load(sample)
    assert ds.bank[0]["question"] == "Q?" and ds.bank[0]["answer"] == "A 7."


# --- grounding --------------------------------------------------------------------------------

def test_sample_grounding_passes_and_catches_the_planted_faults():
    result = grounding.run(load(SAMPLE))
    m = result.metrics()
    assert m["pass_rate"] == 1.0 and m["items"] == 5
    assert result.planted_expected == 3 and result.planted_caught == 3
    planted = {i.ref: i.problems for i in result.items if i.planted}
    assert "source id not in the kit: A9-99" in planted["change 1"]
    assert any("number not in the cited sources: 5,000" in p for p in planted["change 2"])
    assert planted["answer 1"] == ("no source id",)


def test_standing_rows_and_rejected_changes_are_not_audited(sample):
    ds = load(sample)
    items = grounding.run(ds).items
    refs = {(i.package, i.ref) for i in items}
    assert ("packages/review1-android.json", "answer 3") not in refs  # the email: a standing answer
    assert ("packages/review1-android.json", "answer 1") in refs


def test_a_change_with_an_unknown_id_and_a_stray_number_fails(sample, tmp_path):
    bad = package(tmp_path, "bad.json", {"job": "x", "variant": "android", "changes": [
        {"n": 1, "kind": "replace", "now": "old 3", "new": "new 99", "sources": ["R1"]},
        {"n": 2, "kind": "replace", "now": "old", "new": "new", "sources": ["BASE"]},
        {"n": 3, "kind": "move", "now": "old", "new": "", "sources": ["BASE"]},
        {"n": 4, "kind": "replace", "now": "old", "new": "new", "sources": ["R99"]},
        {"n": 5, "kind": "replace", "now": "old 3", "new": "new 3 and 400", "sources": ["R1", "c:kotlin"]},
    ]})
    edit(sample / "eval.json", lambda d: d.__setitem__("packages", [str(bad)]))
    items = {i.ref: i for i in grounding.run(load(sample)).items}
    assert items["change 1"].problems == ("number not in the cited sources: 99",)
    assert items["change 2"].problems == ("a new text is backed by the base resume alone",)
    assert items["change 3"].ok  # a move cites the base resume on purpose
    assert items["change 4"].problems == ("source id not in the kit: R99",)
    assert items["change 5"].ok  # 3 is kept from the old text, 400 is in R1


def test_answer_ids_resolve_for_the_rules_the_bank_and_the_post(sample, tmp_path):
    rows = [
        {"n": 1, "field": "Q", "source": "draft", "answer": "I used a tool 12 times.", "source_ids": ["POST"]},
        {"n": 2, "field": "Q", "source": "bank", "answer": "x", "source_ids": ["BANK1"]},
        {"n": 3, "field": "Q", "source": "bank", "answer": "x", "source_ids": ["BANK77"]},
        {"n": 4, "field": "Q", "source": "draft", "answer": "Yes.", "source_ids": ["WR9:2026-01-12", "WR8"]},
        {"n": 5, "field": "Q (2 to 3 sentences)", "source": "draft", "answer": "A. B. C.", "source_ids": ["wr 9: 2026-01-10 09:15"]},
        {"n": 6, "field": "Q", "source": "draft", "answer": "Six screens: 6.", "source_ids": ["A2-03"]},
        {"n": 7, "field": "Q", "source": "draft", "answer": "", "source_ids": []},  # empty: not a draft yet
    ]
    pack = package(tmp_path, "answers.json", {"job": "android-feature-dev", "fields": rows})
    edit(sample / "eval.json", lambda d: d.__setitem__("packages", [str(pack)]))
    items = {i.ref: i for i in grounding.run(load(sample)).items}
    assert set(items) == {f"answer {n}" for n in range(1, 7)}
    assert items["answer 1"].problems == ("number not in the cited sources: 12",)  # the post has no 12
    assert items["answer 2"].ok and items["answer 4"].ok and items["answer 5"].ok and items["answer 6"].ok
    assert items["answer 3"].problems == ("source id not in the kit: BANK77",)


def test_planted_faults_that_are_not_caught_show_in_the_metric(sample, tmp_path):
    clean = package(tmp_path, "clean.json", {"job": "x", "changes": [
        {"n": 1, "kind": "replace", "now": "a", "new": "b", "sources": ["R1"]}]})
    edit(sample / "eval.json", lambda d: d.__setitem__("packages", [{"file": str(clean), "planted": 1}]))
    result = grounding.run(load(sample))
    assert result.metrics()["planted_caught"] == 0.0
    assert "NOT caught" in "".join(runner._grounding_md(result))


def test_a_broken_package_file_is_an_error(sample, tmp_path):
    broken = tmp_path / "broken.json"
    broken.write_text("[1]", encoding="utf-8")
    edit(sample / "eval.json", lambda d: d.__setitem__("packages", [str(broken)]))
    with pytest.raises(ValueError, match="not a package"):
        grounding.run(load(sample))


# --- retrieval --------------------------------------------------------------------------------

def test_sample_retrieval_numbers():
    result = retrieval.run(load(SAMPLE))
    m = result.metrics()
    assert m["labels"] == 15 and m["unresolved"] == 0
    assert m["recall_whole"] == 1.0
    assert m["recall_hybrid_k20"] >= 0.9 and m["recall_shown"] >= 0.8
    assert m["recall_hybrid_k10"] <= m["recall_hybrid_k20"] <= m["recall_hybrid_k40"]
    assert 0 < m["kit_share_shown"] <= 1


def test_specs_match_by_id_and_text():
    ds = load(SAMPLE)
    chunks = retrieval.build_index(ds).chunks
    assert len(retrieval.resolve(Spec("PL1"), chunks)) == 4
    assert len(retrieval.resolve(Spec("PL1", "CRASH-FREE"), chunks)) == 1
    assert retrieval.resolve(Spec("pl 1", "nothing like this"), chunks) == set()
    assert len(retrieval.resolve(Spec("C:kotlin"), chunks)) == 1
    assert len(retrieval.resolve(Spec("r1"), chunks)) == 1


def test_unresolved_labels_are_reported_and_left_out(sample):
    edit(sample / "eval.json", lambda d: d["jobs"][2]["relevant"].append({"id": "R99"}))
    result = retrieval.run(load(sample))
    backend = next(j for j in result.jobs if j.job == "backend-services")
    assert backend.unresolved == ["R99"] and backend.resolved == 2
    assert result.metrics()["unresolved"] == 1
    assert "match no entry" in "\n".join(runner._retrieval_md(result))


def test_a_fact_that_shares_no_words_with_the_post_is_missed_by_the_small_settings(sample):
    edit(sample / "eval.json", lambda d: d["jobs"][0]["relevant"].append({"id": "A4-01"}))
    result = retrieval.run(load(sample))
    android = next(j for j in result.jobs if j.job == "android-feature-dev")
    assert android.resolved == 6
    assert android.found[retrieval.WHOLE] == 6  # the whole kit has it
    assert android.found["hybrid k10"] == 4 and "A4-01" in android.missed["hybrid k10"]
    assert android.found["hybrid k40"] == 6  # a larger k gives it back, at the cost of prompt size
    assert android.chars["hybrid k10"] < android.chars["hybrid k40"] < android.chars[retrieval.WHOLE]


def test_jobs_without_labels_are_skipped(sample):
    result = retrieval.run(load(sample))
    assert "secure-mobile-cleared" not in {j.job for j in result.jobs}


# --- verdict ----------------------------------------------------------------------------------

def test_stub_verdict_scores_the_labels():
    ds = load(SAMPLE)
    result = verdict.run(ds, verdict.StubFitBrain(ds.jobs))
    assert result.calls == 5
    assert result.accuracy("rag", "eligible") == 1.0
    assert result.accuracy("rag", "variant") == 0.8
    assert result.accuracy("rag", "fit") == 0.8
    wrong = {r.job for r in result.rows if r.correct("variant") is False}
    assert wrong == {"web-product-engineer"}
    assert result.metrics()["variant_accuracy"] == 0.8


def test_verdict_modes_whole_and_rag_use_different_prompts():
    ds = load(SAMPLE)
    brain = verdict.StubFitBrain(ds.jobs)
    result = verdict.run(ds, brain, ("rag", "whole"))
    assert result.calls == 10 and result.modes() == ["rag", "whole"]
    sizes = {m: [r.prompt_chars for r in result.rows if r.mode == m] for m in ("rag", "whole")}
    assert all(w >= r for w, r in zip(sizes["whole"], sizes["rag"])) and sizes["whole"] != sizes["rag"]


def test_verdict_counts_a_failed_call_as_wrong(sample):
    ds = load(sample)
    result = verdict.run(ds, StubBrain(replies=["not json", "still not json"]), ("whole",))
    assert all(r.error and r.got == {} for r in result.rows)  # the default reply of the stub is no JSON either
    assert result.calls == 10  # a call and its repair call for each of the 5 jobs
    assert result.accuracy("whole", "fit") == 0.0 and result.accuracy("whole", "eligible") == 0.0
    assert "Wrong or failed" in "\n".join(runner._verdict_md(result))


def test_verdict_rejects_an_unknown_mode():
    ds = load(SAMPLE)
    with pytest.raises(DatasetError, match="Unknown verdict mode"):
        verdict.run(ds, verdict.StubFitBrain(ds.jobs), ("fancy",))


def test_stub_has_no_reply_for_an_unknown_prompt():
    from gigflow.brain import BrainError

    with pytest.raises(BrainError):
        verdict.StubFitBrain(load(SAMPLE).jobs).ask("a prompt of no job")


# --- the run, the table, the history -----------------------------------------------------------

def test_run_makes_a_table_with_date_and_commit():
    run = runner.run_eval(load(SAMPLE), ("grounding", "retrieval"), commit="abc1234")
    assert run.commit == "abc1234" and len(run.when) == 16
    assert "Commit: `abc1234`" in run.markdown and "| Pass rate | 100% (5/5) |" in run.markdown
    assert "hybrid k40 + always-on (the prompt)" in run.markdown
    assert not run.failures
    data = json.loads(run.to_json())
    assert data["commit"] == "abc1234" and data["metrics"]["grounding"]["pass_rate"] == 1.0
    assert data["metrics"]["retrieval"]["labels"] == 15


def test_thresholds_make_a_failure(sample):
    edit(sample / "eval.json", lambda d: d["thresholds"].update({"grounding.pass_rate": 1.0, "retrieval.recall_shown": 1.01}))
    run = runner.run_eval(load(sample), ("grounding", "retrieval"), commit="x")
    assert run.failures == ["retrieval.recall_shown = 1.000, minimum 1.010"]
    assert "### Failures" in run.markdown


def test_thresholds_of_a_suite_that_did_not_run_are_ignored():
    run = runner.run_eval(load(SAMPLE), ("grounding",), commit="x")
    assert not run.failures


def test_a_suite_that_cannot_run_is_a_failure_not_a_crash():
    run = runner.run_eval(load(SAMPLE), ("grounding", "verdict"), commit="x")  # no brain
    assert any("verdict did not run" in f for f in run.failures)
    assert "NOT RUN" in run.markdown and "grounding" in run.suites


def test_unknown_suite_is_reported():
    run = runner.run_eval(load(SAMPLE), ("grounding", "nonsense"), commit="x")
    assert any("unknown suite" in f for f in run.failures)


def test_save_keeps_a_history(tmp_path):
    run = runner.run_eval(load(SAMPLE), ("grounding",), commit="x")
    json_path, md_path = runner.save(run, tmp_path / "history")
    assert json_path.is_file() and md_path.is_file()
    assert (tmp_path / "history" / "latest-sample.json").is_file()
    assert json.loads(json_path.read_text(encoding="utf-8"))["dataset"] == "sample"
    runner.save(run, tmp_path / "history")  # a second run in the same minute overwrites, it does not fail


def test_commit_hash_is_short_or_unknown(tmp_path):
    assert runner.commit_hash(tmp_path) == "unknown"
    assert runner.commit_hash(REPO_ROOT)  # the repository itself


# --- the command ------------------------------------------------------------------------------

def run_cli(*args):
    with pytest.raises(SystemExit) as exit_:
        cli.main(["eval", *args])
    return exit_.value.code


def test_cli_public_set_all_suites_with_the_stub(capsys):
    code = run_cli("--dataset", "public", "--suite", "all", "--stub", "--no-save", "--verbose")
    out = capsys.readouterr().out
    assert code == 0
    assert "### Grounding" in out and "### Retrieval" in out and "### Verdict" in out


def test_cli_verdict_uses_the_stub_without_live(capsys):
    assert run_cli("--suite", "verdict", "--no-save") == 0
    out = capsys.readouterr().out
    assert "stub model, no model call" in out and "verdict" in out


def test_cli_live_and_stub_exclude_each_other(capsys):
    assert run_cli("--suite", "verdict", "--live", "--stub", "--no-save") == 2


def test_cli_unknown_dataset(capsys, tmp_path):
    assert run_cli("--dataset", str(tmp_path / "nothing"), "--no-save") == 2
    assert "ERROR" in capsys.readouterr().out


def test_cli_returns_1_when_a_threshold_fails(sample, capsys):
    edit(sample / "eval.json", lambda d: d["thresholds"].update({"grounding.pass_rate": 1.5}))
    assert run_cli("--dataset", str(sample), "--no-save") == 1


def test_cli_saves_into_the_out_folder(tmp_path, capsys):
    code = run_cli("--out", str(tmp_path / "out"))
    assert code == 0
    assert list((tmp_path / "out").glob("latest-sample.*"))
    assert "saved:" in capsys.readouterr().out


def test_cli_private_without_a_data_folder_is_an_error(monkeypatch, tmp_path, capsys):
    monkeypatch.delenv("GIGFLOW_DATA", raising=False)
    monkeypatch.setenv("GIGFLOW_CONFIG", str(tmp_path / "none.toml"))
    assert run_cli("--dataset", "private", "--no-save") == 2
    assert "private data folder" in capsys.readouterr().out


def test_cli_private_set_is_found_in_the_data_folder(monkeypatch, tmp_path, sample, capsys):
    data = tmp_path / "data"
    (data / "evals").mkdir(parents=True)
    shutil.copytree(sample, data / "evals" / "private")
    monkeypatch.setenv("GIGFLOW_DATA", str(data))
    assert run_cli("--dataset", "private", "--suite", "grounding") == 0
    assert list((data / "evals" / "history").glob("*.json"))  # the history lives in the data folder


# --- the sample set stays public-safe -----------------------------------------------------------

def test_sample_set_has_no_real_contact_data():
    text = "".join(p.read_text(encoding="utf-8", errors="replace") for p in SAMPLE.rglob("*") if p.is_file())
    assert "@example.com" in text or "example" in text
    for line in text.splitlines():
        assert "@" not in line or "example.com" in line  # the only e-mail address is the made-up one
