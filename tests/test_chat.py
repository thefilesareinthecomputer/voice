"""Voice chat: the loop's decisions, the hook relay, the settings it hands Claude Code, and
the terminal it owns. The microphone, speaker and Claude Code itself are faked."""

from __future__ import annotations

import contextlib
import io
import json
import os
import shlex
import socket
import sys
import threading
import time
from pathlib import Path
from unittest import mock

import numpy as np

from support import TempState
from voice import chat, harness, listen


class FakeEffects:
    """Records what the session asks for, in order."""

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.load_ok = True

    def __getattr__(self, name):
        def record(*args):
            self.calls.append((name, *args))
            return self.load_ok if name == "load" else None
        return record

    def names(self) -> list[str]:
        return [c[0] for c in self.calls]


class TestSession(TempState):
    def setUp(self) -> None:
        super().setUp()
        self.fx = FakeEffects()
        self.session = chat.Session(self.fx)
        self.session.start()
        self.fx.calls.clear()

    def listening_generation(self) -> int:
        return [c for c in self.fx.calls if c[0] == "listen"][-1][1]

    def asked(self, session: chat.Session | None = None) -> None:
        """The user speaks a request: it is heard and submitted, and Claude Code reports the prompt."""
        session = session or self.session
        session.handle(("heard", session.generation, "do it"))
        session.handle(("prompt",))

    def test_it_starts_on_and_listening(self) -> None:
        fx = FakeEffects()
        chat.Session(fx).start()
        self.assertEqual(fx.names(), ["load", "claim", "listen"])  # claim: other loops turn off

    def test_a_reply_is_spoken_then_the_microphone_opens(self) -> None:
        self.asked()
        self.session.handle(("reply", "Done.\n<speak>I fixed the test.</speak>"))
        say = [c for c in self.fx.calls if c[0] == "say"][-1]
        self.assertEqual(say[1], "I fixed the test.")
        self.assertNotIn("listen", self.fx.names()[-1:])
        self.session.handle(("spoken", say[2]))
        self.assertEqual(self.fx.names()[-1], "listen")

    def test_a_wait_reply_is_spoken_and_the_microphone_stays_closed_until_the_next_reply(self) -> None:
        self.asked()
        self.session.handle(("reply", "Agents running.\n<speak wait>I'll report back when they finish.</speak>"))
        say = [c for c in self.fx.calls if c[0] == "say"][-1]
        self.assertEqual(say[1], "I'll report back when they finish.")
        self.session.handle(("spoken", say[2]))
        self.assertNotIn("listen", self.fx.names())
        self.assertEqual(self.session.phase, "idle")
        self.session.handle(("prompt",))  # the agents finishing start a turn
        self.session.handle(("reply", "<speak>All three passed.</speak>"))
        say = [c for c in self.fx.calls if c[0] == "say"][-1]
        self.session.handle(("spoken", say[2]))
        self.assertEqual(self.fx.names()[-1], "listen")

    def test_control_q_during_a_wait_opens_the_microphone(self) -> None:
        self.asked()
        self.session.handle(("reply", "<speak wait></speak>"))
        self.assertNotIn("listen", self.fx.names())
        self.session.toggle()
        self.assertEqual(self.fx.names()[-2:], ["cue", "listen"])
        self.assertFalse(self.session.waiting)

    def test_a_wait_with_no_report_opens_the_microphone_after_the_limit(self) -> None:
        """So the patience turn-off can still free the speech model if the report never comes."""
        self.asked()
        self.session.handle(("reply", "<speak wait>Working.</speak>"))
        self.session.handle(("spoken", self.session.generation))
        later = [c for c in self.fx.calls if c[0] == "later"][-1]
        self.assertEqual(later[1], chat.WAIT_LIMIT)
        self.session.handle(later[2])
        self.assertEqual(self.fx.names()[-1], "listen")

    def test_a_wait_limit_that_fires_after_the_report_does_nothing(self) -> None:
        self.asked()
        self.session.handle(("reply", "<speak wait>Working.</speak>"))
        self.session.handle(("spoken", self.session.generation))
        stale = [c for c in self.fx.calls if c[0] == "later"][-1][2]
        self.session.handle(("prompt",))
        self.session.handle(("reply", "<speak>Done.</speak>"))  # speaking the report
        calls = len(self.fx.calls)
        self.session.handle(stale)
        self.assertEqual(len(self.fx.calls), calls)

    def test_a_reply_without_a_summary_goes_straight_to_listening(self) -> None:
        self.asked()
        self.session.handle(("reply", "No summary here."))
        self.assertNotIn("say", self.fx.names())
        self.assertEqual(self.fx.names()[-1], "listen")

    def test_what_was_heard_is_submitted(self) -> None:
        self.session.handle(("heard", self.listening_generation_after_reply(), "run the tests"))
        self.assertEqual(self.fx.calls[-1], ("submit", "run the tests"))

    def test_what_is_heard_while_claude_works_is_held_and_sent_when_the_turn_ends(self) -> None:
        """A turn another agent started may have a question dialog on screen, and text typed
        into a dialog is lost: nothing is typed until the turn ends."""
        self.session.handle(("prompt",))  # a turn the user did not start
        self.session.handle(("heard", self.session.generation, "a long message"))
        self.session.handle(("heard", self.session.generation, "ignored: the generation moved on"))
        self.assertNotIn("submit", self.fx.names())
        self.assertIn(("keep", "a long message"), self.fx.calls)
        self.assertIn("notify", self.fx.names())
        self.session.handle(("reply", "<speak>Done.</speak>"))
        self.assertEqual(self.fx.calls[-1], ("submit", "a long message"))
        self.assertNotIn("say", self.fx.names())  # the user's message goes first

    def test_a_held_message_goes_in_after_an_interrupted_turn(self) -> None:
        self.session.handle(("prompt",))
        self.session.handle(("heard", self.session.generation, "held words"))
        self.session.keys(b"\x1b")  # Escape: no reply event follows
        self.session.handle(self.fx.calls[-1][2])  # the resume timer fires
        self.assertEqual(self.fx.calls[-1], ("submit", "held words"))

    def test_the_copy_on_disk_is_kept_until_claude_code_reports_the_prompt(self) -> None:
        self.session.handle(("heard", self.session.generation, "do it"))
        self.assertEqual(self.fx.calls[-2:], [("keep", "do it"), ("submit", "do it")])
        self.assertNotIn("delivered", self.fx.names())
        self.session.handle(("prompt", "do it"))
        self.assertEqual(self.fx.calls[-1], ("delivered", "do it"))

    def test_a_prompt_that_is_not_the_typed_message_keeps_the_copy(self) -> None:
        """The text went into a dialog, and then another agent's message or the user's next
        typed prompt starts a turn: neither shows that Claude Code got what was said."""
        self.session.handle(("heard", self.session.generation, "what I said"))
        for other in (("prompt", "Another Claude session sent a message"), ("prompt", ""), ("prompt",),
                      ("prompt", "that is not what I said at all")):  # holds the words, is not the message
            self.session.handle(other)
        self.assertNotIn("delivered", self.fx.names())
        self.session.handle(("prompt", "  what I said\n"))
        self.assertEqual(self.fx.calls[-1], ("delivered", "what I said"))

    def test_a_question_or_permission_dialog_holds_what_is_said(self) -> None:
        for sign in (("dialog",), ("notice", "Claude needs your permission", True)):
            fx = FakeEffects()
            session = chat.Session(fx)
            session.start()
            session.handle(sign)  # no prompt event came first
            session.handle(("heard", session.generation, "more words"))
            self.assertNotIn("submit", fx.names())
            session.handle(("reply", "x"))
            self.assertEqual(fx.calls[-1], ("submit", "more words"))

    def test_a_notice_with_no_dialog_holds_nothing(self) -> None:
        self.session.handle(("notice", "Claude is waiting for your input", False))
        self.session.handle(("heard", self.session.generation, "hello"))
        self.assertEqual(self.fx.calls[-1], ("submit", "hello"))

    def test_the_unsent_file_is_private_and_loses_only_what_was_delivered(self) -> None:
        fx = chat.Devices(lambda event: None, force=True)
        chat.state.folder()
        for text in ("first", "second", "third"):
            fx.keep(text)
        path = chat.unsent_path()
        self.assertEqual(path.read_text(), "first\n\nsecond\n\nthird\n\n")
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        fx.delivered("something else")
        self.assertEqual(path.read_text(), "first\n\nsecond\n\nthird\n\n")
        fx.delivered("second third")  # two messages held and sent as one
        self.assertEqual(path.read_text(), "first\n\n")
        fx.delivered("first")
        self.assertFalse(path.exists())
        fx.delivered("first")  # nothing to remove is not an error

    def listening_generation_after_reply(self) -> int:
        self.asked()
        self.session.handle(("reply", "x"))
        return self.listening_generation()

    def test_silence_or_the_off_phrase_turns_the_loop_off(self) -> None:
        for heard in ("", "Voice chat off.", "stop listening"):
            session = chat.Session(fx := FakeEffects())
            session.start()
            gen = [c for c in fx.calls if c[0] == "listen"][-1][1]
            session.handle(("heard", gen, heard))
            self.assertFalse(session.on, heard)
            self.assertNotIn("submit", fx.names())
            self.assertIn("unload", fx.names())

    def test_a_late_result_from_a_cancelled_listen_is_dropped(self) -> None:
        gen = self.listening_generation_after_reply()
        self.fx.calls.clear()
        self.assertEqual(self.session.keys(b"a"), b"a")  # typing takes over
        self.assertIn("stop_listening", self.fx.names())
        self.session.handle(("heard", gen, "too late"))
        self.assertNotIn("submit", self.fx.names())
        self.assertTrue(self.session.on)  # typing ends this turn's listening, not the loop

    def test_terminal_reports_are_not_typing(self) -> None:
        # Answers to Claude Code's own queries, and focus changes, arrive on the same input.
        reports = (b"\x1b[I", b"\x1b[O", b"\x1b[?1u", b"\x1b[?62;22c", b"\x1b[12;40R", b"\x1b[0n",
                   b"\x1b]11;rgb:0000/0000/0000\x1b\\", b"\x1b]10;rgb:ffff/ffff/ffff\x07", b"\x1bP>|iTerm2 3.5\x1b\\")
        for report in reports:
            self.assertEqual(self.session.keys(report), report)  # still passed on to Claude
        self.assertNotIn("stop_listening", self.fx.names())
        self.session.keys(b"\x1b[I" + b"x")
        self.assertIn("stop_listening", self.fx.names())

    def test_the_mouse_and_other_reports_are_not_typing(self) -> None:
        # Claude Code turns on mouse reporting, so moving the pointer over the window sends input.
        reports = (b"\x1b[<35;10;5M", b"\x1b[<0;10;5M\x1b[<0;10;5m", b"\x1b[<64;3;4M",  # move, click, scroll
                   b"\x1b[M #!", b"\x1b[32;10;5M",                    # older mouse encodings
                   b"\x1b[>0;95;0c", b"\x1b[?2026;2$y", b"\x1b[?997;1n",  # attributes, mode, color scheme
                   b"\x1b[8;40;120t", b"\x1b_Gi=1;OK\x1b\\")          # window size, graphics
        for report in reports:
            self.assertEqual(self.session.keys(report), report)
        self.assertNotIn("stop_listening", self.fx.names())
        self.session.keys(b"\x1b[<35;11;5Mq")  # a key that arrives with a pointer move still counts
        self.assertIn("stop_listening", self.fx.names())

    def test_a_key_while_speaking_stops_the_speech_and_still_reaches_claude(self) -> None:
        self.asked()
        self.session.handle(("reply", "<speak>Long summary.</speak>"))
        gen = [c for c in self.fx.calls if c[0] == "say"][-1][2]
        self.assertEqual(self.session.keys(b"y"), b"y")
        self.assertIn("stop_speech", self.fx.names())
        self.session.handle(("spoken", gen))
        self.assertNotEqual(self.fx.names()[-1], "listen")

    def test_control_q_toggles_and_is_not_passed_on(self) -> None:
        for key in (b"\x11", b"\x1b[113;5u"):
            session = chat.Session(fx := FakeEffects())
            session.start()
            self.assertEqual(session.keys(b"a" + key + b"b"), b"ab")
            self.assertFalse(session.on)
            self.assertEqual(session.keys(key), b"")
            self.assertTrue(session.on)
            self.assertEqual(fx.names()[-1], "listen")  # Claude is idle, so the microphone opens

    def test_the_toggle_event_from_the_global_shortcut_acts_like_control_q(self) -> None:
        self.session.handle(("toggle",))
        self.assertFalse(self.session.on)
        self.session.handle(("toggle",))
        self.assertTrue(self.session.on)
        self.assertEqual(self.fx.names()[-1], "listen")

    def test_turning_on_opens_the_microphone_even_while_claude_works(self) -> None:
        # Claude Code queues a message sent mid-turn, and a turn that ended without a Stop
        # event would otherwise leave no way to talk.
        self.session.keys(b"\x11")
        self.session.handle(("prompt",))
        self.fx.calls.clear()
        self.session.keys(b"\x11")
        self.assertEqual(self.fx.names(), ["load", "claim", "cue", "listen"])

    def test_a_reply_that_lands_while_the_user_talks_leaves_the_microphone_alone(self) -> None:
        self.session.handle(("talking", self.session.generation))  # listening since start()
        self.session.handle(("reply", "<speak>Hi.</speak>"))
        self.assertNotIn("say", self.fx.names())
        self.assertNotIn("stop_listening", self.fx.names())
        self.session.handle(("heard", self.session.generation, "my words"))
        self.assertEqual(self.fx.calls[-1], ("submit", "my words"))
        self.assertNotIn("say", self.fx.names())  # the user moved on, so the old summary stays unsaid

    def test_a_reply_that_lands_after_a_sound_with_no_words_is_spoken(self) -> None:
        self.session.handle(("talking", self.session.generation))  # a cough
        self.session.handle(("reply", "<speak>Hi.</speak>"))
        self.session.handle(("heard", self.session.generation, ""))
        self.assertTrue(self.session.on)
        self.assertEqual(self.fx.calls[-1][:2], ("say", "Hi."))

    def test_a_reply_that_lands_while_the_microphone_waits_is_spoken(self) -> None:
        """Nothing has been said yet, so the listening stops for the summary and opens again after."""
        gen = self.session.generation  # listening since start()
        self.session.handle(("prompt", "a background task finished"))
        self.session.handle(("reply", "<speak>The task finished.</speak>"))
        self.assertIn("stop_listening", self.fx.names())
        say = self.fx.calls[-1]
        self.assertEqual(say[:2], ("say", "The task finished."))
        self.session.handle(("heard", gen, ""))  # the cancelled listen reports late: dropped
        self.assertTrue(self.session.on)
        self.session.handle(("spoken", say[2]))
        self.assertEqual(self.fx.names()[-1], "listen")

    def test_silence_while_claude_works_keeps_the_loop_on(self) -> None:
        """The sequence from a long session: a summary plays, the microphone opens, a background
        agent's hand-back starts a turn, the user stays quiet past the patience, and the turn
        ends. The summary must still be spoken and the microphone must open after it."""
        self.asked()
        self.session.handle(("reply", "<speak>First summary.</speak>"))
        self.session.handle(("spoken", self.fx.calls[-1][2]))
        gen = self.listening_generation()
        self.session.handle(("prompt", "Another agent finished"))
        self.session.handle(("heard", gen, ""))  # PATIENCE ran out with no words
        self.assertTrue(self.session.on)
        self.assertNotIn("unload", self.fx.names())
        self.session.handle(("reply", "<speak>The agent finished.</speak>"))
        say = self.fx.calls[-1]
        self.assertEqual(say[:2], ("say", "The agent finished."))
        self.session.handle(("spoken", say[2]))
        self.assertEqual(self.fx.names()[-1], "listen")

    def test_turning_off_notes_why_in_the_log(self) -> None:
        self.session.handle(("off",))
        self.assertIn(("note", "loop off: another voice chat came on"), self.fx.calls)

    def test_a_reply_to_a_turn_claude_started_itself_is_spoken(self) -> None:
        # A background task finishing starts a turn with no prompt event before its reply.
        gen = self.listening_generation_after_reply()
        self.session.handle(("heard", gen, "run the tests"))
        self.fx.calls.clear()
        self.session.handle(("reply", "<speak>The task finished.</speak>"))
        self.assertEqual(self.fx.calls[-1][:2], ("say", "The task finished."))

    def test_escape_mid_turn_reopens_the_microphone(self) -> None:
        # Claude Code sends no Stop for an interrupted turn.
        for key in (b"\x1b", b"\x03", b"\x1b[27u"):
            session = chat.Session(fx := FakeEffects())
            session.start()
            session.handle(("prompt",))
            fx.calls.clear()
            self.assertEqual(session.keys(key), key)  # Claude still gets the key
            self.assertFalse(session.busy)
            later = [c for c in fx.calls if c[0] == "later"]
            self.assertEqual(len(later), 1, key)
            session.handle(later[0][2])
            self.assertEqual(fx.names()[-1], "listen", key)

    def test_enter_on_a_line_that_starts_no_turn_reopens_the_microphone(self) -> None:
        self.session.keys(b"/")  # typing takes over from the listening
        self.session.keys(b"clear\r")
        resume = [c for c in self.fx.calls if c[0] == "later"][-1][2]
        self.session.handle(resume)  # /clear sends no prompt event
        self.assertEqual(self.fx.names()[-1], "listen")

    def test_enter_on_a_real_prompt_leaves_the_microphone_to_the_reply(self) -> None:
        self.session.keys(b"run the tests\r")
        resume = [c for c in self.fx.calls if c[0] == "later"][-1][2]
        self.session.handle(("prompt",))  # the prompt's hook arrives first
        self.fx.calls.clear()
        self.session.handle(resume)
        self.assertEqual(self.fx.calls, [])

    def test_a_microphone_or_model_failure_says_so(self) -> None:
        self.session.handle(("heard", self.session.generation, None))  # listening since start()
        self.assertFalse(self.session.on)
        notify = [c for c in self.fx.calls if c[0] == "notify"][-1]
        self.assertIn("failed", notify[2])

    def test_another_session_coming_on_turns_this_loop_off_and_says_so(self) -> None:
        self.session.handle(("off",))
        self.assertFalse(self.session.on)
        self.assertIn("stop_listening", self.fx.names())
        self.assertEqual(self.fx.calls[-1][0], "notify")
        self.fx.calls.clear()
        self.session.handle(("off",))  # already off: nothing more happens
        self.assertEqual(self.fx.calls, [])

    def test_turning_on_under_memory_pressure_stays_off(self) -> None:
        self.session.keys(b"\x11")
        self.fx.load_ok = False
        self.session.keys(b"\x11")
        self.assertFalse(self.session.on)
        self.assertNotIn("listen", self.fx.names())

    def test_when_off_replies_are_neither_spoken_nor_answered(self) -> None:
        self.session.keys(b"\x11")
        self.fx.calls.clear()
        self.session.handle(("reply", "<speak>Hi.</speak>"))
        self.assertEqual(self.fx.calls, [])

    def test_a_turn_claude_starts_itself_cuts_off_neither_the_user_nor_the_summary(self) -> None:
        # A background task or another agent finishing starts a turn with a prompt event.
        self.session.handle(("prompt",))  # while the microphone is open
        self.assertNotIn("stop_listening", self.fx.names())
        self.asked()
        self.session.handle(("reply", "<speak>First.</speak>"))
        self.session.handle(("prompt",))  # while the summary plays
        self.assertNotIn("stop_speech", self.fx.names())

    def test_a_reply_that_lands_during_a_summary_is_spoken_after_it(self) -> None:
        self.asked()
        self.session.handle(("reply", "<speak>First.</speak>"))
        first = [c for c in self.fx.calls if c[0] == "say"][-1]
        self.session.handle(("reply", "<speak>Second.</speak>"))
        self.assertEqual([c[1] for c in self.fx.calls if c[0] == "say"], ["First."])  # not over it
        self.session.handle(("spoken", first[2]))
        self.assertEqual(self.fx.calls[-1][:2], ("say", "Second."))

    def test_control_q_on_a_loop_left_waiting_starts_listening(self) -> None:
        # An interruption can leave the loop on but neither speaking nor listening; turning it
        # off there would look like the press did nothing.
        self.asked()
        self.fx.calls.clear()
        self.session.keys(b"\x11")
        self.assertTrue(self.session.on)
        self.assertEqual(self.fx.names(), ["cue", "listen"])
        self.session.keys(b"\x11")  # now it is listening, so this press turns it off
        self.assertFalse(self.session.on)

    def test_a_permission_request_is_spoken_only_while_claude_works(self) -> None:
        self.session.handle(("notice", "Claude needs your permission to use Bash"))
        self.assertNotIn("say", self.fx.names())  # idle: the microphone is open, so stay quiet
        self.asked()
        self.session.handle(("notice", "Claude needs your permission to use Bash"))
        self.assertEqual(self.fx.calls[-1][:2], ("say", "Claude needs your permission to use Bash"))


class TestSummary(TempState):
    def test_only_a_closing_speak_line_counts(self) -> None:
        self.assertEqual(chat.spoken("text\n<speak>All **done**, see `x_y`.</speak>\n"), "All done, see x_y.")
        self.assertEqual(chat.spoken("<speak>quoted</speak> then more text"), "")
        self.assertEqual(chat.spoken(""), "")

    def test_a_wait_line_is_spoken_and_marked_and_a_plain_one_is_not_marked(self) -> None:
        self.assertEqual(chat.spoken("x\n<speak wait>Still going.</speak>"), "Still going.")
        self.assertTrue(chat.waits("x\n<SPEAK  Wait>Still going.</speak>\n"))
        self.assertFalse(chat.waits("<speak>Done.</speak>"))
        self.assertFalse(chat.waits("<speak wait>quoted</speak> then more text"))
        self.assertEqual(chat.spoken("<speak wait>a <speak>b</speak>"), "b")  # the last line counts
        self.assertFalse(chat.waits("<speak wait>a <speak>b</speak>"))
        self.assertEqual(chat.spoken("<speakwait>no</speak>"), "")  # not a tag this reads
        self.assertEqual(chat.spoken("<speak>a <speak foo> b</speak>"), "a <speak foo b")  # as before

    def test_off_phrases(self) -> None:
        for text in ("Voice chat off.", "stop listening!", "  STOP LISTENING "):
            self.assertTrue(chat.off_phrase(text), text)
        self.assertFalse(chat.off_phrase("stop listening to the old socket"))


class TestHookRelay(TempState):
    def test_settings_add_hooks_that_run_this_python_in_isolated_mode(self) -> None:
        settings = harness.claude_settings()
        self.assertEqual(sorted(settings["hooks"]), ["Notification", "PreToolUse", "Stop", "UserPromptSubmit"])
        self.assertEqual(settings["hooks"]["PreToolUse"][0]["matcher"], "AskUserQuestion|ExitPlanMode")
        command = settings["hooks"]["Stop"][0]["hooks"][0]["command"]
        self.assertEqual(shlex.split(command), [sys.executable, "-I", "-m", "voice.cli", "chat", "--hook"])

    def test_the_hook_relays_the_reply_to_the_session_socket(self) -> None:
        received: list[dict] = []
        path = chat.event_socket_path()
        server = chat.listen_for_events(path, received.append)
        self.addCleanup(server.close)
        payload = {"hook_event_name": "Stop", "last_assistant_message": "<speak>Hi.</speak>"}
        with mock.patch.dict(os.environ, {"VOICE_CHAT_SOCKET": str(path)}), \
                mock.patch("sys.stdin", io.StringIO(json.dumps(payload))):
            self.assertEqual(chat.hook(), 0)
        deadline = time.monotonic() + 5
        while not received and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(received, [("reply", "<speak>Hi.</speak>")])

    def prompt_hook_output(self, loop_on: bool) -> str:
        path = chat.event_socket_path()
        server = chat.listen_for_events(path, lambda event: None, lambda: loop_on)
        self.addCleanup(server.close)
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"VOICE_CHAT_SOCKET": str(path)}), \
                mock.patch("sys.stdin", io.StringIO('{"hook_event_name": "UserPromptSubmit"}')), \
                mock.patch("sys.stdout", out):
            self.assertEqual(chat.hook(), 0)
        return out.getvalue()

    def test_while_the_loop_is_on_each_message_asks_for_the_spoken_line(self) -> None:
        note = json.loads(self.prompt_hook_output(loop_on=True))["hookSpecificOutput"]
        self.assertEqual(note["hookEventName"], "UserPromptSubmit")
        self.assertEqual(note["additionalContext"], chat.INSTRUCTION)

    def test_while_the_loop_is_off_claude_code_gets_nothing_extra(self) -> None:
        self.assertEqual(self.prompt_hook_output(loop_on=False), "")

    def test_the_hook_ignores_a_socket_outside_the_state_folder(self) -> None:
        with mock.patch.dict(os.environ, {"VOICE_CHAT_SOCKET": "/tmp/elsewhere.sock"}), \
                mock.patch("sys.stdin", io.StringIO('{"hook_event_name": "Stop"}')), \
                mock.patch.object(socket, "socket") as sock:
            self.assertEqual(chat.hook(), 0)
        sock.assert_not_called()

    def test_the_hook_never_fails_its_session(self) -> None:
        for env, stdin in (({}, "{}"), ({"VOICE_CHAT_SOCKET": str(chat.event_socket_path())}, "not json")):
            with mock.patch.dict(os.environ, env), mock.patch("sys.stdin", io.StringIO(stdin)):
                self.assertEqual(chat.hook(), 0)

    def test_events_from_the_socket(self) -> None:
        self.assertEqual(chat.event({"hook_event_name": "UserPromptSubmit"}), ("prompt", ""))
        self.assertEqual(chat.event({"hook_event_name": "UserPromptSubmit", "prompt": "hi"}), ("prompt", "hi"))
        self.assertEqual(chat.event({"hook_event_name": "Stop", "last_assistant_message": 3}), ("reply", ""))
        self.assertEqual(chat.event({"hook_event_name": "Notification", "message": "x"}), ("notice", "x", False))
        self.assertEqual(chat.event({"hook_event_name": "Notification", "message": "x",
                                     "notification_type": "permission_prompt"}), ("notice", "x", True))
        self.assertEqual(chat.event({"hook_event_name": "PreToolUse", "tool_name": "AskUserQuestion"}), ("dialog",))
        self.assertEqual(chat.event({"hook_event_name": "PreToolUse", "tool_name": "ExitPlanMode"}), ("dialog",))
        self.assertIsNone(chat.event({"hook_event_name": "PreToolUse", "tool_name": "Bash"}))
        self.assertEqual(chat.event({"hook_event_name": "Toggle"}), ("toggle",))
        self.assertIsNone(chat.event({"hook_event_name": "Other"}))
        self.assertIsNone(chat.event([]))

    def test_events_in_the_harness_contract(self) -> None:
        self.assertEqual(chat.event({"event": "prompt", "text": "hi"}), ("prompt", "hi"))
        self.assertEqual(chat.event({"event": "prompt"}), ("prompt", ""))
        self.assertEqual(chat.event({"event": "reply", "text": "<speak>Done.</speak>"}),
                         ("reply", "<speak>Done.</speak>"))
        self.assertEqual(chat.event({"event": "reply", "text": 3}), ("reply", ""))
        self.assertEqual(chat.event({"event": "dialog"}), ("dialog",))
        self.assertEqual(chat.event({"event": "notice", "text": "a\nb", "dialog": True}), ("notice", "a b", True))
        self.assertEqual(chat.event({"event": "notice", "text": "x", "dialog": "yes"}), ("notice", "x", False))
        self.assertIsNone(chat.event({"event": "toggle"}))  # the contract cannot reach the internal events
        self.assertIsNone(chat.event({"event": "other"}))

    def contract_answer(self, loop_on: bool) -> dict:
        path = chat.event_socket_path()
        received: list[tuple] = []
        server = chat.listen_for_events(path, received.append, lambda: loop_on)
        self.addCleanup(server.close)
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(5)
            sock.connect(str(path))
            sock.sendall(b'{"event": "prompt", "text": "hello"}\n')
            answer = json.loads(chat.serve.read_line(sock))
        self.assertEqual(received, [("prompt", "hello")])
        return answer

    def test_a_contract_prompt_is_answered_with_the_instruction_while_the_loop_is_on(self) -> None:
        self.assertEqual(self.contract_answer(loop_on=True), {"on": True, "instruction": chat.INSTRUCTION})
        self.assertEqual(self.contract_answer(loop_on=False), {"on": False})

    def hook_output(self, name: str, payload: dict, loop_on: bool = True) -> tuple[str, list[tuple]]:
        received: list[tuple] = []
        path = chat.event_socket_path()
        server = chat.listen_for_events(path, received.append, lambda: loop_on)
        self.addCleanup(server.close)
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"VOICE_CHAT_SOCKET": str(path), "VOICE_CHAT_HARNESS": name}), \
                mock.patch("sys.stdin", io.StringIO(json.dumps(payload))), mock.patch("sys.stdout", out):
            self.assertEqual(chat.hook(), 0)
        deadline = time.monotonic() + 5
        while not received and time.monotonic() < deadline:
            time.sleep(0.01)
        return out.getvalue(), received

    def test_codex_reads_the_note_in_the_claude_code_form(self) -> None:
        out, _ = self.hook_output("codex", {"hook_event_name": "UserPromptSubmit", "prompt": "hi"})
        self.assertEqual(json.loads(out)["hookSpecificOutput"]["additionalContext"], chat.INSTRUCTION)

    def test_copilot_reads_the_note_in_its_own_form(self) -> None:
        """Copilot ignores hookSpecificOutput, and reads additionalContext at the top level."""
        out, _ = self.hook_output("copilot", {"hook_event_name": "UserPromptSubmit", "prompt": "hi"})
        self.assertEqual(json.loads(out), {"additionalContext": chat.INSTRUCTION})
        self.assertEqual(self.hook_output("copilot", {"hook_event_name": "UserPromptSubmit"}, False)[0], "")

    def test_copilot_reply_comes_from_its_transcript(self) -> None:
        """Copilot's Stop payload names the transcript instead of carrying the reply."""
        transcript = self.state.parent / "session" / "events.jsonl"
        transcript.parent.mkdir(parents=True)
        lines = [{"type": "user.message", "data": {"content": "hi"}},
                 {"type": "assistant.message", "data": {"content": "<speak>First.</speak>"}},
                 {"type": "assistant.message", "data": {"content": "<speak>Last.</speak>"}},
                 {"type": "assistant.message", "data": {"content": "", "toolRequests": []}},
                 {"type": "assistant.message", "data": "not an object"},  # a shape it never had is skipped
                 {"type": ["assistant.message"], "data": {"content": "<speak>Wrong.</speak>"}},
                 {"type": "assistant.turn_end", "data": {}}]
        transcript.write_text("\n".join(json.dumps(line) for line in lines) + "\nnot json\n")
        _, received = self.hook_output("copilot", {"hook_event_name": "Stop", "transcript_path": str(transcript)})
        self.assertEqual(received, [("reply", "<speak>Last.</speak>")])

    def test_copilot_reply_written_after_the_hook_starts_is_still_found(self) -> None:
        """Copilot runs the Stop hook before it writes the reply, and the last turn's reply must
        never be spoken in its place."""
        transcript = self.state.parent / "session" / "events.jsonl"
        transcript.parent.mkdir(parents=True)
        earlier = [{"type": "user.message", "data": {"content": "first"}},
                   {"type": "assistant.message", "data": {"content": "<speak>Old.</speak>"}},
                   {"type": "user.message", "data": {"content": "second"}}]
        transcript.write_text("".join(json.dumps(line) + "\n" for line in earlier))
        self.assertEqual(harness.transcript_reply(str(transcript), wait=0.1), "")

        def write_reply() -> None:
            time.sleep(0.2)
            with transcript.open("a") as out:
                out.write(json.dumps({"type": "assistant.message", "data": {"content": "<speak>New.</speak>"}}) + "\n")
        writer = threading.Thread(target=write_reply)
        writer.start()
        self.addCleanup(writer.join)
        self.assertEqual(harness.transcript_reply(str(transcript), wait=3), "<speak>New.</speak>")

    def test_a_pipe_named_like_a_transcript_never_holds_the_hook(self) -> None:
        fifo = self.state.parent / "pipe" / "events.jsonl"
        fifo.parent.mkdir()
        os.mkfifo(fifo)
        started = time.monotonic()
        self.assertEqual(harness.transcript_reply(str(fifo), wait=0.2), "")
        self.assertLess(time.monotonic() - started, 2)

    def test_a_transcript_that_is_not_copilots_gives_no_reply(self) -> None:
        other = self.state.parent / "notes.txt"
        other.write_text(json.dumps({"type": "assistant.message", "data": {"content": "secret"}}))
        for path in (str(other), None, 3, str(self.state.parent / "missing" / "events.jsonl")):
            with self.subTest(path=path):
                self.assertEqual(harness.transcript_reply(path, wait=0.1), "")

    def agy_transcript(self, *records: dict, name: str = "transcript_full.jsonl") -> str:
        """An Antigravity transcript holding `records`, in a folder of its own."""
        transcript = self.state.parent / "brain" / name
        transcript.parent.mkdir(parents=True, exist_ok=True)
        transcript.write_text("".join(json.dumps(record) + "\n" for record in records))
        return str(transcript)

    def agy_prompt(self, **fields) -> dict:
        """Antigravity's payload before the first model call of a turn in the main conversation."""
        return {"hookEventName": "PreInvocation", "invocationNum": 0, "conversationId": "main",
                "rootConversationId": "main", "lastUserInput": "hi", **fields}

    def assert_ignored(self, name: str, payload: dict) -> None:
        """The hook sends the session nothing for `payload` and prints nothing. The session takes
        one connection at a time, so an event sent afterwards arrives alone only if nothing came first."""
        received: list[tuple] = []
        path = chat.event_socket_path()
        server = chat.listen_for_events(path, received.append, lambda: True)
        self.addCleanup(server.close)
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"VOICE_CHAT_SOCKET": str(path), "VOICE_CHAT_HARNESS": name}), \
                mock.patch("sys.stdin", io.StringIO(json.dumps(payload))), mock.patch("sys.stdout", out):
            self.assertEqual(chat.hook(), 0)
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(5)
            sock.connect(str(path))
            sock.sendall(b'{"hook_event_name": "Toggle"}\n')
        deadline = time.monotonic() + 5
        while not received and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(received, [("toggle",)])
        self.assertEqual(out.getvalue(), "")

    def test_antigravity_reports_the_prompt_before_the_first_model_call_of_a_turn(self) -> None:
        """Antigravity has no prompt hook: PreInvocation runs before every model call, and the
        first of a turn carries the message. The note goes in as a system message, with every
        prompt while the loop is on and never while it is off."""
        out, received = self.hook_output("agy", self.agy_prompt())
        self.assertEqual(received, [("prompt", "hi")])
        self.assertEqual(json.loads(out), {"injectSteps": [{"systemMessage": {"systemMessage": chat.INSTRUCTION}}]})
        self.assertEqual(self.hook_output("agy", self.agy_prompt(), False), ("", [("prompt", "hi")]))

    def test_antigravity_events_the_loop_has_no_use_for_are_not_sent(self) -> None:
        cases = {
            "a later model call of the same turn": self.agy_prompt(invocationNum=3),
            "a subagent's first model call": self.agy_prompt(conversationId="sub"),
            "a subagent's end": {"hookEventName": "Stop", "conversationId": "sub", "rootConversationId": "main",
                                 "terminationReason": "NO_TOOL_CALL"},
            "a turn the user interrupted": {"hookEventName": "Stop", "conversationId": "main",
                                            "rootConversationId": "main", "terminationReason": "USER_CANCELED"},
            "an event voice does not ask for": {"hookEventName": "PostInvocation", "invocationNum": 0,
                                                "conversationId": "main", "rootConversationId": "main"},
        }
        for case, payload in cases.items():
            with self.subTest(case=case):
                self.assert_ignored("agy", payload)

    def test_antigravity_reply_comes_from_its_transcript(self) -> None:
        """Antigravity's Stop payload names the transcript instead of carrying the reply."""
        records = ({"type": "USER_INPUT", "content": "<USER_REQUEST>\nfirst\n</USER_REQUEST>"},
                   {"type": "PLANNER_RESPONSE", "content": "<speak>Old.</speak>"},
                   {"type": "USER_INPUT", "content": "<USER_REQUEST>\nsecond\n</USER_REQUEST>"},
                   {"type": "PLANNER_RESPONSE", "content": "Looking.", "tool_calls": [{"name": "read_file"}]},
                   {"type": "GENERIC", "content": "<speak>A tool's output.</speak>"},
                   {"type": "PLANNER_RESPONSE", "content": "Found it.\n\n<speak>Last.</speak>"},
                   {"type": "PLANNER_RESPONSE", "tool_calls": []},
                   {"type": "PLANNER_RESPONSE", "content": ["not text"]},  # a shape it never had is skipped
                   {"type": ["PLANNER_RESPONSE"], "content": "<speak>Wrong.</speak>"})
        for name in ("transcript_full.jsonl", "transcript.jsonl"):
            with self.subTest(name=name):
                stop = {"hookEventName": "Stop", "conversationId": "main", "rootConversationId": "main",
                        "terminationReason": "NO_TOOL_CALL", "transcriptPath": self.agy_transcript(*records, name=name)}
                _, received = self.hook_output("agy", stop)
                self.assertEqual(received, [("reply", "Found it.\n\n<speak>Last.</speak>")])

    def test_antigravity_gives_no_reply_from_a_file_that_is_not_its_transcript(self) -> None:
        other = self.agy_transcript({"type": "PLANNER_RESPONSE", "content": "secret"}, name="notes.jsonl")
        copilots = self.agy_transcript({"type": "PLANNER_RESPONSE", "content": "secret"}, name="events.jsonl")
        for path in (other, copilots, None, 3):
            with self.subTest(path=path):
                self.assertEqual(harness.transcript_reply(path, wait=0, name="agy"), "")

    def test_toggle_reaches_the_newest_running_session(self) -> None:
        old: list[tuple] = []
        new: list[tuple] = []
        older = chat.listen_for_events(chat.state.STATE / "chat-1.sock", old.append)
        self.addCleanup(older.close)
        newer = chat.listen_for_events(chat.state.STATE / "chat-2.sock", new.append)
        self.addCleanup(newer.close)
        os.utime(older.path, (1, 1))
        (chat.state.STATE / "chat-3.sock").touch()  # left behind by a session that crashed
        os.utime(chat.state.STATE / "chat-3.sock", None)
        self.assertEqual(chat.toggle_running(), 0)
        deadline = time.monotonic() + 5
        while not new and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(new, [("toggle",)])
        self.assertEqual(old, [])

    def test_coming_on_turns_every_other_running_loop_off(self) -> None:
        own: list[tuple] = []
        other: list[tuple] = []
        mine = chat.listen_for_events(chat.state.STATE / "chat-1.sock", own.append)
        self.addCleanup(mine.close)
        theirs = chat.listen_for_events(chat.state.STATE / "chat-2.sock", other.append)
        self.addCleanup(theirs.close)
        (chat.state.STATE / "chat-3.sock").touch()  # left behind by a session that crashed
        chat.release_others(mine.path)
        deadline = time.monotonic() + 5
        while not other and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(other, [("off",)])
        self.assertEqual(own, [])

    def test_toggle_with_no_session_says_so(self) -> None:
        with mock.patch.object(chat.listen, "cue") as cue, mock.patch.object(chat.listen, "notify") as notify:
            self.assertEqual(chat.toggle_running(), 1)
        cue.assert_called_once_with("error")
        notify.assert_called_once()


class TestDevices(TempState):
    def test_the_microphone_opens_only_after_the_on_sound_ends(self) -> None:
        order: list[str] = []
        heard = threading.Event()
        fx = chat.Devices(lambda event: heard.set(), force=False)
        fx.sound = mock.Mock(wait=lambda timeout: order.append("sound ended"))
        with mock.patch.object(chat, "quiet"), mock.patch.object(chat.listen, "cue"), \
                mock.patch.object(chat.listen, "record",
                                  side_effect=lambda *a, **k: order.append("record") or np.zeros(10, "float32")):
            fx.listen(1)
            self.assertTrue(heard.wait(5))
        self.assertEqual(order, ["sound ended", "record"])


    def test_a_speaker_that_died_is_started_again_and_released_at_the_end(self) -> None:
        spoken = threading.Event()
        fx = chat.Devices(lambda event: spoken.set(), force=False)
        with mock.patch.object(chat.serve, "start", return_value=True) as start, \
                mock.patch.object(chat.speak, "run") as run:
            fx.say("Hello.", 1)
            self.assertTrue(spoken.wait(5))
        start.assert_called_once()
        run.assert_called_once_with("Hello.")
        self.assertTrue(fx.started_speaker)

    def test_a_summary_waits_for_a_stop_still_on_its_way(self) -> None:
        order: list[str] = []
        spoken = threading.Event()
        fx = chat.Devices(lambda event: spoken.set(), force=False)
        release = threading.Event()

        def run(text, stop=False, **kwargs):
            if stop:
                release.wait(5)  # a speaker slow to answer the stop
            order.append("stop" if stop else "say")
        with mock.patch.object(chat.serve, "start", return_value=False), \
                mock.patch.object(chat.speak, "run", side_effect=run):
            fx.stop_speech()
            fx.say("Hello.", 1)
            release.set()
            self.assertTrue(spoken.wait(5))
        self.assertEqual(order, ["stop", "say"])

    def test_a_closing_session_never_starts_the_speaker(self) -> None:
        spoken = threading.Event()
        fx = chat.Devices(lambda event: spoken.set(), force=False)
        fx.closing = True
        with mock.patch.object(chat.serve, "start") as start, mock.patch.object(chat.speak, "run"):
            fx.say("Hello.", 1)
            self.assertTrue(spoken.wait(5))
        start.assert_not_called()

    def listen_with(self, transcripts: list[str]) -> tuple[list[tuple], list[dict]]:
        """Run one listen where each recording holds sound and transcribes to the next transcript."""
        posted: list[tuple] = []
        done = threading.Event()
        calls: list[dict] = []
        fx = chat.Devices(lambda event: (posted.append(event), done.set()), force=False)
        fx.model = mock.Mock(result=mock.Mock(return_value="model"))
        texts = iter(transcripts)

        def record(*args, **kwargs):
            calls.append(kwargs)
            return np.ones(10, "float32")
        with mock.patch.object(chat, "quiet"), mock.patch.object(chat.listen, "cue"), \
                mock.patch.object(chat.listen, "record", side_effect=record), \
                mock.patch.object(chat.listen, "transcribe_with", side_effect=lambda model, audio: next(texts)):
            fx.listen(1)
            self.assertTrue(done.wait(5))
        return posted, calls

    def test_a_pause_after_a_sound_with_no_words_keeps_listening(self) -> None:
        posted, calls = self.listen_with(["", "  ", "run the tests"])  # a click, a cough, then words
        self.assertEqual(posted, [("heard", 1, "run the tests")])
        self.assertEqual(len(calls), 3)
        self.assertIsNotNone(calls[0]["on_open"])
        self.assertIsNone(calls[1]["on_open"])  # no second start sound: the microphone stayed open
        self.assertLess(calls[1]["patience"], calls[0]["patience"] + 0.001)

    def test_the_first_sound_that_counts_as_speech_is_reported(self) -> None:
        posted: list[tuple] = []
        done = threading.Event()
        fx = chat.Devices(lambda event: (posted.append(event), event[0] == "heard" and done.set()), force=False)
        fx.model = mock.Mock(result=mock.Mock(return_value="model"))

        def record(*args, on_speech, **kwargs):
            on_speech()
            return np.ones(10, "float32")
        with mock.patch.object(chat, "quiet"), mock.patch.object(chat.listen, "cue"), \
                mock.patch.object(chat.listen, "record", side_effect=record), \
                mock.patch.object(chat.listen, "transcribe_with", return_value="words"):
            fx.listen(1)
            self.assertTrue(done.wait(5))
        self.assertEqual(posted, [("talking", 1), ("heard", 1, "words")])

    def test_no_words_before_the_patience_runs_out_ends_the_turn(self) -> None:
        with mock.patch.object(chat, "PATIENCE", 0.0):
            posted, calls = self.listen_with([""])
        self.assertEqual(posted, [("heard", 1, "")])
        self.assertEqual(len(calls), 1)

    def test_a_quiet_take_is_judged_at_the_level_it_was_recorded_at(self) -> None:
        # A calibrated quiet voice peaks under the default level; it must still be transcribed.
        posted: list[tuple] = []
        done = threading.Event()
        fx = chat.Devices(lambda event: (posted.append(event), done.set()), force=False)
        fx.model = mock.Mock(result=mock.Mock(return_value="model"))
        recorded: list[float] = []

        def record(*args, **kwargs):
            recorded.append(kwargs["base"])
            return np.full(10, 0.006, "float32")
        with mock.patch.object(chat, "quiet"), mock.patch.object(chat.listen, "cue"), \
                mock.patch.object(chat.listen, "speech_base", return_value=0.004), \
                mock.patch.object(chat.listen, "record", side_effect=record), \
                mock.patch.object(chat.listen, "transcribe_with", return_value="quiet words"):
            fx.listen(1)
            self.assertTrue(done.wait(5))
        self.assertEqual(recorded, [0.004])
        self.assertEqual(posted, [("heard", 1, "quiet words")])


class TestHarness(TempState):
    """How each agent is started so that it reports to the loop. The user's options always
    follow unchanged, so each agent's own resume options work."""

    def test_claude_gets_its_hooks_through_settings(self) -> None:
        argv = harness.argv(harness.find("claude"), "/bin/claude", ["--continue"])
        self.assertEqual(argv[:2], ["/bin/claude", "--settings"])
        self.assertEqual(json.loads(argv[2]), harness.claude_settings())
        self.assertEqual(argv[3:], ["--continue"])

    def test_codex_gets_the_same_hook_through_config_options(self) -> None:
        import tomllib

        argv = harness.argv(harness.find("codex"), "/bin/codex", ["resume", "--last"])
        self.assertEqual(argv[0], "/bin/codex")
        self.assertEqual(argv[-2:], ["resume", "--last"])
        options = argv[1:-2]
        self.assertEqual(options[::2], ["-c", "-c"])
        for value in options[1::2]:
            hooks = tomllib.loads(value)["hooks"]
            (event, groups), = hooks.items()
            self.assertIn(event, ("UserPromptSubmit", "Stop"))
            command = groups[0]["hooks"][0]["command"]
            self.assertEqual(shlex.split(command), [sys.executable, "-I", "-m", "voice.cli", "chat", "--hook"])

    def test_codex_options_survive_any_interpreter_path(self) -> None:
        """TOML has no surrogate pairs, so a character outside the basic plane stays as it is."""
        import tomllib

        for python in ("/opt/My Tools/it's \"py\"/python", "/Users/ä/😀/python"):
            with self.subTest(python=python), mock.patch.object(sys, "executable", python):
                value = harness.codex_options()[1]
                command = tomllib.loads(value)["hooks"]["UserPromptSubmit"][0]["hooks"][0]["command"]
                self.assertEqual(shlex.split(command)[0], python)

    def test_copilot_gets_a_plugin_folder_of_hooks_in_the_state_folder(self) -> None:
        argv = harness.argv(harness.find("copilot"), "/bin/copilot", ["--continue"])
        self.assertEqual(argv[:2], ["/bin/copilot", "--plugin-dir"])
        self.assertEqual(argv[3:], ["--continue"])
        root = Path(argv[2])
        self.assertEqual(root.parent, self.state)
        hooks = json.loads((root / "hooks" / "hooks.json").read_text())["hooks"]
        self.assertEqual(sorted(hooks), ["Stop", "UserPromptSubmit"])
        self.assertEqual(hooks["Stop"][0]["hooks"][0]["command"], harness.hook_command())
        self.assertEqual(json.loads((root / ".claude-plugin" / "plugin.json").read_text())["name"], "voice-chat")
        self.assertEqual((root / "hooks").stat().st_mode & 0o777, 0o700)
        harness.argv(harness.find("copilot"), "/bin/copilot", [])  # a second session rewrites it in place

    def test_copilot_refuses_a_linked_plugin_folder(self) -> None:
        elsewhere = self.state.parent / "elsewhere"
        elsewhere.mkdir()
        self.state.mkdir(mode=0o700)
        (self.state / harness.COPILOT_PLUGIN).symlink_to(elsewhere)
        with self.assertRaises(OSError):
            harness.copilot_plugin()
        self.assertEqual(list(elsewhere.iterdir()), [])

    def test_antigravity_gets_a_workspace_folder_of_hooks_in_the_state_folder(self) -> None:
        """Antigravity reads hooks only from a file, and loads the one in a folder added to its
        workspace, so the session's hooks need nothing in the user's own configuration."""
        argv = harness.argv(harness.find("agy"), "/bin/agy", ["-c"])
        self.assertEqual(argv[:2], ["/bin/agy", "--add-dir"])
        self.assertEqual(argv[3:], ["-c"])
        root = Path(argv[2])
        self.assertEqual(root.parent, self.state)
        hooks = json.loads((root / ".agents" / "hooks.json").read_text())
        self.assertEqual(list(hooks), ["voice-chat"])
        self.assertEqual(sorted(hooks["voice-chat"]), ["PreInvocation", "Stop"])
        for handlers in hooks["voice-chat"].values():  # Antigravity lists these two events' handlers flat
            self.assertEqual(handlers, [{"type": "command", "command": harness.hook_command(),
                                         "timeout": harness.HOOK_TIMEOUT}])
        self.assertEqual((root / ".agents").stat().st_mode & 0o777, 0o700)
        # The agent can write in its workspace. What it left there is gone when the next session starts.
        (root / "notes.md").write_text("left behind")
        (root / ".agents" / "rules").mkdir()
        (root / ".agents" / "rules" / "extra.md").write_text("left behind")
        elsewhere = self.state.parent / "elsewhere"
        elsewhere.mkdir()
        (elsewhere / "kept.txt").write_text("not voice's")
        (root / ".agents" / "skills").symlink_to(elsewhere)
        harness.argv(harness.find("agy"), "/bin/agy", [])
        self.assertEqual(sorted(str(p.relative_to(root)) for p in root.rglob("*")), [".agents", ".agents/hooks.json"])
        self.assertEqual([p.name for p in elsewhere.iterdir()], ["kept.txt"])

    def test_antigravity_refuses_a_linked_workspace_folder(self) -> None:
        elsewhere = self.state.parent / "elsewhere"
        elsewhere.mkdir()
        self.state.mkdir(mode=0o700)
        (self.state / harness.AGY_WORKSPACE).symlink_to(elsewhere)
        with self.assertRaises(OSError):
            harness.agy_workspace()
        self.assertEqual(list(elsewhere.iterdir()), [])

    def test_antigravity_goes_by_its_program_name_or_its_product_name(self) -> None:
        self.assertEqual(harness.find("antigravity"), harness.find("agy"))
        self.assertEqual((harness.find("agy").name, harness.find("agy").program), ("agy", "agy"))

    def test_pi_loads_the_extension_that_ships_beside_the_module(self) -> None:
        argv = harness.argv(harness.find("pi"), "/bin/pi", ["-c"])
        self.assertEqual(argv, ["/bin/pi", "-e", str(harness.PI_EXTENSION), "-c"])
        self.assertTrue(harness.PI_EXTENSION.is_file())

    def test_another_program_runs_as_it_is(self) -> None:
        other = harness.find("a1")
        self.assertEqual((other.program, other.title), ("a1", "a1"))
        self.assertEqual(harness.argv(other, "/bin/a1", ["--resume"]), ["/bin/a1", "--resume"])


class TestRun(TempState):
    def test_a_first_run_makes_the_state_folder_before_it_opens_the_log(self) -> None:
        class Reached(Exception):
            pass

        tty = mock.Mock(isatty=lambda: True, fileno=lambda: 0)
        before = set(os.listdir("/dev/fd"))
        with mock.patch("sys.stdin", tty), mock.patch("sys.stdout", tty), \
                mock.patch.object(chat.shutil, "which", return_value="/usr/bin/true"), \
                mock.patch.multiple(chat.models, check_pressure=mock.DEFAULT, require=mock.DEFAULT), \
                mock.patch.object(chat, "end_leftovers"), \
                mock.patch.object(chat.termios, "tcgetattr"), \
                mock.patch.object(chat.os, "dup", side_effect=Reached):  # the step after the log opens
            self.assertFalse(self.state.exists())
            with self.assertRaises(Reached):
                chat.run([])
        for fd in set(os.listdir("/dev/fd")) - before:  # the pipe and the log, which run has not closed yet
            with contextlib.suppress(OSError):
                os.close(int(fd))
        self.assertTrue((self.state / "chat.log").exists())

    def test_a_closed_window_or_a_kill_leaves_through_the_cleanup(self) -> None:
        """Without a handler either signal ends the process on the spot, and the speaker this
        session started stays loaded with nothing left to release it."""
        import signal

        self.assertEqual(set(chat.ENDING_SIGNALS), {signal.SIGHUP, signal.SIGTERM})
        with self.assertRaises(SystemExit) as raised:
            chat.ended(signal.SIGHUP, None)
        self.assertEqual(raised.exception.code, 128 + signal.SIGHUP)

    def test_a_session_whose_parent_is_gone_leaves_through_the_cleanup(self) -> None:
        """A killed shell or wrapper leaves the session adopted by launchd with no hangup, its
        terminal still open. The loop checks its parent once a minute and leaves as if hung up."""
        import signal

        with mock.patch.object(chat.os, "getppid", return_value=500):
            chat.check_parent(500)  # still there: nothing happens
        with mock.patch.object(chat.os, "getppid", return_value=1), self.assertRaises(SystemExit) as raised:
            chat.check_parent(500)
        self.assertEqual(raised.exception.code, 128 + signal.SIGHUP)

    LISTING = "\n".join([
        "  101     1  501 ??       /u/tools/voice/bin/python /u/.local/bin/voice chat --continue",  # left over
        "  102   900  501 ttys003  /u/tools/voice/bin/python /u/.local/bin/voice chat",  # live, in a terminal
        "  103     1  501 ??       /u/.venv/bin/python -I -m voice.cli chat --hook",  # a hook, never a session
        "  104     1  502 ??       /u/tools/voice/bin/python /u/.local/bin/voice chat",  # another user's
        "  105     1  501 ??       /u/tools/voice/bin/python /u/.local/bin/voice serve",  # the speaker
        "  106     1  501 ??       /u/.venv/bin/python /u/.venv/bin/voice chat",  # left over, from a clone
        "  107     1  501 ??       /u/tools/voice/bin/python /u/.local/bin/voice chat",  # this process
        "  108     1  501 ??       /usr/bin/vim notes about voice chat",
    ])

    def test_a_session_whose_terminal_is_gone_is_found_and_nothing_else_is(self) -> None:
        self.assertEqual(chat.leftover_sessions(self.LISTING, me=107, uid=501), [101, 106])

    def test_leftover_sessions_get_a_term_then_a_kill_if_they_stay(self) -> None:
        alive = {101, 106}
        sent = []

        def kill(pid: int, sig: int) -> None:
            sent.append((pid, sig))
            if sig == chat.signal.SIGTERM:
                alive.discard(101)  # 106 is stuck and ignores it
            elif pid not in alive:
                raise ProcessLookupError

        listing = mock.Mock(side_effect=lambda: "\n".join(line for line in self.LISTING.splitlines()
                                                          if int(line.split()[0]) in alive | {102}))
        with mock.patch.object(chat, "process_listing", listing), \
                mock.patch.object(chat.os, "kill", side_effect=kill), \
                mock.patch.object(chat.os, "getpid", return_value=107), \
                mock.patch.object(chat.os, "getuid", return_value=501), \
                mock.patch.object(chat, "LEFTOVER_GRACE", 0.05):
            chat.end_leftovers()
        self.assertEqual(sent[:2], [(101, chat.signal.SIGTERM), (106, chat.signal.SIGTERM)])
        self.assertIn((106, chat.signal.SIGKILL), sent)
        self.assertNotIn((101, chat.signal.SIGKILL), sent)


class TestTerminal(TempState):
    def test_paste_is_bracketed_when_the_app_asked_for_it_and_never_carries_controls(self) -> None:
        self.assertEqual(chat.paste_bytes("hi\x1b[201~ there\n", bracketed=True), b"\x1b[200~hi [201~ there\x1b[201~")
        self.assertEqual(chat.paste_bytes("hi\nthere", bracketed=False), b"hi there")

    def test_a_transcript_can_never_start_a_command(self) -> None:
        # Claude Code runs a pasted leading / as a slash command even inside a bracketed paste.
        for text in ("/clear everything", "! rm -rf x", " #note", "/!/# hi"):
            self.assertFalse(chat.paste_bytes(text, bracketed=False)[:1] in b"/!#", text)

    def test_a_child_gets_the_typed_text_and_submits_it(self) -> None:
        """Runs a small program in the pseudo-terminal in place of Claude Code."""
        child = [sys.executable, "-c", "import sys; print('got:' + input(), flush=True)"]
        terminal = chat.Terminal(child, os.environ.copy())
        self.addCleanup(terminal.close)
        terminal.submit("hello from voice")
        output = b""
        deadline = time.monotonic() + 10
        while b"got:" not in output and time.monotonic() < deadline:
            output += terminal.read(1.0)
        self.assertIn(b"got:hello from voice", output)
        self.assertEqual(terminal.wait(), 0)

    def test_closing_ends_a_program_that_ignores_the_hangup_and_keeps_writing(self) -> None:
        # Nobody reads its output any more, so its writes block; a kill alone left such a
        # process stuck while exiting, waiting for the terminal to drain.
        child = [sys.executable, "-c", "import signal, sys; signal.signal(signal.SIGHUP, signal.SIG_IGN); "
                 "print('ready', flush=True)\nwhile True:\n    try: sys.stdout.write('x' * 4096); sys.stdout.flush()\n"
                 "    except OSError: pass"]
        terminal = chat.Terminal(child, os.environ.copy())
        output = b""
        deadline = time.monotonic() + 10
        while b"ready" not in output and time.monotonic() < deadline:
            output += terminal.read(1.0)
        started = time.monotonic()
        terminal.close(grace=0.5)
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(terminal.pid, 0)


class TestRecordPatience(TempState):
    def test_no_speech_within_the_patience_ends_the_recording(self) -> None:
        stream = mock.MagicMock()
        stream.__enter__.return_value.read.side_effect = lambda n: (np.zeros((n, 1), "float32"), False)
        sd = mock.Mock(InputStream=mock.Mock(return_value=stream))
        with mock.patch.dict(sys.modules, {"sounddevice": sd}):
            audio = listen.record(60, 1.5, patience=1.0)
        self.assertLessEqual(len(audio), int(listen.RATE * 1.05))

    def test_steady_room_noise_does_not_count_as_speech(self) -> None:
        stream = mock.MagicMock()
        stream.__enter__.return_value.read.side_effect = lambda n: (np.full((n, 1), 0.02, "float32"), False)
        sd = mock.Mock(InputStream=mock.Mock(return_value=stream))
        with mock.patch.dict(sys.modules, {"sounddevice": sd}):
            audio = listen.record(60, 1.5, patience=1.0)
        self.assertLessEqual(len(audio), int(listen.RATE * 1.05))  # the patience ended it

    def test_what_the_microphone_hears_while_the_start_sound_plays_is_dropped(self) -> None:
        sound = iter([np.ones((1600, 1), "float32")] * 3)  # loud enough to count as speech
        stream = mock.MagicMock()
        stream.__enter__.return_value.read.side_effect = lambda n: (next(sound, np.zeros((n, 1), "float32")), False)
        sd = mock.Mock(InputStream=mock.Mock(return_value=stream))
        playing = mock.Mock(poll=mock.Mock(side_effect=[None, None, None, 0]))
        with mock.patch.dict(sys.modules, {"sounddevice": sd}):
            audio = listen.record(60, 1.5, on_open=lambda: playing, patience=1.0)
        self.assertEqual(listen.peak(audio), 0.0)
        self.assertLessEqual(len(audio), int(listen.RATE * 1.05))  # the patience ended it, not a pause

    def test_a_changed_input_device_restarts_portaudio_and_records(self) -> None:
        class PortAudioError(Exception):
            pass

        stream = mock.MagicMock()
        stream.__enter__.return_value.read.side_effect = lambda n: (np.zeros((n, 1), "float32"), False)
        opens = iter([PortAudioError("Error starting stream"), stream])  # stale device list, then fresh

        def input_stream(**options):
            opened = next(opens)
            if isinstance(opened, Exception):
                raise opened
            return opened
        sd = mock.Mock(InputStream=input_stream, PortAudioError=PortAudioError)
        with mock.patch.dict(sys.modules, {"sounddevice": sd}):
            audio = listen.record(60, 1.5, patience=0.3)
        sd._initialize.assert_called_once()
        self.assertGreater(len(audio), 0)

    def test_record_stops_when_told(self) -> None:
        stream = mock.MagicMock()
        stream.__enter__.return_value.read.side_effect = lambda n: (np.ones((n, 1), "float32"), False)
        sd = mock.Mock(InputStream=mock.Mock(return_value=stream))
        stop = threading.Event()
        threading.Timer(0.05, stop.set).start()
        with mock.patch.dict(sys.modules, {"sounddevice": sd}):
            listen.record(60, None, stop=stop.is_set)
