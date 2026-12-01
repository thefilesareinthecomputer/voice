"""Model choice, the memory check before a load, and the release after it.

Every command loads its model inside one short-lived process. `release` drops MLX's
cached buffers when the block ends; the weights themselves go when the process exits,
moments later, so nothing stays resident once the command returns.
"""

from __future__ import annotations

import contextlib
import gc
import os
import re
import subprocess
import sys
from collections.abc import Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Any

from voice import state

# Defaults are overridden by the environment, never by a config file.
TTS_MODEL = "mlx-community/Kokoro-82M-bf16"
STT_MODEL = "mlx-community/parakeet-tdt-0.6b-v2"  # English only, which is what dictation here needs
# The commits of the defaults this version was tested against: setup fetches these and every
# command reads these, so a later upload to the same repo changes nothing until a release says so.
REVISIONS = {
    TTS_MODEL: "a71e4d38b236d968966a2002c4c895dbd12b1c3c",
    STT_MODEL: "8ae155301e23d820d82aa60d24817c900e69e487",
}
# Where `voice shrink` writes its 16-bit copies; the default model's copy is used once it exists.
MODELS = state.xdg(os.environ, "XDG_DATA_HOME", ".local/share") / "voice" / "models"

# The only model families voice loads, whatever the model setting names. Left to itself, mlx-audio
# picks the family, and with it the code that runs, from the model's own config.json and folder
# name, and several families run code shipped inside the model. These two read weights only.
TTS_FAMILY, STT_FAMILY = "kokoro", "parakeet"

SYSCTL = "/usr/sbin/sysctl"
VM_STAT = "/usr/bin/vm_stat"
TOP = "/usr/bin/top"
LOAD_HEADROOM = 2**30  # bytes a load takes beyond its weights, with room to spare

# The kernel's own verdict, the level behind Activity Monitor's pressure graph.
PRESSURE_NORMAL, PRESSURE_WARN, PRESSURE_CRITICAL = 1, 2, 4


class MemoryPressure(RuntimeError):
    """Raised instead of loading a model while the machine is under critical pressure."""


class ModelMissing(RuntimeError):
    """Raised instead of a library error when a model is not on this machine."""


def tts_model() -> str:
    """VOICE_TTS_MODEL, or VOICE_MODEL, its older name."""
    return os.environ.get("VOICE_TTS_MODEL") or os.environ.get("VOICE_MODEL") or TTS_MODEL


def shrunk(repo: str) -> Path:
    """Where `voice shrink` puts the 16-bit copy of a repo or folder."""
    return MODELS / f"{Path(repo).expanduser().name}-bf16"


def stt_model() -> str:
    """VOICE_STT_MODEL, or the 16-bit copy of the default once `voice shrink` has made it."""
    if os.environ.get("VOICE_STT_MODEL"):
        return os.environ["VOICE_STT_MODEL"]
    copy = shrunk(STT_MODEL)
    return str(copy) if copy.is_dir() else STT_MODEL


def folder(repo: str) -> Path | None:
    """A model's files: an absolute (or ~) folder as given, or a repo's snapshot in the local
    cache at its pinned revision. A relative name is always a repo id, never a folder in the
    current directory. None when it is neither, as before `voice setup`."""
    path = Path(repo).expanduser()
    if path.is_absolute():
        return path if path.is_dir() else None
    from huggingface_hub import snapshot_download

    try:
        return Path(snapshot_download(repo, revision=REVISIONS.get(repo), local_files_only=True))
    except Exception:
        return None


def require(repo: str) -> Path:
    path = folder(repo)
    if path is None:
        raise ModelMissing(f"{repo} is not on this machine; run `voice setup` first")
    return path


def pressure_level() -> int:
    """The kernel's memory pressure level, or normal where it cannot be read."""
    forced = os.environ.get("VOICE_PRESSURE_LEVEL", "")
    if forced.isdigit():
        return int(forced)
    try:
        out = subprocess.run([SYSCTL, "-n", "kern.memorystatus_vm_pressure_level"],
                             capture_output=True, text=True, timeout=5)
        return int(out.stdout.strip())
    except (OSError, ValueError, subprocess.SubprocessError):
        return PRESSURE_NORMAL


def available_bytes() -> int | None:
    """Memory a load can take without swapping: physical memory less what Activity Monitor calls
    Memory Used (app memory, wired and compressed). A local LLM's weights count as wired or app
    memory, so they are subtracted. None where it cannot be read, and while VOICE_PRESSURE_LEVEL
    simulates a pressure level without VOICE_MEMORY_AVAILABLE_MB, since a simulated level and the
    real free memory together describe no machine."""
    forced = os.environ.get("VOICE_MEMORY_AVAILABLE_MB", "")
    if forced.isdigit():
        return int(forced) * 2**20
    if os.environ.get("VOICE_PRESSURE_LEVEL", "").isdigit():
        return None
    try:
        total = int(subprocess.run([SYSCTL, "-n", "hw.memsize"], capture_output=True, text=True,
                                   timeout=5).stdout.strip())
        stats = subprocess.run([VM_STAT], capture_output=True, text=True, timeout=5).stdout
    except (OSError, ValueError, subprocess.SubprocessError):
        stats, total = "", 0
    available = available_from_vm_stat(stats, total)
    if available is None:
        print("voice: free memory could not be read; using the memory-pressure level instead", file=sys.stderr)
    return available


def available_from_vm_stat(stats: str, total: int) -> int | None:
    """`total` less Memory Used, from vm_stat's output; None when a field it needs is missing."""
    page = re.search(r"page size of (\d+) bytes", stats)
    counts = dict(re.findall(r"^(.+?):\s+(\d+)\.$", stats, re.M))
    fields = ("Anonymous pages", "Pages purgeable", "Pages wired down", "Pages occupied by compressor")
    if page is None or any(f not in counts for f in fields):
        return None
    used = (int(counts["Anonymous pages"]) - int(counts["Pages purgeable"]) + int(counts["Pages wired down"])
            + int(counts["Pages occupied by compressor"])) * int(page.group(1))
    return max(total - used, 0)


def needed_bytes(repo: str) -> int:
    """What loading `repo` takes: its weights as stored, plus LOAD_HEADROOM for the runtime and
    the audio. Measured on parakeet: 2.3 GB of weights became 2.4 GB in MLX and 2.7 GB peak RSS."""
    path = folder(repo)
    weights = sum(f.stat().st_size for f in path.glob("*.safetensors")) if path else 0
    return weights + LOAD_HEADROOM


def biggest_process() -> str | None:
    """The process using the most memory, as `name (48G)`, by top's MEM column (the process's
    physical footprint). None where it cannot be read."""
    try:
        out = subprocess.run([TOP, "-l", "1", "-o", "mem", "-n", "1", "-stats", "mem,command"],
                             capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    row = out.strip().splitlines()[-1].split(None, 1) if out.strip() else []
    if len(row) != 2 or row[0] == "MEM":
        return None
    return f"{row[1].strip()} ({row[0]})"


def gb(n: int) -> str:
    return f"{n / 2**30:.1f} GB"


def memory_short(repo: str | None) -> str | None:
    """Why loading `repo` now would push the machine into swap, or None when it fits.
    With free memory known it decides alone, so a large resident model that leaves room still
    lets a load through at critical pressure. Without it, or without a repo, critical pressure
    refuses, as before."""
    available = available_bytes() if repo else None
    if available is None:
        if pressure_level() >= PRESSURE_CRITICAL:
            return "memory pressure is critical; close something and retry, or pass --force"
        return None
    need = needed_bytes(repo)
    if available >= need:
        return None
    holder = biggest_process()
    step = f"{holder} uses the most; quit or unload it" if holder else "close something"
    smaller = ", or run `voice shrink` for a smaller model" if repo == STT_MODEL else ""
    return (f"not enough free memory: {Path(repo).name} needs {gb(need)} and {gb(available)} is free. "
            f"{step}{smaller}, then retry, or pass --force")


def check_pressure(force: bool = False, repo: str | None = None) -> None:
    """Refuse a load that would push the machine into swap. See `memory_short`."""
    if force:
        return
    reason = memory_short(repo)
    if reason:
        raise MemoryPressure(reason)


def _load(category: str, family: str, repo: str, strict: bool) -> Any:
    path = require(repo)
    from mlx_audio.utils import base_load_model

    # An empty remapping and no name parts leave mlx-audio nothing to choose: the family is fixed.
    # It gets the resolved folder, so it never tries a repo name as a path itself.
    return base_load_model(str(path), category=category, model_remapping={}, model_type=family,
                           model_name_parts=[], strict=strict)


def load_tts(repo: str) -> Any:
    return _load("tts", TTS_FAMILY, repo, strict=True)


def load_stt(repo: str) -> Any:
    return _load("stt", STT_FAMILY, repo, strict=False)


def release() -> None:
    """Collect and drop MLX's cached buffers. Arrays the caller still holds stay until the
    process exits, which follows at once for every command here."""
    gc.collect()
    try:
        import mlx.core as mx
    except ImportError:
        return
    clear = getattr(mx, "clear_cache", None) or getattr(getattr(mx, "metal", None), "clear_cache", None)
    if clear:
        clear()


@contextlib.contextmanager
def loaded(loader: Any, repo: str, force: bool = False) -> Iterator[Any]:
    """Load one model from the local cache for the length of a block, then release it."""
    check_pressure(force, repo)
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    model = loader(repo)
    try:
        yield model
    finally:
        del model
        release()


@contextlib.contextmanager
def loading(loader: Any, repo: str, force: bool = False) -> Iterator[Future]:
    """Start loading one model in the background for the length of a block, then release it.
    The block does its own work meanwhile (recording speech) and calls `.result()` for the model."""
    check_pressure(force, repo)
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    pool = ThreadPoolExecutor(max_workers=1)
    pending = pool.submit(loader, repo)
    try:
        yield pending
    finally:
        pool.shutdown(wait=True)
        del pending
        release()
