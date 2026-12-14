"""The "brain": a language model behind one small interface.

Backends:
- ClaudeCodeBrain: Claude Code in non-interactive mode (`claude -p`) on the user's own login.
- StubBrain: canned replies, for tests and for running without a model.
An Anthropic SDK backend (API key) can be added later behind the same interface.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol, runtime_checkable


ERROR_TEXT_LIMIT = 500

# `--tools ""` removes every built-in tool; the other flags keep MCP servers,
# CLAUDE.md files, hooks, plugins and saved sessions out of the call.
ISOLATION_FLAGS = ("--tools", "", "--strict-mcp-config", "--safe-mode", "--no-session-persistence")


class BrainError(Exception):
    """A model call failed."""


class BrainNotFoundError(BrainError):
    """The CLI is missing or cannot be started."""


class BrainExitError(BrainError):
    """The CLI exited with a non-zero code or reported an error."""


class BrainTimeoutError(BrainError):
    """No reply within the time limit."""


class BrainEmptyOutputError(BrainError):
    """The CLI succeeded but returned no text."""


class BrainOutputError(BrainError):
    """The CLI output could not be parsed."""


@runtime_checkable
class Brain(Protocol):
    name: str

    def ask(self, prompt: str, *, system: str | None = None, model: str | None = None) -> str:
        """Send one prompt and return the text reply."""
        ...


def find_claude_cli(executable: str = "claude") -> str | None:
    """Path of the Claude Code CLI, or None.

    Looks on PATH first; for the default name also in the native installer's folder.
    """
    found = shutil.which(executable)
    if found or executable != "claude":
        return found
    fallback = Path.home() / ".local" / "bin" / "claude.exe"
    return str(fallback) if fallback.is_file() else None


def _trim(text: str | bytes | None) -> str:
    """The end of an error text, short enough for an exception message."""
    if isinstance(text, bytes):
        text = text.decode("utf-8", errors="replace")
    text = (text or "").strip()
    return text if len(text) <= ERROR_TEXT_LIMIT else "..." + text[-ERROR_TEXT_LIMIT:]


def _parse_reply(stdout: str) -> str:
    """The text of a `--output-format json` reply."""
    if not stdout.strip():
        raise BrainEmptyOutputError("The CLI returned no output")
    try:
        data = json.loads(stdout)
    except json.JSONDecodeError:
        raise BrainOutputError(f"The CLI output is not JSON: {_trim(stdout)}") from None
    if not isinstance(data, dict):
        raise BrainOutputError(f"Unexpected JSON from the CLI: {_trim(stdout)}")
    result = data.get("result")
    if data.get("is_error"):
        raise BrainExitError(f"The CLI reported an error: {_trim(str(result or data.get('subtype')))}")
    if not isinstance(result, str):
        raise BrainOutputError(f"No result text in the CLI output: {_trim(stdout)}")
    if not result.strip():
        raise BrainEmptyOutputError("The model returned an empty reply")
    return result.strip()


@dataclass
class ClaudeCodeBrain:
    executable: str = "claude"
    default_model: str | None = "sonnet"
    timeout_seconds: int = 300
    retry_on_timeout: bool = False
    name: str = "claude-code"

    def available(self) -> bool:
        return find_claude_cli(self.executable) is not None

    def build_command(self, *, system: str | None = None, model: str | None = None) -> list[str]:
        """The command line; the prompt itself goes to stdin.

        Prompts can carry untrusted text, so the model gets no tools, no MCP servers,
        no local customizations, and the session is not saved.
        """
        cmd = [self.executable, "-p", "--output-format", "json", *ISOLATION_FLAGS]
        if model or self.default_model:
            cmd += ["--model", model or self.default_model]
        if system:
            cmd += ["--append-system-prompt", system]
        return cmd

    def ask(self, prompt: str, *, system: str | None = None, model: str | None = None) -> str:
        """Run the CLI with the prompt on stdin and return the reply text.

        Raises a BrainError subclass on failure.
        """
        path = find_claude_cli(self.executable)
        if path is None:
            raise BrainNotFoundError(f"Claude Code CLI not found: {self.executable}")
        cmd = self.build_command(system=system, model=model)
        cmd[0] = path
        done = self._run(cmd, prompt)
        if done.returncode != 0:
            detail = _trim(done.stderr) or _trim(done.stdout)
            raise BrainExitError(f"The CLI exited with code {done.returncode}: {detail}")
        return _parse_reply(done.stdout or "")

    def _run(self, cmd: list[str], prompt: str) -> subprocess.CompletedProcess[str]:
        attempts = 2 if self.retry_on_timeout else 1
        for attempt in range(1, attempts + 1):
            try:
                # An empty temporary folder: no repository or project files around the call.
                with tempfile.TemporaryDirectory(prefix="job-agent-", ignore_cleanup_errors=True) as cwd:
                    return subprocess.run(
                        cmd,
                        input=prompt,
                        capture_output=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=self.timeout_seconds,
                        cwd=cwd,
                    )
            except subprocess.TimeoutExpired as exc:
                if attempt == attempts:
                    message = f"No reply within {self.timeout_seconds} s ({attempts} attempt(s))"
                    stderr = _trim(exc.stderr)
                    raise BrainTimeoutError(f"{message}: {stderr}" if stderr else message) from None
            except OSError as exc:
                raise BrainNotFoundError(f"Could not start the CLI: {_trim(str(exc))}") from None
        raise AssertionError("unreachable")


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
