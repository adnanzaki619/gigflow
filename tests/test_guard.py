import subprocess

import pytest

from gigflow import guard


def test_blocklist_terms_and_regex():
    rules = guard.parse_blocklist("# comment\n\nSecretName\nre:\\bPRJ-\\d+\\b\n")
    assert len(rules) == 2
    hits = guard.scan_text("f.py", "ok line\nuses secretname here\nsee PRJ-123\nSecretNames is fine\n", rules)
    assert [(h.line, h.label) for h in hits] == [(2, "blocklist line 3"), (3, "blocklist line 4 (regex)")]


def test_labels_never_contain_the_term():
    rules = guard.parse_blocklist("SecretName\n")
    assert "SecretName" not in rules[0].label


def test_contact_rules_catch_formats():
    rules = guard.contact_rules(
        {"email": "alex@example.com", "phone": "+1 555 010 0199", "linkedin": "https://linkedin.com/in/alex-ex"}
    )
    text = "mail ALEX@example.com\ncall (555) 010-0199\ncall 5550100199\nlinkedin.com/in/alex-ex/\n15550100199000\n"
    lines = [h.line for h in guard.scan_text("x", text, rules)]
    assert lines == [1, 2, 3, 4]


def _git(repo, *args):
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


@pytest.fixture
def private(tmp_path, monkeypatch):
    data = tmp_path / "private"
    data.mkdir()
    (data / "blocklist.txt").write_text("SecretName\n", encoding="utf-8")
    monkeypatch.setenv("GIGFLOW_DATA", str(data))
    return data


def test_staged_scan_blocks_and_passes(tmp_path, private, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    monkeypatch.chdir(repo)
    (repo / "a.txt").write_text("clean\n", encoding="utf-8")
    _git(repo, "add", "a.txt")
    assert guard.run(["--staged"]) == 0
    (repo / "b.txt").write_text("mentions SecretName\n", encoding="utf-8")
    _git(repo, "add", "b.txt")
    assert guard.run(["--staged"]) == 1


def test_message_file(tmp_path, private):
    msg = tmp_path / "MSG"
    msg.write_text("Fix the SecretName thing\n", encoding="utf-8")
    assert guard.run(["--message-file", str(msg)]) == 1


def test_missing_blocklist_refuses(tmp_path, private, capsys):
    (private / "blocklist.txt").unlink()
    f = tmp_path / "x.txt"
    f.write_text("hi\n", encoding="utf-8")
    assert guard.run([str(f)]) == 1  # a configured data folder without its blocklist never passes quietly
    err = capsys.readouterr().err
    assert "Blocklist not found" in err and "gigflow init" in err


def test_empty_blocklist_checks_contact_data_only(tmp_path, private):
    (private / "blocklist.txt").write_text("", encoding="utf-8")
    f = tmp_path / "x.txt"
    f.write_text("hi\n", encoding="utf-8")
    assert guard.run([str(f)]) == 0


def test_not_configured_skips(tmp_path, monkeypatch):
    monkeypatch.delenv("GIGFLOW_DATA", raising=False)
    monkeypatch.setenv("GIGFLOW_CONFIG", str(tmp_path / "none.toml"))
    f = tmp_path / "x.txt"
    f.write_text("SecretName\n", encoding="utf-8")
    assert guard.run([str(f)]) == 0
