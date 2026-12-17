"""voice - local text-to-speech and speech-to-text on Apple Silicon.

    voice speak "text"     read the text aloud (or text on stdin)
    voice speak --stop     stop whatever is playing
    voice speak --warm     keep the speaking model loaded in the background, so speech starts at once
    voice speak --release  stop the background speaker and free its memory
    voice voices           list the speaking voices (pick one with speak --voice)
    voice listen           record until a pause, transcribe, print and copy to the clipboard
    voice listen --toggle  start recording in the background, or stop it and copy the text
    voice chat             talk with Claude Code hands-free in this terminal; other options go to the agent
    voice chat --codex     the same with Codex; also --copilot, --pi, --agy, --claude, or --harness PROGRAM
    voice setup            download the default models once; every other command runs offline
    voice calibrate        measure the room and your voice, and tune speech detection to this microphone
    voice shrink           write a 16-bit copy of the speech-to-text model: half the size, less memory

Each command loads its model, does one job and releases it before it exits, except the
background speaker and voice chat, which hold theirs until they are stopped.
"""

from __future__ import annotations

import argparse
import math
import os
import platform
import sys
from importlib import metadata

from voice import models

MAX_TEXT = 100_000  # characters `speak` reads from stdin; more is an accident, not a reply
UNSUPPORTED = 5  # exit code: this computer cannot run voice


def unsupported_platform() -> str | None:
    """Why this computer cannot run voice, or None when it can.

    The models run on MLX, which needs Metal on Apple Silicon, and the memory checks call macOS's
    own vm_stat and sysctl. An install from GitHub skips install.sh's check, and a package
    installer cannot refuse by platform, so the refusal is here, before any command does work."""
    machine = platform.machine()
    if sys.platform == "darwin" and machine == "arm64":
        return None
    return (f"voice runs only on a Mac with Apple Silicon (MLX on Metal, vm_stat and sysctl); "
            f"this computer is {sys.platform} on {machine or 'an unknown processor'}")


def number(low: float, high: float):
    """An argparse type: a finite number from `low` to `high`."""
    def parse(value: str) -> float:
        try:
            n = float(value)
        except ValueError:
            raise argparse.ArgumentTypeError(f"{value!r} is not a number") from None
        if not (math.isfinite(n) and low <= n <= high):
            raise argparse.ArgumentTypeError(f"{value} is not between {low:g} and {high:g}")
        return n
    return parse


CHAT_EXAMPLES = """examples:
  voice chat                         talk with Claude Code
  voice chat --continue              pick up the last Claude Code conversation in this folder
  voice chat --codex resume --last   pick up the last Codex conversation
  voice chat --copilot --continue    pick up the last Copilot conversation
  voice chat --pi -- OPTIONS         everything after -- goes to the agent, even options voice also has
"""


def installed_version() -> str:
    try:
        return metadata.version("voice")
    except metadata.PackageNotFoundError:
        return "unknown"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="voice", description=__doc__.splitlines()[0],
                                     formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    parser.add_argument("--version", action="version", version=f"voice {installed_version()}")
    sub = parser.add_subparsers(dest="command", required=True)

    speak = sub.add_parser("speak", help="read text aloud")
    speak.add_argument("text", nargs="*", help="the text; read from stdin when absent")
    speak.add_argument("--stop", action="store_true", help="stop whatever is playing")
    speak.add_argument("--voice", help="speaking voice, such as heart, fenrir or bf_emma (see `voice voices`); "
                       "a comma-separated list blends them, and repeating a name weights it, "
                       "so heart,heart,heart,echo is three parts heart to one part echo")
    speak.add_argument("--speed", type=number(0.5, 2.0), help="speaking speed from 0.5 to 2.0: 1.3 (the default), "
                       "or 1.0 for the voice's own pace; overrides VOICE_SPEED")
    speak.add_argument("--robot", type=number(0.0, 1.0), metavar="AMOUNT",
                       help="how much robot effect to mix in, from 0 (none) to 1 (the default); overrides VOICE_ROBOT")
    speak.add_argument("--robot-style", choices=("ring", "metal", "tin", "steel", "silicon", "crush"),
                       help="the robot effect: ring, metal, tin, steel (the default), silicon or crush; "
                       "overrides VOICE_ROBOT_STYLE")
    speak.add_argument("--force", action="store_true", help="load even when free memory looks too low")
    speak.add_argument("--warm", action="store_true",
                       help="start the resident speaker in the background (about 450 MB), so speech starts at once")
    speak.add_argument("--release", action="store_true", help="stop playback and the resident speaker, freeing it")

    serve = sub.add_parser("serve", help="run the resident speaker in the foreground (speak --warm starts it)")
    serve.add_argument("--force", action="store_true", help="load even when free memory looks too low")

    sub.add_parser("voices", help="list the speaking voices in the local cache")

    listen = sub.add_parser("listen", help="record, transcribe, print and copy to the clipboard")
    listen.add_argument("--toggle", action="store_true",
                        help="start a background recording, or stop the running one; for a keyboard shortcut")
    # --toggle's background half; the value is the descriptor of the pid lock it inherits
    listen.add_argument("--until-stopped", type=int, metavar="FD", help=argparse.SUPPRESS)
    listen.add_argument("--max-seconds", type=number(1, 10_800),
                        help="longest recording in seconds (default 60, or 1800 with --toggle)")
    listen.add_argument("--silence", type=number(0.2, 30),
                        help="seconds of quiet that end it (default 1.5); not with --toggle, which stops on a press")
    listen.add_argument("--no-copy", action="store_true", help="print only; not with --toggle, which never prints")
    listen.add_argument("--paste", action="store_true",
                        help="with --toggle: also paste at the cursor when it stops (the clipboard keeps the text)")
    listen.add_argument("--preload", action="store_true",
                        help="with --toggle: load the model while you talk, for a shorter wait after the stop "
                             "press; holds about 1.7 GB for the whole recording")
    listen.add_argument("--force", action="store_true", help="load even when free memory looks too low")

    # No guessing at shortened options: one voice does not know goes to the agent as typed.
    chat = sub.add_parser("chat", help="talk with Claude Code, or another agent, hands-free in this terminal",
                          description="Runs claude, or the agent chosen below, with a spoken loop. Options voice "
                                      "does not know go to the agent unchanged, and so does everything after --.",
                          epilog=CHAT_EXAMPLES, formatter_class=argparse.RawDescriptionHelpFormatter,
                          allow_abbrev=False)
    agent = chat.add_mutually_exclusive_group()
    for name, title in (("claude", "Claude Code (the default)"), ("codex", "Codex"),
                        ("copilot", "GitHub Copilot CLI"), ("pi", "Pi"), ("agy", "Antigravity")):
        agent.add_argument(f"--{name}", dest="harness", action="store_const", const=name, help=f"run {title}")
    agent.add_argument("--harness", metavar="PROGRAM",
                       help="run another agent that reports to voice chat itself; see docs/harness-contract.md "
                            "in the voice repository")
    chat.add_argument("--force", action="store_true", help="load even when free memory looks too low")
    chat.add_argument("--silence", type=number(0.2, 30),
                      help="seconds of quiet that end your turn (default 4)")
    chat.add_argument("--toggle", action="store_true",
                      help="turn the loop of the running voice chat off or on; for a global keyboard shortcut")
    # run by the agent's hooks (Claude Code, Codex, Copilot, Antigravity), not by hand
    chat.add_argument("--hook", action="store_true", help=argparse.SUPPRESS)

    sub.add_parser("setup", help="download the models, then check the speaker, microphone and Claude Code")
    sub.add_parser("calibrate", help="measure the room and your voice, and tune speech detection to this microphone")

    shrink = sub.add_parser("shrink", help="write a 16-bit copy of the speech-to-text model")
    shrink.add_argument("--force", action="store_true", help="run even under critical memory pressure")

    args, passthrough = parser.parse_known_args(argv)
    # After parsing, so --help and --version answer anywhere; before any command does work.
    reason = unsupported_platform()
    if reason:
        print(f"voice: {reason}", file=sys.stderr)
        return UNSUPPORTED
    if passthrough and (args.command != "chat" or args.toggle):
        parser.error(f"unrecognized arguments: {' '.join(passthrough)}")
    if args.command == "chat":
        if args.harness is not None and (args.toggle or args.hook):
            chat.error("--toggle acts on the running voice chat, whatever its agent; drop the agent flag")
        if args.harness == "":
            chat.error("--harness needs the agent's program name, such as --harness a1")
        if "--" in passthrough:
            passthrough.remove("--")  # voice's own end of options; what follows reaches the agent as typed
    if args.command == "listen":
        background = args.toggle or args.until_stopped is not None
        if background and args.no_copy:
            listen.error("--no-copy would throw the text away: --toggle never prints it")
        if background and args.silence is not None:
            listen.error("--silence does not apply to --toggle, which stops on the next press")
        for flag in ("paste", "preload"):
            if getattr(args, flag) and not background:
                listen.error(f"--{flag} works only with --toggle")
    if args.command == "speak":
        if (args.stop or args.release) and args.text:
            speak.error("--stop and --release take no text")
        if args.warm and (args.stop or args.release):
            speak.error("--warm starts the speaker; --stop and --release end playback")
    if args.command != "setup":
        # Before anything imports huggingface_hub, which reads this once at import:
        # only `setup` may reach the network.
        os.environ["HF_HUB_OFFLINE"] = "1"
    try:
        if args.command == "speak":
            from voice import speak as cmd

            text = " ".join(args.text) if args.text else None
            if text is None and not (args.stop or args.release or args.warm):
                if sys.stdin.isatty():
                    speak.print_usage(sys.stderr)
                    print("voice speak: give the text as arguments or on stdin", file=sys.stderr)
                    return 2
                text = sys.stdin.read(MAX_TEXT + 1)
                if len(text) > MAX_TEXT:
                    print(f"voice speak: the text on stdin is over {MAX_TEXT:,} characters", file=sys.stderr)
                    return 2
            return cmd.run(text, stop=args.stop, force=args.force, voice=args.voice, speed=args.speed,
                           warm=args.warm, release=args.release, robot=args.robot, style=args.robot_style)
        if args.command == "serve":
            from voice import serve as cmd

            return cmd.run(force=args.force)
        if args.command == "voices":
            from voice import speak as cmd

            names = cmd.voices()
            print("\n".join(names) if names else "no voices cached yet; run `voice setup`")
            return 0
        if args.command == "listen":
            from voice import listen as cmd

            copy = not args.no_copy
            if args.toggle or args.until_stopped is not None:
                limit = args.max_seconds if args.max_seconds is not None else 1800.0
                if args.until_stopped is not None:
                    return cmd.run_until_stopped(limit, copy, args.force, args.paste, args.until_stopped, args.preload)
                return cmd.toggle(limit, copy, args.force, args.paste, args.preload)
            return cmd.run(args.max_seconds if args.max_seconds is not None else 60.0,
                           args.silence if args.silence is not None else 1.5, copy, args.force)
        if args.command == "chat":
            from voice import chat as cmd

            if args.hook:
                return cmd.hook()
            if args.toggle:
                return cmd.toggle_running()
            try:
                code = cmd.run(passthrough, force=args.force, silence=args.silence or cmd.SILENCE,
                               name=args.harness or "claude")
            except SystemExit as exc:  # a closed window or a kill, after the session's cleanup
                code = exc.code if isinstance(exc.code, int) else 1
            return cmd.leave(code)
        if args.command == "shrink":
            from voice import shrink as cmd

            return cmd.run(force=args.force)
        if args.command == "calibrate":
            from voice import calibrate as cmd

            return cmd.run()
        from voice import setup as cmd

        return cmd.run()
    except models.MemoryPressure as exc:
        print(f"voice: {exc}", file=sys.stderr)
        return 3
    except models.ModelMissing as exc:
        print(f"voice: {exc}", file=sys.stderr)
        return 4


if __name__ == "__main__":
    sys.exit(main())
