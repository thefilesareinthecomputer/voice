"""`voice chat`: a hands-free conversation with Claude Code or another agent in this terminal.

`voice chat` runs `claude` (or another harness from `voice.harness`, such as `codex`) inside
a pseudo-terminal it owns and passes the keyboard and screen through untouched. When a
reply ends, its closing summary line is spoken; once playback ends the microphone opens, a
pause ends your turn, and the text is typed into the agent's prompt and submitted. Owning
the terminal is what lets it type there without an Accessibility or Automation grant.

    Control+Q         turn the loop off, or on again (it starts on)
    any other key     stop the speech or the listening in progress; the key goes to Claude
    "voice chat off"  said on its own, turns the loop off; so does 30 seconds of silence
                      while Claude is not working

Claude Code learns about the loop through `--settings` on this one session, which adds hooks
that report each prompt and reply over a private socket. While the loop is on, the prompt
hook adds a note to each message asking for the summary line; while it is off, the hook adds
nothing and Claude Code behaves as it always does. Nothing in ~/.claude changes. Other
harnesses report the same events in their own way (`voice.harness`).

Parakeet stays loaded while the loop is on and is released when it is off. Speech goes
through the resident speaker, started for the session if it was not running.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import pty
import queue
import re
import select
import shutil
import signal
import socket
import subprocess
import sys
import termios
import threading
import time
import traceback
import tty
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Any, NoReturn

from voice import harness, listen, models, serve, speak, state

LOG = state.STATE / "chat.log"
SILENCE = 4.0          # seconds of quiet that end your turn, unless --silence says otherwise
PATIENCE = 30.0        # seconds with no speech before the loop turns itself off
WAIT_LIMIT = 900.0     # after a <speak wait> reply with no report since, the microphone opens anyway
MAX_TURN = 600.0       # the longest single turn, in seconds
SUBMIT_DELAY = 0.15    # between the pasted text and Enter, so Claude Code reads Enter as a submit
TOGGLE_KEYS = (b"\x11", b"\x1b[113;5u")  # Control+Q, plain and in the kitty keyboard protocol
INTERRUPT_KEYS = (b"\x1b", b"\x1b[27u", b"\x03", b"\x1b[99;5u")  # Escape, Control+C, the same two ways
ENTER_KEYS = (b"\r", b"\x1b[13u")
RESUME_SECONDS = 2.0   # after a key that ends a turn with no event, before the microphone reopens;
                       # long enough for a real prompt's hook to arrive first and cancel it
# What the terminal sends on its own rather than for a key: focus changes, the mouse (Claude
# Code turns on reporting, so even moving the pointer over the window sends these), and answers
# to Claude Code's queries (keyboard protocol, device attributes, cursor position, status, color
# scheme, modes, window size, colors, version, graphics). These pass through without counting
# as typing.
REPORTS = re.compile(rb"\x1b\[[IO]"                       # focus in, out
                     rb"|\x1b\[<\d+;\d+;\d+[Mm]"          # mouse, SGR encoding
                     rb"|\x1b\[M[\x20-\xff]{3}"           # mouse, legacy encoding
                     rb"|\x1b\[\d+;\d+;\d+[Mt]"           # mouse in urxvt encoding; window size
                     rb"|\x1b\[[?>=][\d;]*[uc]"           # keyboard protocol; device attributes
                     rb"|\x1b\[\??[\d;]+[Rn]"             # cursor position; status, color scheme
                     rb"|\x1b\[\??[\d;]+\$y"              # mode
                     rb"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"  # colors and other OSC answers
                     rb"|\x1b[P_][^\x1b]*\x1b\\")         # version (DCS); graphics (APC)
OFF_PHRASES = {"voice chat off", "stop listening"}
DIALOG_NOTICES = {"permission_prompt", "elicitation_dialog"}  # notifications that mean a dialog is open
DIALOG_TOOLS = harness.DIALOG_TOOLS                            # tools that open one
SOUNDS = {"on": "/System/Library/Sounds/Glass.aiff", "off": "/System/Library/Sounds/Bottle.aiff"}
SOUND_SECONDS = 1.7    # the on sound lasts 1.65 s; afplay itself stays up about a second longer

# Added to each message while the loop is on, never while it is off.
INSTRUCTION = (
    "Voice chat is on: the user hears a spoken summary of your reply instead of reading it, "
    "and their message may be a speech transcript, so read past small transcription errors. "
    "End this reply with one line <speak>...</speak>: one "
    "to three plain spoken sentences saying what you did or found and what you need from the "
    "user next. If you need a decision, ask for it there. No file paths, code, commands, URLs "
    "or symbols in it; say them in words or say they are on screen. If you are not done and "
    "will report back on your own, such as while background agents or tasks still run, open "
    "the line with <speak wait> instead: the user is not asked to talk until your next reply."
)

# The last <speak> or <speak wait> line, and only when nothing but whitespace follows it.
SPEAK = re.compile(r"<speak(\s+wait)?>((?:(?!<speak(?:\s+wait)?>).)*?)</speak>\s*\Z",
                   re.DOTALL | re.IGNORECASE)
MARKS = re.compile(r"[*`#>]+|(?<!\w)_+|_+(?!\w)")
CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
MAX_SPOKEN = 400


def spoken(text: str) -> str:
    """The summary line that ends a reply, cleaned for speech, or "" when there is none."""
    found = SPEAK.search(text)
    if not found:
        return ""
    return " ".join(CONTROL.sub(" ", MARKS.sub("", found.group(2))).split())[:MAX_SPOKEN]


def waits(text: str) -> bool:
    """Whether the reply ends with a <speak wait> line: the agent will report back on its own,
    so the microphone stays closed until its next reply."""
    found = SPEAK.search(text)
    return bool(found and found.group(1))


def off_phrase(text: str) -> bool:
    return " ".join(re.sub(r"[^\w\s]", " ", text.lower()).split()) in OFF_PHRASES


class Session:
    """The loop's decisions, kept apart from the devices: `fx` does the work. Every method runs
    on the main thread. A listen or a playback reports back with the generation it started
    under, and a result from a generation that has since been cancelled is dropped."""

    def __init__(self, fx: Any) -> None:
        self.fx = fx
        self.on = False
        self.busy = False       # Claude is working on a prompt
        self.phase = "idle"     # or "speaking" or "listening"
        self.talking = False    # the listening in progress has heard something that counts as speech
        self.generation = 0
        self.pending: str | None = None  # a reply that came in while a summary played or the user talked
        self.held: str | None = None     # what was said while Claude was mid-turn, not yet typed
        self.sent: str | None = None     # the message typed last, until Claude Code reports that prompt
        self.waiting = False    # the last reply said the agent will report back: keep the microphone closed

    def start(self) -> None:
        if self.fx.load():
            self.on = True
            self.fx.claim()
            self._listen()

    def handle(self, event: tuple) -> None:
        kind = event[0]
        if kind == "toggle":
            self.toggle()
        elif kind == "off":  # another session's loop came on: one microphone loop at a time
            if self.on:
                self._turn_off("another voice chat came on")
                self.fx.notify("voice chat: moved", "Another voice chat is listening now. "
                               "This one is plain typing; press Control+Q here to take it back.")
        elif kind == "prompt":
            # No cancel here: typing has already stopped any speech or listening, and a turn
            # Claude starts itself (a background task or another agent finishing) must not cut
            # off the summary playing or the user mid-sentence.
            self.busy = True
            # The copy on disk goes only when this prompt is exactly the message that was typed.
            # Any other prompt, such as a turn another agent started or a later message that
            # happens to hold the same words, proves nothing about it.
            prompt = plain(event[1]) if len(event) > 1 else ""
            if self.sent is not None and self.sent == prompt:
                sent, self.sent = self.sent, None
                self.fx.delivered(sent)
        elif kind == "dialog":
            # A question dialog is opening, so a turn is under way even if no prompt event said
            # so. Text typed now would go into the dialog and be dropped.
            self.busy = True
        elif kind == "reply":
            # No prompt event needs to come first: Claude starts some turns itself, and their
            # replies are spoken too.
            self.busy = False
            if self._flush():  # what was said during the turn goes in now, ahead of any summary
                return
            if not self.on:
                return
            if self.phase == "listening" and not self.talking:
                # The microphone is open but nothing has been said, as when a turn Claude started
                # itself ends while the user waits: stop listening and speak the summary.
                self._cancel()
            if self.phase != "idle":
                self.pending = event[1]  # after the summary playing or the user's turn, not over it
            else:
                self._reply(event[1])
        elif kind == "notice":
            # A permission request mid-turn. While idle the microphone may be open, so stay quiet.
            if len(event) > 2 and event[2]:  # a dialog is on screen: the same as "dialog" above
                self.busy = True
            if self.on and self.busy and self.phase == "idle":
                self._say(event[1])
        elif kind == "spoken":
            if event[1] == self.generation and self.phase == "speaking":
                self.phase = "idle"
                pending, self.pending = self.pending, None
                if self.on and pending is not None:
                    self._reply(pending)
                elif self.on and not self.busy and self.waiting:
                    self._wait()
                elif self.on and not self.busy:
                    self._listen()
        elif kind == "talking" and event[1] == self.generation and self.phase == "listening":
            self.talking = True
        elif kind == "heard" and event[1] == self.generation and self.phase == "listening":
            self.phase = "idle"
            self._heard(event[2])
        elif kind == "resume" and event[1] == self.generation and not self.busy and self._flush():
            pass  # an interrupted turn ended with a message held: it has gone in
        elif kind == "resume" and event[1] == self.generation and self.on and not self.busy and self.phase == "idle":
            self._listen()
        elif (kind == "waited" and event[1] == self.generation and self.on and self.waiting
              and not self.busy and self.phase == "idle"):
            self._listen()  # no report came: listen, so PATIENCE can turn the loop off and free the model

    def keys(self, data: bytes) -> bytes:
        """Keyboard input: returns what goes on to Claude. Control+Q toggles the loop and is kept
        back; any other key stops the speech or listening in progress and goes through.

        Two key presses end a turn that Claude Code reports nothing for, so the microphone
        reopens on its own shortly after: Escape or Control+C interrupting Claude (no Stop event
        follows), and Enter on a line that starts no turn, such as /clear (no prompt event)."""
        toggles = 0
        for key in TOGGLE_KEYS:
            toggles += data.count(key)
            data = data.replace(key, b"")
        for _ in range(toggles):  # first, so it sees what the loop was doing when pressed
            self.toggle()
        typed = REPORTS.sub(b"", data)
        if self.phase != "idle" and typed:
            self._cancel()
        if self.on and self.busy and typed in INTERRUPT_KEYS:
            self.busy = False
            self.fx.later(RESUME_SECONDS, ("resume", self.generation))
        elif self.on and not self.busy and typed.endswith(ENTER_KEYS):
            self.fx.later(RESUME_SECONDS, ("resume", self.generation))
        return data

    def toggle(self) -> None:
        """Control+Q, or the global shortcut. While the loop speaks or listens it turns the loop off.
        While the loop is on but idle, as it is after an interruption or a <speak wait> reply, it
        starts listening: a
        press that turned the loop off there would only look like nothing happened."""
        if self.on and self.phase != "idle":
            self._turn_off("Control+Q or the shortcut")
        elif self.on:
            self.fx.cue("on")
            self._listen()
        elif self.fx.load():
            self.on = True
            self.fx.claim()
            self.fx.cue("on")
            self._listen()

    def _reply(self, text: str) -> None:
        line = spoken(text)
        self.waiting = waits(text)
        if line:
            self._say(line)
        elif self.waiting:
            self._wait()
        else:
            self._listen()

    def _wait(self) -> None:
        """The agent said it will report back: the microphone stays closed until its next reply,
        Control+Q, or WAIT_LIMIT, whichever comes first."""
        self.fx.later(WAIT_LIMIT, ("waited", self.generation))

    def _say(self, line: str) -> None:
        self.generation += 1
        self.phase = "speaking"
        self.fx.say(line, self.generation)

    def _listen(self) -> None:
        self.waiting = False  # Control+Q, a key or the next reply opened it: the wait is over
        self.generation += 1
        self.phase = "listening"
        self.talking = False
        self.fx.listen(self.generation)

    def _heard(self, text: str | None) -> None:
        # A reply that came in while the user talked: spoken only if nothing was said after all.
        pending, self.pending = self.pending, None
        if text is None:  # the microphone or the model failed; the error sound has played
            self._turn_off("the microphone or the speech model failed")
            self.fx.notify("voice chat: off", "The microphone or the speech model failed; the error is in "
                           "~/.local/state/claude-voice/chat.log. Press Control+Q to try again.")
        elif not text.strip() and pending is not None:
            self._reply(pending)
        elif not text.strip() and self.busy:
            pass  # Claude is working: its reply is spoken when it comes, and the microphone reopens
        elif not text.strip():
            self._turn_off(f"no speech for {PATIENCE:.0f} seconds", paused=True)
        elif off_phrase(text):
            self._turn_off("the off phrase")
        else:
            self._deliver(text.strip())

    def _deliver(self, text: str) -> None:
        """Type what was said into Claude's prompt, but never while Claude is mid-turn: a question
        or permission dialog on screen then would take the text and drop it. A message heard
        during a turn is held and goes in when the turn ends. Either way a copy is on disk
        first and stays there until Claude Code reports that same prompt."""
        text = plain(text)
        self.fx.keep(text)
        if self.busy:
            self.held = text if self.held is None else f"{self.held} {text}"
            self.fx.notify("voice chat: message held", "The agent is working. Your message is saved and "
                           "will be sent when this turn ends.")
        else:
            self.sent = text
            self.fx.submit(text)

    def _flush(self) -> bool:
        """Send a held message once Claude is free. True when one was sent."""
        if self.held is None or self.busy:
            return False
        self.sent, self.held = self.held, None
        self.fx.submit(self.sent)
        return True

    def _cancel(self) -> None:
        if self.phase == "speaking":
            self.fx.stop_speech()
        elif self.phase == "listening":
            self.fx.stop_listening()
        self.phase = "idle"
        self.pending = None
        self.generation += 1

    def _turn_off(self, reason: str, paused: bool = False) -> None:
        self._cancel()
        self.on = False
        self.fx.note(f"loop off: {reason}")
        self.fx.unload()
        self.fx.cue("off")
        if paused:
            self.fx.notify("voice chat: paused", "Nothing was said. Press Control+Q to talk again.")


class Devices:
    """The real effects: Parakeet, the microphone, the speaker and Claude's terminal. Work that
    takes time runs on a thread and reports back through `post`."""

    def __init__(self, post: Callable[[tuple], None], force: bool, silence: float = SILENCE) -> None:
        self.post, self.force, self.silence = post, force, silence
        self.terminal: Terminal | None = None
        self.pool: ThreadPoolExecutor | None = None
        self.model: Future | None = None
        self.stopped = threading.Event()
        self.sound: subprocess.Popen | None = None  # the last on or off sound
        self.own: Path | None = None  # this session's event socket
        self.started_speaker = False  # restarted the speaker mid-session, so release it at the end
        self.closing = False
        self.stopping: threading.Thread | None = None  # the last stop sent to the speaker

    def load(self) -> bool:
        if self.model is not None:
            return True
        try:
            models.check_pressure(self.force, models.stt_model())
        except models.MemoryPressure as exc:
            listen.cue("error")
            listen.notify("voice chat: off", f"{listen.sentence(exc)} Then press Control+Q.")
            return False
        os.environ.setdefault("HF_HUB_OFFLINE", "1")
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.model = self.pool.submit(models.load_stt, models.stt_model())
        return True

    def unload(self) -> None:
        pool, self.pool, self.model = self.pool, None, None
        if pool is not None:
            # Off the main thread: a load in progress finishes first, then the buffers go.
            threading.Thread(target=lambda: (pool.shutdown(wait=True), models.release()), daemon=True).start()

    def say(self, line: str, generation: int) -> None:
        stopping = self.stopping

        def work() -> None:
            try:
                if stopping is not None:  # a stop still on its way must not cut this summary off
                    stopping.join(timeout=5)
                # A speaker that died mid-session comes back, rather than every reply loading
                # the voice model in this process; never once the session is closing.
                if not self.closing and serve.start(self.force):
                    self.started_speaker = True
                speak.run(line)
            except (Exception, SystemExit) as exc:
                log(exc)
            self.post(("spoken", generation))
        threading.Thread(target=work, daemon=True).start()

    def later(self, seconds: float, event: tuple) -> None:
        timer = threading.Timer(seconds, self.post, args=(event,))
        timer.daemon = True
        timer.start()

    def claim(self) -> None:
        threading.Thread(target=release_others, args=(self.own,), daemon=True).start()

    def stop_speech(self) -> None:
        # Off the main thread: a speaker that is slow to answer must not freeze the terminal.
        def work() -> None:
            with contextlib.suppress(Exception, SystemExit):
                speak.run(None, stop=True)
        self.stopping = threading.Thread(target=work, daemon=True)
        self.stopping.start()

    def listen(self, generation: int) -> None:
        self.stopped = stopped = threading.Event()
        model, sound = self.model, self.sound

        def work() -> None:
            text: str | None = ""
            try:
                quiet(stopped)  # never record the speaker
                if sound is not None:  # nor the on sound, which would count as speech
                    with contextlib.suppress(subprocess.TimeoutExpired):
                        sound.wait(timeout=SOUND_SECONDS)
                if stopped.is_set():
                    return
                # A click, a cough or room noise followed by a pause ends a recording with no words
                # in it. That is not the user's turn: listen on, quietly, until PATIENCE runs out.
                started = time.monotonic()
                on_open: Callable[[], Any] | None = lambda: listen.cue("start")  # noqa: E731
                on_speech = lambda: self.post(("talking", generation))  # noqa: E731
                while True:
                    left = max(0.0, PATIENCE - (time.monotonic() - started))
                    base = listen.speech_base()
                    audio = listen.record(MAX_TURN, self.silence, stop=stopped.is_set, on_open=on_open,
                                          patience=left, base=base, on_speech=on_speech)
                    if stopped.is_set():
                        return
                    self.note(listen.describe(audio, base))
                    if listen.heard(audio, base) and model is not None:
                        text = listen.transcribe_with(model.result(), audio)
                    if text.strip() or model is None or time.monotonic() - started >= PATIENCE:
                        break
                    on_open = None
                if text.strip():
                    listen.cue("stop")
            except Exception as exc:
                listen.cue("error")
                log(exc)
                text = None  # not silence: the session says what failed
            self.post(("heard", generation, text))
        threading.Thread(target=work, daemon=True).start()

    def stop_listening(self) -> None:
        self.stopped.set()

    def submit(self, text: str) -> None:
        if self.terminal is not None:
            self.terminal.submit(text)

    def keep(self, text: str) -> None:
        """Append what was said to this session's unsent file, so a message that never reaches
        Claude Code, or a session that is killed, cannot lose it."""
        with contextlib.suppress(OSError):
            fd = os.open(unsent_path(), os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "a") as out:
                out.write(text + "\n\n")

    def delivered(self, text: str) -> None:
        """Claude Code reported `text` as a prompt: take it, and only it, out of the unsent file."""
        with contextlib.suppress(OSError):
            path = unsent_path()
            blocks = [block for block in path.read_text().split("\n\n") if block]
            for start in range(len(blocks)):
                for end in range(start + 1, len(blocks) + 1):  # a held message is several, joined
                    if " ".join(blocks[start:end]) == text:
                        del blocks[start:end]
                        if not blocks:
                            path.unlink()
                            return
                        # Written beside the file and moved over it, so a failure part way
                        # through leaves the old file whole.
                        spare = path.with_name(path.name + ".tmp")
                        with contextlib.suppress(FileNotFoundError):
                            spare.unlink()
                        fd = os.open(spare, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                        with os.fdopen(fd, "w") as out:
                            out.write("".join(block + "\n\n" for block in blocks))
                        os.replace(spare, path)
                        return

    def cue(self, kind: str) -> None:
        with contextlib.suppress(OSError):
            self.sound = subprocess.Popen([listen.AFPLAY, SOUNDS[kind]],
                                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def notify(self, title: str, message: str) -> None:
        listen.notify(title, message)

    def note(self, line: str) -> None:
        """A dated line in chat.log, never anything that was said."""
        print(time.strftime("%Y-%m-%d %H:%M:%S"), line, file=sys.stderr, flush=True)


def quiet(stopped: threading.Event, wait: float = 60.0) -> None:
    """Wait while the resident speaker is playing anything, such as a reply another hook started."""
    deadline = time.monotonic() + wait
    while not stopped.is_set() and time.monotonic() < deadline and serve.request({"op": "playing"}) == "yes":
        time.sleep(0.1)


def log(exc: BaseException) -> None:
    """The error's type and stack, never its message, which could quote what was said."""
    traceback.print_tb(exc.__traceback__, file=sys.stderr)
    print(type(exc).__name__, file=sys.stderr)


def plain(text: str) -> str:
    """A transcript as it is typed: no control characters, so it can never press a key, and no
    leading /, ! or #, which Claude Code reads as a command or a mode switch even when pasted."""
    return " ".join(CONTROL.sub(" ", text).split()).lstrip("/!# ")


def paste_bytes(text: str, bracketed: bool) -> bytes:
    """The transcript as terminal input. Bracketed, when the app asked for it."""
    clean = plain(text).encode()
    return b"\x1b[200~" + clean + b"\x1b[201~" if bracketed else clean


class Terminal:
    """A program running in a pseudo-terminal that this process owns."""

    def __init__(self, argv: list[str], env: dict[str, str]) -> None:
        pid, fd = pty.fork()
        if pid == 0:  # the child: become the program, or exit as a shell would for a missing one
            try:
                os.execve(argv[0], argv, env)
            finally:
                os._exit(127)
        self.pid, self.fd = pid, fd
        self.bracketed = False
        self.eof = False

    def resize(self, source: int) -> None:
        with contextlib.suppress(OSError):
            size = fcntl.ioctl(source, termios.TIOCGWINSZ, b"\0" * 8)
            fcntl.ioctl(self.fd, termios.TIOCSWINSZ, size)

    def write(self, data: bytes) -> None:
        while data:
            data = data[os.write(self.fd, data):]

    def read(self, timeout: float | None = None) -> bytes:
        """What the program wrote, or b"" after `timeout` or once it has exited (then `eof` is set)."""
        if not select.select([self.fd], [], [], timeout)[0]:
            return b""
        try:
            data = os.read(self.fd, 65536)
        except OSError:  # EIO: the program has exited and closed its side
            data = b""
        if not data:
            self.eof = True
            return b""
        on, off = data.rfind(b"\x1b[?2004h"), data.rfind(b"\x1b[?2004l")
        if on != off:
            self.bracketed = on > off
        return data

    def submit(self, text: str) -> None:
        self.write(paste_bytes(text, self.bracketed))
        time.sleep(SUBMIT_DELAY)
        self.write(b"\r")

    def wait(self) -> int:
        _, status = os.waitpid(self.pid, 0)
        self.pid = 0
        return os.waitstatus_to_exitcode(status)

    def close(self, grace: float = 3.0) -> None:
        """End the program if it is still running. Closing this side first is the hangup a closed
        terminal sends, and it makes the program's pending writes fail rather than block, so it
        can exit; a kill follows if it is still there after `grace` seconds."""
        if self.fd >= 0:
            with contextlib.suppress(OSError):
                os.close(self.fd)
            self.fd = -1  # a second close must never hit a descriptor the number was reused for
        if self.pid:
            with contextlib.suppress(OSError):
                os.kill(self.pid, signal.SIGHUP)
            deadline = time.monotonic() + grace
            with contextlib.suppress(ChildProcessError):
                while os.waitpid(self.pid, os.WNOHANG) == (0, 0):
                    if time.monotonic() > deadline:
                        os.kill(self.pid, signal.SIGKILL)
                        os.waitpid(self.pid, 0)
                        break
                    time.sleep(0.05)
            self.pid = 0


# The hook side: Claude Code, Codex, Copilot or Antigravity runs `voice chat --hook` for each event, and it
# forwards the event to the session over a socket whose path the session put in the environment.

def event_socket_path() -> Path:
    return state.STATE / f"chat-{os.getpid()}.sock"


def unsent_path() -> Path:
    """Where this session keeps what was said until Claude Code reports the prompt."""
    return state.STATE / f"chat-{os.getpid()}.unsent.txt"


def event(payload: Any) -> tuple | None:
    """The session event for a payload, or None for one the loop ignores. A payload is either a
    contract event (docs/harness-contract.md) or a hook payload in Claude Code's format, which
    the hooks of Claude Code, Codex, Copilot and Antigravity all send through `voice chat --hook`."""
    if not isinstance(payload, dict):
        return None
    if "event" in payload:
        return contract_event(payload)
    name = payload.get("hook_event_name")
    if name == "Toggle":  # from `voice chat --toggle`, not from Claude Code
        return ("toggle",)
    if name == "Off":  # from another session whose loop came on
        return ("off",)
    if name == "UserPromptSubmit":
        prompt = payload.get("prompt")
        return ("prompt", prompt if isinstance(prompt, str) else "")
    if name == "PreToolUse":
        return ("dialog",) if payload.get("tool_name") in DIALOG_TOOLS else None
    text = payload.get("last_assistant_message" if name == "Stop" else "message")
    text = text if isinstance(text, str) else ""
    if name == "Stop":
        return ("reply", text)
    if name == "Notification":
        return ("notice", notice_text(text), payload.get("notification_type") in DIALOG_NOTICES)
    return None


def contract_event(payload: dict) -> tuple | None:
    """The session event for a contract payload: {"event": ..., "text": ...}."""
    kind, text = payload.get("event"), payload.get("text")
    text = text if isinstance(text, str) else ""
    if kind == "prompt":
        return ("prompt", text)
    if kind == "reply":
        return ("reply", text)
    if kind == "dialog":
        return ("dialog",)
    if kind == "notice":
        return ("notice", notice_text(text), payload.get("dialog") is True)
    return None


def notice_text(text: str) -> str:
    return " ".join(CONTROL.sub(" ", text).split())[:MAX_SPOKEN]


def hook() -> int:
    """`voice chat --hook`: forward one hook payload to the session. For a prompt, the session
    answers whether the loop is on, and while it is, the voice note goes to the harness with the
    message. Never blocks or fails the harness."""
    with contextlib.suppress(Exception):
        path = Path(os.environ.get("VOICE_CHAT_SOCKET", ""))
        if path.parent != state.STATE or not path.name.startswith("chat-"):
            return 0  # only a session's own socket, in the private state folder
        name = os.environ.get("VOICE_CHAT_HARNESS", harness.DEFAULT)
        payload = json.loads(sys.stdin.read(serve.MAX_REQUEST))
        if not isinstance(payload, dict):
            return 0
        payload = harness.hook_payload(name, payload)
        if payload is None:
            return 0  # an event of the harness's that the loop has no use for
        keep = ("hook_event_name", "last_assistant_message", "message", "prompt", "tool_name", "notification_type")
        message = json.dumps({k: payload[k] for k in keep if k in payload}).encode() + b"\n"
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(2)
            sock.connect(str(path))
            sock.sendall(message)
            if payload.get("hook_event_name") == "UserPromptSubmit" and serve.read_line(sock) == b"on":
                print(json.dumps(harness.prompt_note(name, INSTRUCTION)))
    return 0


def toggle_running() -> int:
    """`voice chat --toggle`: turn the loop of the newest running session off or on. For a global
    keyboard shortcut, which a terminal never passes on when it holds Command."""
    sockets = sorted(state.STATE.glob("chat-*.sock"), key=lambda p: p.stat().st_mtime, reverse=True)
    for path in sockets:  # a session that crashed leaves a socket nothing answers
        with contextlib.suppress(OSError), socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(2)
            sock.connect(str(path))
            sock.sendall(b'{"hook_event_name": "Toggle"}\n')
            return 0
    listen.cue("error")
    listen.notify("voice chat: not running", "Start voice chat in a terminal first.")
    return 1


def release_others(own: Path | None) -> None:
    """Tell every other running session to turn its loop off: two loops would both hear the user
    and both type what was said. A socket nothing answers, left by a crash, is skipped."""
    for path in state.STATE.glob("chat-*.sock"):
        if path == own:
            continue
        with contextlib.suppress(OSError), socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(2)
            sock.connect(str(path))
            sock.sendall(b'{"hook_event_name": "Off"}\n')


LEFTOVER_GRACE = 2.0  # seconds a leftover session gets to run its cleanup before it is killed


def process_listing() -> str:
    try:
        return subprocess.run(["/bin/ps", "-axo", "pid=,ppid=,uid=,tty=,command="],
                              capture_output=True, text=True, timeout=5, check=False).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def is_session(args: list[str]) -> bool:
    """Whether a command line is a `voice chat` session: `voice chat ...`, run directly or through
    its interpreter, or `python -m voice.cli chat ...`. A hook or a toggle is not a session."""
    rest = args[1:]
    while rest and rest[0].startswith("-") and rest[0] != "-m":  # interpreter options such as -I
        rest = rest[1:]
    if rest[:2] == ["-m", "voice.cli"]:
        rest = rest[2:]
    elif args and os.path.basename(args[0]) == "voice":
        rest = args[1:]
    elif rest and os.path.basename(rest[0]) == "voice":
        rest = rest[1:]
    else:
        return False
    return rest[:1] == ["chat"] and not {"--hook", "--toggle"} & set(rest)


def leftover_sessions(listing: str, me: int, uid: int) -> list[int]:
    """The user's `voice chat` sessions that outlived their terminal window: no controlling
    terminal, and adopted by launchd (parent 1). `listing` is `ps -axo pid=,ppid=,uid=,tty=,command=`."""
    found = []
    for line in listing.splitlines():
        parts = line.split(None, 4)
        if len(parts) < 5 or not parts[0].isdigit():
            continue
        pid, ppid, owner, terminal, command = parts
        if (int(pid) != me and ppid == "1" and owner == str(uid) and terminal == "??"
                and is_session(command.split())):
            found.append(int(pid))
    return found


def end_leftovers() -> None:
    """End `voice chat` sessions whose window is gone. A session with a terminal is left alone,
    and other sessions' loops are turned off by `release_others` instead. A leftover gets a
    SIGTERM, which runs its cleanup; one still there after `LEFTOVER_GRACE` is stuck in a
    cleanup that ignores signals, and is killed."""
    me, uid = os.getpid(), os.getuid()
    pids = leftover_sessions(process_listing(), me, uid)
    for pid in pids:
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGTERM)
    deadline = time.monotonic() + LEFTOVER_GRACE
    while pids and time.monotonic() < deadline:
        time.sleep(0.1)
        pids = [pid for pid in leftover_sessions(process_listing(), me, uid) if pid in pids]
    for pid in pids:  # still listed as a leftover session, so the pid was not reused
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGKILL)


def leave(code: int) -> NoReturn:
    """End the process at once, after `run` has done its own cleanup. Waiting for interpreter
    shutdown let a hung exit handler keep a session alive for days after its window closed."""
    with contextlib.suppress(Exception):
        sys.stdout.flush()
        sys.stderr.flush()
    os._exit(code)


class EventServer:
    """Accepts hook connections on a thread and posts each event. A prompt is answered with
    whether the loop is on, from `loop_on`: a line "on" or "off" for a hook payload, and a JSON
    line that also carries the instruction for a contract payload."""

    def __init__(self, path: Path, post: Callable[[tuple], None],
                 loop_on: Callable[[], bool] = lambda: False) -> None:
        self.path = path
        self.loop_on = loop_on
        state.folder()
        with contextlib.suppress(FileNotFoundError):
            path.unlink()
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        old = os.umask(0o177)
        try:
            self.sock.bind(str(path))
        finally:
            os.umask(old)
        self.sock.listen(8)
        threading.Thread(target=self._accept, args=(post,), daemon=True).start()

    def _accept(self, post: Callable[[tuple], None]) -> None:
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return  # closed
            with conn:
                conn.settimeout(2)
                with contextlib.suppress(OSError, ValueError):
                    payload = json.loads(serve.read_line(conn))
                    found = event(payload)
                    if found is not None:
                        post(found)
                    if found is not None and found[0] == "prompt":
                        conn.sendall(prompt_answer(self.loop_on(), "event" in payload))

    def close(self) -> None:
        self.sock.close()
        with contextlib.suppress(FileNotFoundError):
            self.path.unlink()


def prompt_answer(on: bool, contract: bool) -> bytes:
    """The session's answer to a prompt: whether the loop is on, and for a contract payload the
    instruction to add to the prompt while it is."""
    if not contract:
        return b"on\n" if on else b"off\n"
    return json.dumps({"on": True, "instruction": INSTRUCTION} if on else {"on": False}).encode() + b"\n"


def listen_for_events(path: Path, post: Callable[[tuple], None],
                      loop_on: Callable[[], bool] = lambda: False) -> EventServer:
    return EventServer(path, post, loop_on)


ENDING_SIGNALS = (signal.SIGHUP, signal.SIGTERM)


def ended(signum: int, _frame: Any) -> None:
    """A closed terminal window or a kill: leave through the cleanup in `run`, which ends the
    harness, removes the session's socket and releases the speaker this session started."""
    raise SystemExit(128 + signum)


PARENT_CHECK = 60.0  # seconds between checks that the shell that started the session is still there


def check_parent(parent: int) -> None:
    """Leave through the cleanup, as if hung up, once the process that started the session is
    gone, such as a shell or a wrapper like `uv run` that was killed, or a window whose hangup
    never arrived. A session in use keeps its parent, so this never ends one."""
    if os.getppid() != parent:
        raise SystemExit(128 + signal.SIGHUP)


def run(args: list[str], force: bool = False, silence: float = SILENCE, name: str = harness.DEFAULT) -> int:
    """Run the harness `name` with the spoken loop; `args` go to the harness unchanged."""
    chosen = harness.find(name)
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print(f"voice chat: run it in a terminal; it shares the terminal with {chosen.title}", file=sys.stderr)
        return 2
    program = shutil.which(chosen.program)
    if program is None:
        print(f"voice chat: {chosen.program} is not on PATH; install {chosen.title} first", file=sys.stderr)
        return 2
    models.check_pressure(force, models.stt_model())
    models.require(models.stt_model())
    models.require(models.tts_model())

    events: queue.Queue[tuple] = queue.Queue()
    wake_r, wake_w = os.pipe()

    def post(item: tuple) -> None:
        events.put(item)
        with contextlib.suppress(OSError):
            os.write(wake_w, b"e")

    path = event_socket_path()
    env = dict(os.environ, VOICE_CHAT_SOCKET=str(path), VOICE_CHAT_HARNESS=chosen.name)
    argv = harness.argv(chosen, program, args)
    stdin, stdout = sys.stdin.fileno(), sys.stdout.fileno()
    saved = termios.tcgetattr(stdin)
    resized = threading.Event()

    def on_resize(*_: Any) -> None:
        resized.set()
        with contextlib.suppress(OSError):
            os.write(wake_w, b"w")

    state.folder()  # a first run on a new machine has none yet
    end_leftovers()
    parent = os.getppid()
    log_fd = os.open(LOG, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    saved_err = os.dup(2)
    started_speaker = serve.start(force)
    fx = Devices(post, force, silence)
    fx.own = path
    server: EventServer | None = None
    # Fork before any thread starts. The agent reports events only once a prompt arrives,
    # well after the event server below is listening.
    terminal = Terminal(argv, env)
    fx.terminal = terminal
    try:
        session = Session(fx)
        server = EventServer(path, post, lambda: session.on)
        signal.signal(signal.SIGWINCH, on_resize)
        for ending in ENDING_SIGNALS:  # a closed window or a kill still runs the cleanup below
            signal.signal(ending, ended)
        os.dup2(log_fd, 2)  # errors from threads go to the log, never over Claude's screen
        tty.setraw(stdin)
        terminal.resize(stdin)
        session.start()
        while not terminal.eof:
            ready = select.select([terminal.fd, stdin, wake_r], [], [], PARENT_CHECK)[0]
            check_parent(parent)
            if terminal.fd in ready:
                data = terminal.read(0)
                while data:
                    data = data[os.write(stdout, data):]
            if stdin in ready:
                data = session.keys(os.read(stdin, 4096))
                if data:
                    terminal.write(data)
            if wake_r in ready:
                os.read(wake_r, 4096)
                if resized.is_set():
                    resized.clear()
                    terminal.resize(stdin)
                while not events.empty():
                    session.handle(events.get())
        return terminal.wait()
    finally:
        for ending in ENDING_SIGNALS:  # first: a second signal must not cut the cleanup short
            signal.signal(ending, signal.SIG_IGN)
        fx.closing = True
        with contextlib.suppress(termios.error, OSError):  # the terminal may already be gone
            termios.tcsetattr(stdin, termios.TCSAFLUSH, saved)
        signal.signal(signal.SIGWINCH, signal.SIG_DFL)
        fx.stop_listening()
        fx.unload()
        if server is not None:
            server.close()
        terminal.close()
        if started_speaker or fx.started_speaker:
            speak.run(None, release=True)
        os.dup2(saved_err, 2)
        os.close(saved_err)
        os.close(log_fd)
        for ending in ENDING_SIGNALS:
            signal.signal(ending, signal.SIG_DFL)
