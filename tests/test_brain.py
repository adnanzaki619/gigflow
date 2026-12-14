import pytest

from job_agent.brain import Brain, ClaudeCodeBrain, StubBrain, find_claude_cli


def test_backends_meet_the_interface():
    assert isinstance(StubBrain(), Brain)
    assert isinstance(ClaudeCodeBrain(), Brain)


def test_stub_replies_in_order():
    b = StubBrain(replies=["one", "two"], default="d")
    assert [b.ask("a"), b.ask("b"), b.ask("c")] == ["one", "two", "d"]
    assert b.prompts == ["a", "b", "c"]


def test_claude_command_line():
    b = ClaudeCodeBrain(default_model="sonnet")
    assert b.build_command() == ["claude", "-p", "--output-format", "text", "--model", "sonnet"]
    cmd = b.build_command(system="Be brief.", model="opus")
    assert cmd[-4:] == ["--model", "opus", "--append-system-prompt", "Be brief."]


def test_claude_ask_is_not_built_yet():
    with pytest.raises(NotImplementedError):
        ClaudeCodeBrain().ask("hi")


def test_cli_lookup_returns_path_or_none():
    assert find_claude_cli("definitely-not-a-real-binary-xyz") is None
