"""The agent harnesses `voice chat` can run, and how each one reports to the loop.

The loop itself (the terminal, the microphone, the speaker and the turn logic in `chat`) is
the same for every harness. What differs is how a harness is started so that it reports its
prompts and replies to the session's socket:

    claude    Claude Code, with hooks added through --settings for this one session
    codex     Codex, with hooks added through -c; Codex asks once to trust them
    copilot   GitHub Copilot CLI, with a plugin folder of hooks through --plugin-dir
    pi        Pi, with the extension beside this file through -e
    other     any program on PATH that speaks the socket contract itself

Claude Code, Codex and Copilot run `voice chat --hook` for each event, which forwards it to
the session (`chat.hook`). Pi's extension and other programs write to the socket directly,
as docs/harness-contract.md describes.
"""

from __future__ import annotations

import contextlib
import json
import os
import shlex
import stat
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from voice import state

DIALOG_TOOLS = ("AskUserQuestion", "ExitPlanMode")  # Claude Code tools that open a question dialog
PI_EXTENSION = Path(__file__).with_name("pi_extension.ts")
COPILOT_PLUGIN = "copilot-plugin"  # the plugin folder's name in the state folder
TRANSCRIPT_TAIL = 4 * 1024 * 1024  # bytes of a Copilot transcript read back for the last reply
TRANSCRIPT_WAIT = 2.0  # seconds the hook waits for Copilot to write the reply it reports
HOOK_TIMEOUT = 5  # seconds a harness waits for `voice chat --hook`


@dataclass(frozen=True)
class Harness:
    name: str     # the --flag that picks it, and the value of VOICE_CHAT_HARNESS
    program: str  # looked up on PATH
    title: str    # how messages name it


BUILT_IN = {h.name: h for h in (
    Harness("claude", "claude", "Claude Code"),
    Harness("codex", "codex", "Codex"),
    Harness("copilot", "copilot", "GitHub Copilot CLI"),
    Harness("pi", "pi", "Pi"),
)}
DEFAULT = "claude"


def find(name: str) -> Harness:
    """The built-in harness called `name`, or any other program, which then has to speak the
    socket contract itself."""
    return BUILT_IN.get(name) or Harness(name, name, name)


def hook_command() -> str:
    """The command a harness runs for each event. The same for every session, so a harness that
    asks the user to trust its hooks, as Codex does, asks once rather than every session."""
    return " ".join(shlex.quote(part) for part in [sys.executable, "-I", "-m", "voice.cli", "chat", "--hook"])


def claude_settings() -> dict:
    """The hooks a session adds to Claude Code through --settings."""
    entry = [{"hooks": [{"type": "command", "command": hook_command(), "timeout": HOOK_TIMEOUT}]}]
    question = [{"matcher": "|".join(DIALOG_TOOLS), **entry[0]}]  # dialogs the typed text must not land in
    return {"hooks": {"UserPromptSubmit": entry, "Stop": entry, "Notification": entry, "PreToolUse": question}}


def codex_options() -> list[str]:
    """The -c options that add the hooks to Codex. A JSON string is also a TOML string, as long
    as characters outside the basic plane stay unescaped: TOML has no surrogate pairs."""
    command = json.dumps(hook_command(), ensure_ascii=False)
    entry = f"[{{hooks=[{{type=\"command\",command={command},timeout={HOOK_TIMEOUT}}}]}}]"
    return ["-c", f"hooks.UserPromptSubmit={entry}", "-c", f"hooks.Stop={entry}"]


def copilot_plugin() -> Path:
    """Write the plugin folder Copilot loads through --plugin-dir, and return it. Copilot reads
    a plugin in Claude Code's layout and sends Claude Code's payloads to its hooks."""
    root = state.folder() / COPILOT_PLUGIN
    entry = [{"hooks": [{"type": "command", "command": hook_command(), "timeout": HOOK_TIMEOUT}]}]
    files = {
        ".claude-plugin/plugin.json": {"name": "voice-chat", "version": "1.0.0",
                                       "description": "Reports prompts and replies to voice chat"},
        "hooks/hooks.json": {"hooks": {"UserPromptSubmit": entry, "Stop": entry}},
    }
    for relative, content in files.items():
        _write_private(root / relative, json.dumps(content, indent=2) + "\n")
    return root


def _write_private(path: Path, text: str) -> None:
    """Replace a file below the state folder in one step, refusing links on the way."""
    for folder in reversed([path.parent, *path.parent.parents]):
        if not folder.is_relative_to(state.STATE) or folder == state.STATE:
            continue
        if folder.is_symlink():
            raise OSError(f"{folder} is a link; voice keeps its state only in real folders")
        folder.mkdir(mode=0o700, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=f"{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as out:
            out.write(text)
        os.replace(temp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temp)
        raise


def argv(harness: Harness, program: str, args: list[str]) -> list[str]:
    """The command line that starts `harness` from its path `program`, reporting to the loop.
    The user's own options follow unchanged, so a harness's resume flags or subcommands work."""
    if harness.name == "claude":
        return [program, "--settings", json.dumps(claude_settings()), *args]
    if harness.name == "codex":
        return [program, *codex_options(), *args]
    if harness.name == "copilot":
        return [program, "--plugin-dir", str(copilot_plugin()), *args]
    if harness.name == "pi":
        return [program, "-e", str(PI_EXTENSION), *args]
    return [program, *args]


def prompt_note(name: str, instruction: str) -> dict:
    """The hook output that adds `instruction` to a prompt, in the form the harness reads."""
    if name == "copilot":  # Copilot reads only its own field, even from a hook in Claude Code's layout
        return {"additionalContext": instruction}
    return {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": instruction}}


def transcript_reply(path: object, wait: float = TRANSCRIPT_WAIT) -> str:
    """The reply to the latest message in a Copilot session transcript, or "" when there is
    none. Copilot's Stop payload names the transcript instead of carrying the reply, and runs
    the hook before the reply is written there, so this waits up to `wait` seconds for it."""
    if not isinstance(path, str) or Path(path).name != "events.jsonl":
        return ""
    deadline = time.monotonic() + wait
    while True:
        reply = _latest_reply(path)
        if reply or time.monotonic() >= deadline:
            return reply or ""
        time.sleep(0.05)


def _latest_reply(path: str) -> str | None:
    """The last reply written after the latest user message; None while there is none yet, and
    "" for a transcript that cannot be read."""
    try:
        # Non-blocking, so a pipe by that name cannot hold the hook; then only a regular file.
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as transcript:
            info = os.fstat(transcript.fileno())
            if not stat.S_ISREG(info.st_mode):
                return ""
            size = info.st_size
            transcript.seek(max(0, size - TRANSCRIPT_TAIL))
            lines = transcript.read().splitlines()
    except OSError:
        return ""
    for line in reversed(lines):
        try:
            record = json.loads(line)
        except ValueError:
            continue
        kind = record.get("type") if isinstance(record, dict) else None
        if kind == "user.message":
            return None  # the reply to it is not written yet
        if kind != "assistant.message":
            continue
        data = record.get("data")
        content = data.get("content") if isinstance(data, dict) else None
        if isinstance(content, str) and content.strip():
            return content
    return None
