"""The "brain": a language model behind one small interface.

Backends:
- ClaudeCodeBrain: Claude Code in non-interactive mode (`claude -p`) on the user's own login.
- StubBrain: canned replies, for tests and for running without a model.
An Anthropic SDK backend (API key) can be added later behind the same interface.
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable


@runtime_checkable
class Brain(Protocol):
    name: str

    def ask(self, prompt: str, *, system: str | None = None, model: str | None = None) -> str:
        """Send one prompt and return the text reply."""
        ...


def find_claude_cli(executable: str = "claude") -> str | None:
    """Path of the Claude Code CLI if it is on PATH, else None."""
    return shutil.which(executable)


@dataclass
class ClaudeCodeBrain:
    executable: str = "claude"
    default_model: str | None = None
    timeout_seconds: int = 600
    name: str = "claude-code"

    def available(self) -> bool:
        return find_claude_cli(self.executable) is not None

    def build_command(self, *, system: str | None = None, model: str | None = None) -> list[str]:
        """The command line; the prompt itself goes to stdin."""
        cmd = [self.executable, "-p", "--output-format", "text"]
        if model or self.default_model:
            cmd += ["--model", model or self.default_model]
        if system:
            cmd += ["--append-system-prompt", system]
        return cmd

    def ask(self, prompt: str, *, system: str | None = None, model: str | None = None) -> str:
        raise NotImplementedError("ClaudeCodeBrain.ask is built in milestone M2")


@dataclass
class StubBrain:
    """Returns replies in order (or a fixed default) and records every prompt."""

    replies: list[str] = field(default_factory=list)
    default: str = "STUB REPLY"
    name: str = "stub"
    prompts: list[str] = field(default_factory=list)

    def ask(self, prompt: str, *, system: str | None = None, model: str | None = None) -> str:
        self.prompts.append(prompt)
        return self.replies.pop(0) if self.replies else self.default
