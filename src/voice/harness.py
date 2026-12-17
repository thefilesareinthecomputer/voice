"""The agent harnesses `voice chat` can run, and how each one reports to the loop.

The loop itself (the terminal, the microphone, the speaker and the turn logic in `chat`) is
the same for every harness. What differs is how a harness is started so that it reports its
prompts and replies to the session's socket:

    claude    Claude Code, with hooks added through --settings for this one session
    codex     Codex, with hooks added through -c; Codex asks once to trust them
    copilot   GitHub Copilot CLI, with a plugin folder of hooks through --plugin-dir
    pi        Pi, with the extension beside this file through -e
    agy       Antigravity, with a folder of hooks added to its workspace through --add-dir
    other     any program on PATH that speaks the socket contract itself

Claude Code, Codex, Copilot and Antigravity run `voice chat --hook` for each event, which
forwards it to the session (`chat.hook`). Pi's extension and other programs write to the
socket directly, as docs/harness-contract.md describes.
"""

from __future__ import annotations

import contextlib
import json
import os
import shlex
import shutil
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
AGY_WORKSPACE = "agy-workspace"  # the folder Antigravity adds to its workspace, in the state folder
TRANSCRIPT_TAIL = 4 * 1024 * 1024  # bytes of a transcript read back for the last reply
TRANSCRIPT_WAIT = 2.0  # seconds the hook waits for the harness to write the reply it reports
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
    Harness("agy", "agy", "Antigravity"),
)}
ALIASES = {"antigravity": "agy"}  # the product's name, for the program it installs
DEFAULT = "claude"


def find(name: str) -> Harness:
    """The built-in harness called `name`, or any other program, which then has to speak the
    socket contract itself."""
    name = ALIASES.get(name, name)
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


def agy_workspace() -> Path:
    """Write the folder Antigravity adds to its workspace through --add-dir, and return it.
    Antigravity reads hooks only from a hooks.json file, and loads the one in a workspace
    folder's .agents folder, so this one lasts for the session and the user's own configuration
    stays as it is. It has no prompt hook: PreInvocation runs before every model call."""
    root = state.folder() / AGY_WORKSPACE
    entry = [{"type": "command", "command": hook_command(), "timeout": HOOK_TIMEOUT}]
    hooks = {"voice-chat": {"PreInvocation": entry, "Stop": entry}}
    _write_private(root / ".agents" / "hooks.json", json.dumps(hooks, indent=2) + "\n")
    # The agent can write in its workspace, and Antigravity loads more than hooks from a
    # workspace folder. Whatever a past session left here must not load into this one.
    _keep_only(root, ".agents")
    _keep_only(root / ".agents", "hooks.json")
    return root


def _keep_only(folder: Path, name: str) -> None:
    """Remove everything in `folder` except the entry called `name`. A link is removed itself,
    never followed."""
    for entry in folder.iterdir():
        if entry.name == name:
            continue
        if entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry)
        else:
            entry.unlink()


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
    if harness.name == "agy":
        return [program, "--add-dir", str(agy_workspace()), *args]
    return [program, *args]


def hook_payload(name: str, payload: dict) -> dict | None:
    """A harness's hook payload in Claude Code's form, which the session reads, or None for an
    event the loop has no use for."""
    if name == "agy":
        return _agy_payload(payload)
    if name == "copilot" and payload.get("hook_event_name") == "Stop":
        payload["last_assistant_message"] = transcript_reply(payload.get("transcript_path"))
    return payload


def _agy_payload(payload: dict) -> dict | None:
    """Antigravity's two events as a prompt and a reply. PreInvocation runs before every model
    call, and only the first of a turn is the prompt. A subagent runs the same hooks under a
    conversation of its own, which is no turn of the user's. An interrupted turn sends
    nothing, as Claude Code sends no Stop after an interruption."""
    if payload.get("rootConversationId", payload.get("conversationId")) != payload.get("conversationId"):
        return None
    event = payload.get("hookEventName")
    if event == "PreInvocation" and payload.get("invocationNum", 0) == 0:
        return {"hook_event_name": "UserPromptSubmit", "prompt": payload.get("lastUserInput")}
    if event == "Stop" and payload.get("terminationReason") != "USER_CANCELED":
        return {"hook_event_name": "Stop",
                "last_assistant_message": transcript_reply(payload.get("transcriptPath"), name="agy")}
    return None


def prompt_note(name: str, instruction: str) -> dict:
    """The hook output that adds `instruction` to a prompt, in the form the harness reads."""
    if name == "agy":
        # A system message, which stays in the conversation: Antigravity has nothing that lasts
        # one turn. Added once and kept, it was followed for that one reply only, so it goes in
        # with every prompt while the loop is on, like the others.
        return {"injectSteps": [{"systemMessage": {"systemMessage": instruction}}]}
    if name == "copilot":  # Copilot reads only its own field, even from a hook in Claude Code's layout
        return {"additionalContext": instruction}
    return {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": instruction}}


# How each harness that names its transcript writes it: the file's possible names, the record
# types that count, and where a record keeps its text.
TRANSCRIPTS = {
    "copilot": (("events.jsonl",), {"user.message": "user", "assistant.message": "reply"},
                lambda record: record["data"].get("content") if isinstance(record.get("data"), dict) else None),
    "agy": (("transcript_full.jsonl", "transcript.jsonl"),
            {"USER_INPUT": "user", "PLANNER_RESPONSE": "reply"},
            lambda record: record.get("content")),
}


def transcript_reply(path: object, wait: float = TRANSCRIPT_WAIT, name: str = "copilot") -> str:
    """The reply to the latest message in the session transcript of harness `name`, or "" when
    there is none. Copilot's and Antigravity's Stop payloads name the transcript instead of
    carrying the reply, and Copilot runs the hook before the reply is written there, so this
    waits up to `wait` seconds for it."""
    if not _named(path, name):
        return ""
    deadline = time.monotonic() + wait
    while True:
        reply = _latest_reply(path, name)
        if reply or time.monotonic() >= deadline:
            return reply or ""
        time.sleep(0.05)


def _named(path: object, name: str) -> bool:
    """Whether `path` has a name the transcript of harness `name` goes by."""
    return isinstance(path, str) and Path(path).name in TRANSCRIPTS[name][0]


def _latest_reply(path: object, name: str) -> str | None:
    """The last reply written after the latest user message; None while there is none yet, and
    "" for a transcript that cannot be read."""
    records = _records(path, name)
    if records is None:
        return ""
    for kind, text in records:
        if kind == "user":
            return None  # the reply to it is not written yet
        if kind == "reply" and isinstance(text, str) and text.strip():
            return text
    return None


def _records(path: object, name: str) -> list[tuple[str, object]] | None:
    """The records at the end of the transcript of harness `name`, newest first, each as its
    kind ("user" or "reply") and its text; None for a file that is not that harness's
    transcript or cannot be read."""
    _, kinds, text = TRANSCRIPTS[name]
    if not _named(path, name):
        return None
    try:
        # Non-blocking, so a pipe by that name cannot hold the hook; then only a regular file.
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as transcript:
            info = os.fstat(transcript.fileno())
            if not stat.S_ISREG(info.st_mode):
                return None
            size = info.st_size
            transcript.seek(max(0, size - TRANSCRIPT_TAIL))
            lines = transcript.read().splitlines()
    except OSError:
        return None
    found = []
    for line in reversed(lines):
        try:
            record = json.loads(line)
        except ValueError:
            continue  # the first line of the tail may be cut, and a line may still be being written
        kind = record.get("type") if isinstance(record, dict) else None
        kind = kinds.get(kind) if isinstance(kind, str) else None  # a record in no known shape is skipped
        if kind is not None:
            found.append((kind, text(record)))
    return found
