import json
import subprocess
from pathlib import Path

import pytest

from job_agent import brain
from job_agent.brain import (
    Brain,
    BrainEmptyOutputError,
    BrainError,
    BrainExitError,
    BrainNotFoundError,
    BrainOutputError,
    BrainTimeoutError,
    ClaudeCodeBrain,
    ISOLATION_FLAGS,
    StubBrain,
    find_claude_cli,
)


class FakeRun:
    """Stands in for subprocess.run: returns or raises the queued outcomes."""

    def __init__(self):
        self.outcomes = []
        self.calls = []

    def reply(self, stdout="", stderr="", returncode=0):
        self.outcomes.append(subprocess.CompletedProcess([], returncode, stdout, stderr))

    def __call__(self, cmd, **kwargs):
        self.calls.append((cmd, kwargs))
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


@pytest.fixture(autouse=True)
def run(monkeypatch):
    """No test in this module can start a real CLI."""
    fake = FakeRun()
    monkeypatch.setattr(brain.subprocess, "run", fake)
    monkeypatch.setattr(brain.shutil, "which", lambda name: f"/bin/{name}" if name == "claude" else None)
    return fake


def envelope(result="Hello", **extra):
    return json.dumps({"type": "result", "is_error": False, "result": result, **extra})


def test_backends_meet_the_interface():
    assert isinstance(StubBrain(), Brain)
    assert isinstance(ClaudeCodeBrain(), Brain)


def test_stub_replies_in_order():
    b = StubBrain(replies=["one", "two"], default="d")
    assert [b.ask("a"), b.ask("b"), b.ask("c")] == ["one", "two", "d"]
    assert b.prompts == ["a", "b", "c"]


def test_claude_command_line():
    b = ClaudeCodeBrain(default_model="sonnet")
    assert b.build_command() == ["claude", "-p", "--output-format", "json", *ISOLATION_FLAGS, "--model", "sonnet"]
    cmd = b.build_command(system="Be brief.", model="opus")
    assert cmd[-4:] == ["--model", "opus", "--append-system-prompt", "Be brief."]


def test_ask_sends_prompt_on_stdin_and_parses_json(run):
    run.reply(envelope("  Hello there \n"))
    assert ClaudeCodeBrain().ask("secret prompt \u00e9") == "Hello there"
    cmd, kwargs = run.calls[0]
    assert cmd == ["/bin/claude", "-p", "--output-format", "json", *ISOLATION_FLAGS, "--model", "sonnet"]
    assert kwargs["input"] == "secret prompt \u00e9"
    assert kwargs["encoding"] == "utf-8"
    assert kwargs["timeout"] == 300


def test_call_has_no_tools():
    cmd = ClaudeCodeBrain().build_command()
    assert cmd[cmd.index("--tools") + 1] == ""
    assert cmd[cmd.index("--tools") + 2].startswith("--")
    assert {"--strict-mcp-config", "--safe-mode", "--no-session-persistence"} <= set(cmd)


def test_call_runs_in_an_empty_temporary_folder(monkeypatch):
    seen = {}

    def fake(cmd, **kwargs):
        cwd = Path(kwargs["cwd"])
        seen["cwd"] = cwd
        seen["empty"] = cwd.is_dir() and not any(cwd.iterdir())
        return subprocess.CompletedProcess(cmd, 0, envelope(), "")

    monkeypatch.setattr(brain.subprocess, "run", fake)
    ClaudeCodeBrain().ask("p")
    assert seen["empty"]
    assert not seen["cwd"].exists()
    assert not seen["cwd"].resolve().is_relative_to(Path(__file__).resolve().parent.parent)


def test_ask_passes_model_system_and_timeout(run):
    run.reply(envelope())
    ClaudeCodeBrain(timeout_seconds=5).ask("p", system="Be brief.", model="opus")
    cmd, kwargs = run.calls[0]
    assert cmd[-4:] == ["--model", "opus", "--append-system-prompt", "Be brief."]
    assert kwargs["timeout"] == 5


@pytest.mark.parametrize(
    ("stdout", "error"),
    [
        ("", BrainEmptyOutputError),
        ("  \n", BrainEmptyOutputError),
        (envelope("  "), BrainEmptyOutputError),
        ("not json", BrainOutputError),
        ("[1, 2]", BrainOutputError),
        (json.dumps({"type": "result"}), BrainOutputError),
        (envelope("Usage limit reached", is_error=True), BrainExitError),
    ],
)
def test_ask_bad_output(run, stdout, error):
    run.reply(stdout)
    with pytest.raises(error):
        ClaudeCodeBrain().ask("p")


def test_ask_non_zero_exit_shows_trimmed_stderr(run):
    run.reply(stderr="x" * 2000 + "the reason", returncode=2)
    with pytest.raises(BrainExitError, match="code 2.*the reason") as info:
        ClaudeCodeBrain().ask("p")
    assert len(str(info.value)) < 600


def test_ask_non_zero_exit_falls_back_to_stdout(run):
    run.reply(stdout="not logged in", returncode=1)
    with pytest.raises(BrainExitError, match="not logged in"):
        ClaudeCodeBrain().ask("p")


def test_ask_timeout_does_not_retry_by_default(run):
    run.outcomes = [subprocess.TimeoutExpired("claude", 300)]
    with pytest.raises(BrainTimeoutError, match="300 s"):
        ClaudeCodeBrain().ask("p")
    assert len(run.calls) == 1


def test_ask_retries_once_after_timeout(run):
    run.outcomes = [subprocess.TimeoutExpired("claude", 300)]
    run.reply(envelope("second"))
    assert ClaudeCodeBrain(retry_on_timeout=True).ask("p") == "second"
    assert len(run.calls) == 2


def test_ask_gives_up_after_one_retry(run):
    run.outcomes = [subprocess.TimeoutExpired("claude", 300, stderr=b"slow")] * 2
    with pytest.raises(BrainTimeoutError, match="slow"):
        ClaudeCodeBrain(retry_on_timeout=True).ask("p")
    assert len(run.calls) == 2


def test_ask_cli_not_found(run):
    with pytest.raises(BrainNotFoundError):
        ClaudeCodeBrain(executable="no-such-cli").ask("p")
    assert run.calls == []


def test_ask_cli_cannot_start(run):
    run.outcomes = [FileNotFoundError("gone")]
    with pytest.raises(BrainNotFoundError, match="gone"):
        ClaudeCodeBrain().ask("p")


def test_every_failure_is_a_brain_error():
    for error in (BrainNotFoundError, BrainExitError, BrainTimeoutError, BrainEmptyOutputError, BrainOutputError):
        assert issubclass(error, BrainError)


def test_cli_lookup_falls_back_to_installer_folder(monkeypatch, tmp_path):
    monkeypatch.setattr(brain.shutil, "which", lambda name: None)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert find_claude_cli() is None
    exe = tmp_path / ".local" / "bin" / "claude.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"")
    assert find_claude_cli() == str(exe)


def test_cli_lookup_returns_path_or_none():
    assert find_claude_cli("definitely-not-a-real-binary-xyz") is None
