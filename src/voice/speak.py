"""`voice speak`: read text aloud, locally. A new call stops the one already playing,
so the latest reply always wins.

When the resident speaker (`voice serve`) is running, the text goes to it and plays in
about 0.3 s. Otherwise this process loads the model, plays the text and exits."""

from __future__ import annotations

import contextlib
import math
import os
import signal
import threading
import time
from pathlib import Path
from typing import Any

from voice import models, state

PIDFILE = state.STATE / "speak.pid"
# The newest request's ticket. A request that waited for the speaker lock plays only if its
# ticket is still the newest, so speech never plays out of order and a stop clears the queue.
TICKET = state.STATE / "speak.latest"
SPEED_RANGE = (0.5, 2.0)
MAX_BLEND = 16  # names in one blend; Kokoro loads and averages each
ROBOT_HZ = 50.0   # the ring style's modulation frequency
METAL_HZ = 160.0  # the metal style's
ROBOT_STYLES = ("ring", "metal", "tin", "steel", "silicon", "crush")  # see `robotize`
# Output buffer, in seconds. sounddevice refills it from a Python callback that needs the GIL,
# and the next sentence is made in the same process while one plays, so at the 34 ms default
# the callback missed CoreAudio's deadline about 6 times a second (warped, slowed speech, worse
# under load). At 0.15 s coreaudiod logged no overloads with a 9B Ollama model and all cores busy.
PLAY_LATENCY = 0.15
# The out-of-the-box sound: a sci-fi comms voice, so listeners remember they are hearing a machine.
DEFAULT_VOICE, DEFAULT_ROBOT, DEFAULT_ROBOT_STYLE = "am_onyx", 1.0, "steel"
DEFAULT_SPEED = 1.3  # onyx at 1.0 sounds slow


def stop_previous() -> None:
    """Stop the speaker that is playing. Only a live speaker holds the lock, so the pid of one
    that has exited is never signalled."""
    pid = state.holder(PIDFILE)
    if pid and pid != os.getpid():
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGTERM)


def take_ticket(value: str) -> None:
    fd = os.open(TICKET, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(value)


def newest() -> str:
    try:
        return TICKET.read_text()
    except OSError:
        return ""


def settings(voice: str | None = None, speed: float | None = None) -> tuple[str, float, str]:
    """The voice, the speed and the pronunciation code. A flag beats the environment, which beats the default."""
    names = (voice or os.environ.get("VOICE_NAME", DEFAULT_VOICE)).split(",")
    voice = ",".join(full_name(n.strip()) for n in names)
    if speed is None:
        low, high = SPEED_RANGE
        try:
            speed = float(os.environ.get("VOICE_SPEED", DEFAULT_SPEED))
        except ValueError:
            speed = math.nan
        if not (math.isfinite(speed) and low <= speed <= high):
            raise SystemExit(f"voice: VOICE_SPEED must be a number from {low} to {high}, such as 1.0")
    return voice, speed, language(voice)


def robot_amount(amount: float | None = None) -> float:
    """How much of the robot effect to mix in, from 0 (none) to 1. A flag beats VOICE_ROBOT, which beats the default."""
    if amount is None:
        try:
            amount = float(os.environ.get("VOICE_ROBOT", str(DEFAULT_ROBOT)))
        except ValueError:
            amount = math.nan
    if not (math.isfinite(amount) and 0 <= amount <= 1):
        raise SystemExit("voice: the robot amount (--robot or VOICE_ROBOT) must be a number from 0 to 1, such as 0.25")
    return amount


def robot_style(style: str | None = None) -> str:
    """Which robot effect to use (see `robotize`). A flag beats VOICE_ROBOT_STYLE, which beats the default."""
    style = style or os.environ.get("VOICE_ROBOT_STYLE", DEFAULT_ROBOT_STYLE)
    if style not in ROBOT_STYLES:
        raise SystemExit(f"voice: no robot style named {style!r}; the styles are {', '.join(ROBOT_STYLES)}")
    return style


def echoes(samples: Any, gap: int, gain: float, count: int) -> Any:
    """`samples` plus `count` copies, each `gap` samples later and `gain` times quieter than the
    one before, scaled back to the original loudness. Close, even echoes make a metallic ring."""
    wet = samples.copy()
    for k in range(1, count + 1):
        if k * gap < len(samples):
            wet[k * gap:] += gain ** k * samples[:-k * gap]
    return wet / sum(gain ** k for k in range(count + 1))


def robotize(audio: Any, rate: int, amount: float, start: int = 0, style: str = "ring") -> Any:
    """Mix `amount` of a robot-sounding copy into `audio`. The styles:
    - ring: the voice times a ROBOT_HZ sine, the film robot's flutter
    - metal: the same at METAL_HZ, brighter and more clanging
    - tin: the voice plus fading echoes 4 ms apart, as if spoken inside a metal can
    - steel: tin made deeper and more resonant, the comms voice of a film starship
    - silicon: steel ringing louder and longer
    - crush: the voice at 16 levels and a quarter of the sample rate, a cheap digital chip
    `start` is the first sample's position in the reply, so the sine runs on unbroken from one
    sentence to the next. The tin echoes start fresh each sentence, which falls in a pause."""
    import numpy as np

    samples = np.asarray(audio, dtype=np.float32)
    if samples.ndim != 1:
        raise ValueError(f"robotize takes mono audio, not shape {samples.shape}")
    if style in ("ring", "metal"):
        hz = ROBOT_HZ if style == "ring" else METAL_HZ
        t = (start + np.arange(samples.shape[0])) / rate
        wet = samples * np.sin(2 * np.pi * hz * t).astype(np.float32)
    elif style == "tin":
        wet = echoes(samples, int(rate * 0.004), 0.6, 5)
    elif style == "steel":
        # two sets of echoes at gaps with no common beat ring longer and lower than tin
        wet = (echoes(samples, int(rate * 0.0053), 0.78, 14) + echoes(samples, int(rate * 0.0071), 0.72, 12)) / 2
    elif style == "silicon":
        # steel's echoes, louder and ringing longer
        wet = (echoes(samples, int(rate * 0.0053), 0.86, 24) + echoes(samples, int(rate * 0.0071), 0.82, 20)) / 2
    elif style == "crush":
        held = np.repeat(samples[::4], 4)[:len(samples)]
        wet = np.round(held * 8) / 8
    else:
        raise ValueError(f"no robot style named {style!r}; the styles are {', '.join(ROBOT_STYLES)}")
    mixed = (1 - amount) * samples + amount * wet
    # Echoes partly cancel and the sine halves the power, so match the sentence's original loudness.
    before, after = np.sqrt(np.mean(samples ** 2)), np.sqrt(np.mean(mixed ** 2))
    if after > 0:
        mixed *= before / after
    return np.clip(mixed, -1.0, 1.0)


def language(voice: str) -> str:
    """Kokoro's pronunciation code for a voice. A name starts with its language, such as `a`
    American English, `b` British English or `e` Spanish. `voice` reads English, so a British
    voice keeps British pronunciation and every other voice reads with American English.
    A blend reads with its first voice's pronunciation."""
    return "b" if voice.startswith("b") else "a"


def voice_folder() -> Path | None:
    """The voices folder of the configured speech model, or None before `voice setup`."""
    root = models.folder(models.tts_model())
    return root / "voices" if root else None


def voices(folder: Path | None = None) -> list[str]:
    """The voices of the configured speech model, or nothing before `voice setup`."""
    folder = folder or voice_folder()
    return sorted({p.stem for p in folder.glob("*.safetensors")}) if folder else []


def full_name(name: str) -> str:
    """The listed voice a short name such as `heart` stands for (`af_heart`). A full name, or a
    short one that matches nothing, passes through for `voice_file` to report."""
    if "_" in name:
        return name
    short = name.lower()
    matches = [v for v in voices() if v.split("_", 1)[-1] == short]
    if len(matches) > 1:
        raise SystemExit(f"voice: {name!r} could be {' or '.join(matches)}; use the full name")
    return matches[0] if matches else name


def voice_file(name: str) -> str:
    """The file of a listed voice. Handing mlx-audio a path keeps it from looking up the name in
    its own default repo, or downloading it, and the listing check keeps the name inside the folder.

    A comma-separated blend, such as `af_heart,af_heart,af_heart,am_echo`, gives the files joined
    the same way: Kokoro averages them, so a name given three times weighs three parts in four."""
    folder = voice_folder()
    if folder is None:
        raise models.ModelMissing(f"{models.tts_model()} is not on this machine; run `voice setup` first")
    names = name.split(",")
    if len(names) > MAX_BLEND:
        raise SystemExit(f"voice: a blend takes at most {MAX_BLEND} names, not {len(names)}")
    listed = voices(folder)
    for one in names:
        if one not in listed:
            raise SystemExit(f"voice: no voice named {one!r}; `voice voices` lists them")
    if len(names) > 1 and "," in str(folder):
        raise SystemExit(f"voice: can't blend voices from {folder}, since Kokoro splits on its comma; "
                         "move the model to a folder without one and set VOICE_MODEL")
    return ",".join(str(folder / f"{one}.safetensors") for one in names)


def render(model: Any, text: str, voice_path: str, speed: float, lang: str, audio: Any,
           cancel: threading.Event | None = None, guard: Any = None, robot: float = 0.0,
           style: str = "ring") -> None:
    """Play `text` through `audio` (sounddevice), making each sentence while the one before it
    plays, so there is no gap between them. A set `cancel` ends it before the next sentence;
    `guard` is held while a sentence starts, so a stop taken under it cannot be missed.
    `robot` mixes in that much of the robot effect in `style` (see `robotize`)."""
    position = 0
    for result in model.generate(text, voice=voice_path, speed=speed, lang_code=lang):
        rate = int(result.sample_rate)
        sound = result.audio
        if robot:
            sound = robotize(sound, rate, robot, position, style)
            position += len(sound)
        audio.wait()
        with guard or contextlib.nullcontext():
            if cancel is not None and cancel.is_set():
                return
            audio.play(sound, rate, latency=PLAY_LATENCY)
    audio.wait()


def play(text: str, force: bool = False, voice: str | None = None, speed: float | None = None,
         robot: float | None = None, style: str | None = None) -> None:
    """Load the model, speak `text`, release the model: the one-shot path, when no server runs."""
    import sounddevice as sd

    voice, speed, lang = settings(voice, speed)
    amount, style = robot_amount(robot), robot_style(style)
    path = voice_file(voice)
    with models.loaded(models.load_tts, models.tts_model(), force) as model:
        render(model, text, path, speed, lang, sd, robot=amount, style=style)


def run(text: str | None, stop: bool = False, force: bool = False, voice: str | None = None,
        speed: float | None = None, warm: bool = False, release: bool = False,
        robot: float | None = None, style: str | None = None) -> int:
    from voice import serve

    state.folder()
    if stop or release:
        take_ticket("stop")
        stop_previous()
        serve.request({"op": "quit" if release else "stop"})
        return 0
    if warm:
        serve.start(force)
    text = (text or "").strip()
    if not text:
        return 0
    ticket = f"{os.getpid()}:{time.time_ns()}"
    take_ticket(ticket)
    stop_previous()
    name, rate, _ = settings(voice, speed)
    reply = serve.say(text, name, rate, robot_amount(robot), robot_style(style))
    if reply is not None:
        if reply.startswith("error"):
            raise SystemExit(f"voice: {reply.removeprefix('error: ')}")
        return 0
    # SIGTERM keeps its default, so a stop ends playback at once; a Python handler would wait for
    # the audio call to return. The kernel drops the lock with the process either way.
    lock = state.hold(PIDFILE, wait=True)  # waits the moment the stopped speaker takes to exit
    try:
        if newest() != ticket:
            return 0  # a newer request, or a stop, came in while this one waited
        state.write_pid(lock, os.getpid())
        play(text, force, voice, speed, robot, style)
    finally:
        os.close(lock)
    return 0
