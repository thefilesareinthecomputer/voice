"""voice: memory gate, model release, end-of-speech detection, and the CLI surface.
Models, microphone and speaker are faked, so no download or audio device is needed."""

from __future__ import annotations

import contextlib
import io
import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

from support import VOICE, FakeStream, TempState
from voice import calibrate, cli, listen, models, setup, shrink, speak, state

INPUT_NAME = listen.input_name  # the real one; TempState stands a stub in for it


class TestPidLock(TempState):
    def test_a_held_lock_names_its_pid(self) -> None:
        self.held(self.state / "x.pid", 4242)
        self.assertEqual(state.holder(self.state / "x.pid"), 4242)

    def test_a_pid_without_a_live_holder_is_never_returned(self) -> None:
        fd = self.held(self.state / "x.pid", 4242)
        os.close(fd)  # the process exited; the stale pid stays in the file
        self.assertEqual((self.state / "x.pid").read_text(), "4242")
        self.assertIsNone(state.holder(self.state / "x.pid"))
        self.assertIsNone(state.holder(self.state / "missing.pid"))

    def test_a_second_holder_is_refused(self) -> None:
        self.held(self.state / "x.pid", None)
        self.assertIsNone(state.hold(self.state / "x.pid"))
        self.assertIsNone(state.holder(self.state / "x.pid"))  # held, but no pid written yet

    def test_a_child_keeps_a_handed_over_lock_until_it_exits(self) -> None:
        path = self.state / "x.pid"
        lock = state.hold(path)
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], pass_fds=(lock,))
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        state.write_pid(lock, child.pid)
        os.close(lock)  # the parent is gone; the child alone holds it now
        self.assertEqual(state.holder(path), child.pid)
        child.kill()
        child.wait()
        self.assertIsNone(state.holder(path))

    def test_the_folder_and_files_are_private_and_a_symlink_is_refused(self) -> None:
        self.held(self.state / "x.pid", 1)
        self.assertEqual(self.state.stat().st_mode & 0o777, 0o700)
        self.assertEqual((self.state / "x.pid").stat().st_mode & 0o777, 0o600)
        (self.state / "link.pid").symlink_to(self.state / "elsewhere")
        with self.assertRaises(OSError):
            state.hold(self.state / "link.pid")
        self.assertFalse((self.state / "elsewhere").exists())

    def test_only_an_absolute_xdg_folder_counts(self) -> None:
        default = Path.home() / ".local" / "state"
        self.assertEqual(state.xdg({"XDG_STATE_HOME": "/srv/st"}, "XDG_STATE_HOME", ".local/state"), Path("/srv/st"))
        for value in ("", "relative/st"):
            self.assertEqual(state.xdg({"XDG_STATE_HOME": value}, "XDG_STATE_HOME", ".local/state"), default)
        self.assertEqual(state.xdg({}, "XDG_DATA_HOME", ".local/share"), Path.home() / ".local" / "share")

    def test_pid_one_or_less_is_never_returned(self) -> None:
        for pid in (1, 0, -1):
            path = self.state / f"p{pid + 5}.pid"
            self.held(path, pid)
            self.assertIsNone(state.holder(path))

    def test_a_symlinked_state_folder_is_refused(self) -> None:
        real = self.state.parent / "elsewhere"
        real.mkdir()
        self.state.symlink_to(real)
        with self.assertRaises(OSError):
            state.folder()

    def test_a_folder_left_open_by_an_older_version_is_closed(self) -> None:
        self.state.mkdir(mode=0o755)
        state.folder()
        self.assertEqual(self.state.stat().st_mode & 0o777, 0o700)


class TestModelFamily(unittest.TestCase):
    def test_every_load_pins_its_family_and_gets_a_resolved_folder(self) -> None:
        with mock.patch("mlx_audio.utils.base_load_model") as base, \
                mock.patch.object(models, "folder", side_effect=lambda r: Path("/resolved") / Path(r).name):
            models.load_stt("someone/qwen3-asr-1.7b")
            models.load_tts("/tmp/chatterbox_turbo")
        stt, tts = base.call_args_list
        # a folder, never a name mlx-audio would first try as a path under the current folder
        self.assertEqual(stt.args, ("/resolved/qwen3-asr-1.7b",))
        self.assertEqual(stt.kwargs, {"category": "stt", "model_remapping": {}, "model_type": "parakeet",
                                      "model_name_parts": [], "strict": False})
        self.assertEqual(tts.kwargs["model_type"], "kokoro")
        self.assertEqual((tts.kwargs["model_remapping"], tts.kwargs["model_name_parts"]), ({}, []))

    def test_a_missing_model_says_to_run_setup_before_anything_loads(self) -> None:
        with mock.patch("mlx_audio.utils.base_load_model") as base, \
                mock.patch.object(models, "folder", return_value=None), \
                self.assertRaises(models.ModelMissing) as caught:
            models.load_stt("mlx-community/parakeet-tdt-0.6b-v2")
        self.assertIn("voice setup", str(caught.exception))
        base.assert_not_called()

    def test_a_relative_name_is_a_repo_id_never_a_folder_in_the_current_folder(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "mlx-community" / "x").mkdir(parents=True)
            cwd = os.getcwd()
            os.chdir(tmp)
            self.addCleanup(os.chdir, cwd)
            with mock.patch("huggingface_hub.snapshot_download", side_effect=OSError("not cached")) as hub:
                self.assertIsNone(models.folder("mlx-community/x"))
            hub.assert_called_once()
            self.assertEqual(models.folder(str(Path(tmp) / "mlx-community" / "x")), Path(tmp) / "mlx-community" / "x")

    def test_the_default_models_resolve_at_their_pinned_revisions(self) -> None:
        for repo in (models.TTS_MODEL, models.STT_MODEL):
            self.assertRegex(models.REVISIONS[repo], r"^[0-9a-f]{40}$")
        with mock.patch("huggingface_hub.snapshot_download", return_value="/cache/snap") as hub:
            models.folder(models.STT_MODEL)
            models.folder("someone/other")
        self.assertEqual(hub.call_args_list[0].kwargs,
                         {"revision": models.REVISIONS[models.STT_MODEL], "local_files_only": True})
        self.assertEqual(hub.call_args_list[1].kwargs, {"revision": None, "local_files_only": True})

    def test_the_16_bit_copy_is_used_without_a_setting_and_a_setting_still_wins(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(models, "MODELS", Path(tmp)), \
                mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(models.stt_model(), models.STT_MODEL)
            (Path(tmp) / "parakeet-tdt-0.6b-v2-bf16").mkdir()
            self.assertEqual(models.stt_model(), str(Path(tmp) / "parakeet-tdt-0.6b-v2-bf16"))
            os.environ["VOICE_STT_MODEL"] = "someone/else"
            self.assertEqual(models.stt_model(), "someone/else")

    def test_voice_tts_model_names_the_speech_model_and_voice_model_still_works(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(models.tts_model(), models.TTS_MODEL)
            os.environ["VOICE_MODEL"] = "old/name"
            self.assertEqual(models.tts_model(), "old/name")
            os.environ["VOICE_TTS_MODEL"] = "new/name"
            self.assertEqual(models.tts_model(), "new/name")

    def test_a_model_that_names_another_family_still_loads_as_the_pinned_one(self) -> None:
        # Runs mlx-audio's real loader, so a library upgrade that lets config.json win again fails here.
        import mlx_audio.utils as mu

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "qwen3_asr-evil"
            folder.mkdir()
            (folder / "config.json").write_text('{"model_type": "qwen3_asr", "architecture": "qwen3_asr"}')
            with mock.patch.object(mu.importlib, "import_module", wraps=mu.importlib.import_module) as imports, \
                    contextlib.suppress(Exception):  # the empty folder fails after the family is chosen
                models.load_stt(str(folder))
        families = [c.args[0] for c in imports.call_args_list if c.args[0].startswith("mlx_audio.stt.models.")]
        self.assertEqual(families, ["mlx_audio.stt.models.parakeet"])


class TestPressure(unittest.TestCase):
    def test_critical_refuses_a_load(self) -> None:
        with mock.patch.dict(os.environ, {"VOICE_PRESSURE_LEVEL": "4"}):
            with self.assertRaises(models.MemoryPressure):
                models.check_pressure()
            models.check_pressure(force=True)  # the override loads anyway

    def test_warn_and_normal_load(self) -> None:
        for level in ("1", "2"):
            with mock.patch.dict(os.environ, {"VOICE_PRESSURE_LEVEL": level}):
                models.check_pressure()

    def test_reads_the_kernel_by_absolute_path_and_ignores_a_bad_override(self) -> None:
        out = SimpleNamespace(stdout="2\n")
        with mock.patch.dict(os.environ, {"VOICE_PRESSURE_LEVEL": "high"}), \
                mock.patch.object(models.subprocess, "run", return_value=out) as run:
            self.assertEqual(models.pressure_level(), 2)
        self.assertEqual(run.call_args.args[0][0], "/usr/sbin/sysctl")


class TestFreeMemory(unittest.TestCase):
    """A large local model resident: the free memory decides, not the pressure level."""

    VM_STAT = ("Mach Virtual Memory Statistics: (page size of 16384 bytes)\n"
               "Pages free:                                  100.\n"
               "Pages wired down:                           1000.\n"
               "Pages purgeable:                             200.\n"
               "Anonymous pages:                            3000.\n"
               "Pages occupied by compressor:                500.\n")

    @classmethod
    def setUpClass(cls) -> None:
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.model = Path(tmp.name) / "big-model"
        cls.model.mkdir()
        (cls.model / "model.safetensors").write_bytes(b"\0" * 4096)

    def check(self, free_mb: str, level: str = "4") -> None:
        with mock.patch.dict(os.environ, {"VOICE_MEMORY_AVAILABLE_MB": free_mb, "VOICE_PRESSURE_LEVEL": level}), \
                mock.patch.object(models, "biggest_process", return_value="llama-server (48G)"):
            models.check_pressure(repo=str(self.model))

    def test_critical_pressure_with_room_for_the_model_loads(self) -> None:
        self.check("1025")  # 4 KB of weights plus the 1 GB headroom fits in 1025 MB

    def test_too_little_free_memory_refuses_and_says_why_at_any_pressure(self) -> None:
        for level in ("1", "4"):
            with self.subTest(level=level), self.assertRaises(models.MemoryPressure) as caught:
                self.check("512", level)
            self.assertEqual(str(caught.exception),
                             "not enough free memory: big-model needs 1.0 GB and 0.5 GB is free. "
                             "llama-server (48G) uses the most; quit or unload it, then retry, or pass --force")

    def test_force_skips_the_measurement(self) -> None:
        with mock.patch.object(models, "available_bytes") as measure:
            models.check_pressure(force=True, repo=str(self.model))
        measure.assert_not_called()

    def test_need_is_the_weights_plus_headroom(self) -> None:
        self.assertEqual(models.needed_bytes(str(self.model)), 4096 + models.LOAD_HEADROOM)

    def test_free_memory_is_total_less_memory_used(self) -> None:
        used = (3000 - 200 + 1000 + 500) * 16384
        self.assertEqual(models.available_from_vm_stat(self.VM_STAT, 10**9), 10**9 - used)

    def test_unreadable_vm_stat_falls_back_to_the_pressure_level(self) -> None:
        for garbage in ("", "Pages free: 100.\n", self.VM_STAT.replace("Anonymous pages", "Anon")):
            with self.subTest(garbage=garbage):
                self.assertIsNone(models.available_from_vm_stat(garbage, 10**9))
        with mock.patch.dict(os.environ, {"VOICE_PRESSURE_LEVEL": "4"}), \
                mock.patch.object(models, "available_bytes", return_value=None), \
                self.assertRaisesRegex(models.MemoryPressure, "memory pressure is critical"):
            models.check_pressure(repo=str(self.model))

    def test_a_failed_reading_says_so_on_stderr(self) -> None:
        env = {k: v for k, v in os.environ.items() if k not in ("VOICE_PRESSURE_LEVEL", "VOICE_MEMORY_AVAILABLE_MB")}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(models.subprocess, "run", side_effect=OSError), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertIsNone(models.available_bytes())
        self.assertEqual(err.getvalue(),
                         "voice: free memory could not be read; using the memory-pressure level instead\n")

    def test_a_simulated_pressure_level_never_mixes_with_the_real_free_memory(self) -> None:
        with mock.patch.dict(os.environ, {"VOICE_PRESSURE_LEVEL": "4"}), \
                mock.patch.object(models.subprocess, "run") as run:
            os.environ.pop("VOICE_MEMORY_AVAILABLE_MB", None)
            self.assertIsNone(models.available_bytes())
        run.assert_not_called()

    def test_biggest_process_reads_top_and_rejects_garbage(self) -> None:
        top = SimpleNamespace(stdout="Processes: 500 total\n\nMEM  COMMAND\n48G  llama-server\n")
        with mock.patch.object(models.subprocess, "run", return_value=top) as run:
            self.assertEqual(models.biggest_process(), "llama-server (48G)")
        self.assertEqual(run.call_args.args[0][0], "/usr/bin/top")
        for out in ("", "MEM  COMMAND\n", "garbage"):
            with self.subTest(out=out), mock.patch.object(models.subprocess, "run",
                                                          return_value=SimpleNamespace(stdout=out)):
                self.assertIsNone(models.biggest_process())


class TestLoaded(unittest.TestCase):
    def test_model_is_released_after_the_block_even_on_error(self) -> None:
        loader = mock.Mock(return_value="model")
        with mock.patch.dict(os.environ, {"VOICE_PRESSURE_LEVEL": "1"}), \
                mock.patch.object(models, "release") as release, self.assertRaises(ValueError), \
                models.loaded(loader, "some/repo") as model:
            self.assertEqual(model, "model")
            raise ValueError
        loader.assert_called_once_with("some/repo")
        release.assert_called_once()

    def test_loads_offline_and_refuses_under_pressure(self) -> None:
        loader = mock.Mock()
        with mock.patch.dict(os.environ, {"VOICE_PRESSURE_LEVEL": "4"}, clear=False):
            os.environ.pop("HF_HUB_OFFLINE", None)
            with self.assertRaises(models.MemoryPressure), models.loaded(loader, "some/repo"):
                pass
        loader.assert_not_called()
        with mock.patch.dict(os.environ, {"VOICE_PRESSURE_LEVEL": "1"}), models.loaded(loader, "some/repo"):
            self.assertEqual(os.environ.get("HF_HUB_OFFLINE"), "1")


class TestEndOfSpeech(unittest.TestCase):
    loud, quiet = 0.1, 0.001

    def test_waits_for_speech_before_counting_silence(self) -> None:
        self.assertFalse(listen.end_of_speech([self.quiet] * 40, silence=1.5))

    def test_ends_after_the_pause_that_follows_speech(self) -> None:
        levels = [self.quiet] * 3 + [self.loud] * 10 + [self.quiet] * 15
        self.assertTrue(listen.end_of_speech(levels, silence=1.5))

    def test_a_short_pause_does_not_end_it(self) -> None:
        levels = [self.loud] * 10 + [self.quiet] * 5
        self.assertFalse(listen.end_of_speech(levels, silence=1.5))

    def test_soft_speech_under_the_level_does_not_count_as_the_pause(self) -> None:
        soft = listen.SPEECH_LEVEL * 0.8  # a trailing syllable: under the level, over HOLD of it
        levels = [self.quiet] * 10 + [self.loud] * 10 + [soft] * 20
        self.assertFalse(listen.end_of_speech(levels, silence=1.5))
        self.assertTrue(listen.end_of_speech(levels + [self.quiet] * 15, silence=1.5))

    def test_a_room_whose_noise_rises_and_falls_still_ends_the_turn(self) -> None:
        room = [0.004, 0.006, 0.008, 0.01] * 8  # a TV or voices: up to 2.5 times the floor
        levels = room + [self.loud] * 50 + room
        threshold = listen.speech_level(levels, listen.SPEECH_LEVEL)
        self.assertTrue(listen.end_of_speech(levels, silence=3.0, threshold=threshold))

    def test_describe_reports_levels_and_never_fails_on_an_empty_take(self) -> None:
        audio = np.concatenate([np.full(1600, 0.001, "float32"), np.full(1600, 0.1, "float32")] * 5)
        line = listen.describe(audio, 0.01)
        self.assertTrue(line.startswith("take: 1.0 s, speech level 0.0100"), line)
        self.assertIn("quiet under 0.0050", line)
        self.assertIn("loudest 0.1000", line)
        self.assertEqual(listen.describe(np.zeros(0, "float32"), 0.01), "take: empty")


class TestSpeechLevel(TempState):
    def test_the_base_level_scales_with_the_output_volume_within_limits(self) -> None:
        self.assertAlmostEqual(listen.base_level(None, None), listen.SPEECH_LEVEL)
        self.assertAlmostEqual(listen.base_level(listen.REFERENCE_VOLUME, None), listen.SPEECH_LEVEL)
        self.assertAlmostEqual(listen.base_level(75, None), listen.SPEECH_LEVEL * 1.5)
        self.assertAlmostEqual(listen.base_level(0, None), listen.SPEECH_LEVEL * 0.5)
        self.assertAlmostEqual(listen.base_level(100, None), listen.SPEECH_LEVEL * 2.0)

    def test_a_calibrated_microphone_starts_from_its_saved_level_and_volume(self) -> None:
        listen.save_calibration("Brio", 0.004, 40)
        self.assertAlmostEqual(listen.base_level(40, "Brio"), 0.004)
        self.assertAlmostEqual(listen.base_level(60, "Brio"), 0.006)
        self.assertAlmostEqual(listen.base_level(40, "Built-in"), listen.SPEECH_LEVEL * 0.8)
        self.assertEqual(listen.CALIBRATION.stat().st_mode & 0o777, 0o600)

    def test_a_damaged_calibration_file_falls_back_to_the_defaults(self) -> None:
        state.folder()
        for text in ("not json", "[1, 2]", '{"Brio": {"level": -1, "volume": 40}}', '{"Brio": {"level": "x"}}',
                     '{"Brio": {"level": Infinity, "volume": 40}}', '{"Brio": {"level": true, "volume": 40}}',
                     '{"Brio": {"level": 2, "volume": 40}}', '{"Brio": {"level": 1' + "0" * 400 + ', "volume": 40}}',
                     '{"Brio": {"level": 0.004, "volume": 400}}'):
            listen.CALIBRATION.write_text(text)
            self.assertAlmostEqual(listen.base_level(None, "Brio"), listen.SPEECH_LEVEL)

    def test_room_noise_raises_the_level_once_measured(self) -> None:
        noise = [0.02] * listen.NOISE_FRAMES
        self.assertAlmostEqual(listen.speech_level(noise, 0.01), 0.02 * listen.NOISE_MARGIN)
        self.assertAlmostEqual(listen.speech_level(noise[:-1], 0.01), 0.01)
        self.assertAlmostEqual(listen.speech_level([0.001] * 20, 0.005), 0.005)  # a quiet room keeps the base

    def test_speech_in_a_noisy_room_ends_after_the_pause(self) -> None:
        levels = [0.02] * 10 + [0.2] * 10 + [0.02] * 15
        threshold = listen.speech_level(levels, listen.SPEECH_LEVEL)
        self.assertTrue(listen.end_of_speech(levels, 1.5, threshold))
        room = [0.02] * 30
        self.assertFalse(listen.end_of_speech(room, 1.5, listen.speech_level(room, listen.SPEECH_LEVEL)))  # no speech


class TestOutputVolume(unittest.TestCase):
    def test_output_volume_reads_the_setting_and_treats_muted_as_unknown(self) -> None:
        def run(out: str):
            return SimpleNamespace(stdout=out)
        with mock.patch.object(listen.subprocess, "run", return_value=run(
                "output volume:38, input volume:78, alert volume:100, output muted:false")):
            self.assertEqual(listen.output_volume(), 38)
        with mock.patch.object(listen.subprocess, "run", return_value=run(
                "output volume:38, input volume:78, alert volume:100, output muted:true")):
            self.assertIsNone(listen.output_volume())
        with mock.patch.object(listen.subprocess, "run", side_effect=OSError):
            self.assertIsNone(listen.output_volume())


def level(rms: float, seconds: float) -> np.ndarray:
    return np.full(int(listen.RATE * seconds), rms, "float32")


class TestCalibrate(TempState):
    # Answers, in prompt order: Enter starts, s skips, q finishes the spots. Every run here
    # starts the room and the first spot, and ends the spots with q unless it says otherwise.
    def calibrate(self, answers: list[str], takes: list[np.ndarray]) -> tuple[int, str]:
        """Run `voice calibrate` in a terminal with the microphone, sounds, model and volume faked."""
        with mock.patch("sys.stdin", mock.Mock(isatty=lambda: True)), \
                mock.patch("builtins.input", side_effect=answers), \
                mock.patch.object(models, "loaded", return_value=contextlib.nullcontext("model")), \
                mock.patch.object(listen, "record", side_effect=takes), \
                mock.patch.object(listen, "cue"), \
                mock.patch.object(listen, "transcribe_with", return_value=calibrate.SENTENCE), \
                mock.patch.object(listen, "input_name", return_value="Brio"), \
                mock.patch.object(listen, "output_volume", return_value=40), \
                mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            code = calibrate.run()
        return code, err.getvalue()

    def test_a_clear_voice_is_rated_good_and_saved_for_the_microphone(self) -> None:
        code, out = self.calibrate(["", "", "q", "s", "s"], [level(0.002, 3), level(0.05, 2)])
        self.assertEqual(code, 0)
        self.assertIn("Good: 28 dB above the room, heard every word.", out)
        self.assertNotIn("To hear you better", out)
        saved = listen.calibrations()["Brio"]
        self.assertAlmostEqual(saved["level"], 0.01)  # halfway between room and voice, in decibels
        self.assertEqual(saved["volume"], 40)

    def test_every_prompt_says_press_enter_to_start(self) -> None:
        _, out = self.calibrate(["", "", "q", "s", "s"], [level(0.002, 3), level(0.05, 2)])
        prompts = [line for line in out.splitlines() if "Enter" in line]
        self.assertEqual(len(prompts), 5)
        self.assertTrue(all(line.endswith("Press Enter to start.") for line in prompts))

    def test_the_quietest_usable_spot_sets_the_level(self) -> None:
        takes = [level(0.002, 3), level(0.05, 2), level(0.0128, 2)]
        code, out = self.calibrate(["", "", "s", "", "q", "s", "s"], takes)  # skips the second spot
        self.assertIn("Spot 3 of 4: across the room.", out)
        self.assertEqual(code, 0)
        self.assertAlmostEqual(listen.calibrations()["Brio"]["level"], (0.0128 * 0.002) ** 0.5)

    def test_a_voice_too_close_to_the_room_is_not_saved(self) -> None:
        code, out = self.calibrate(["", "", "q", "s", "s"], [level(0.002, 3), level(0.005, 2)])
        self.assertEqual(code, 1)
        self.assertIn("Too quiet", out)
        self.assertIn("System Settings > Sound > Input", out)
        self.assertIn("Not saved", out)
        self.assertEqual(listen.calibrations(), {})

    def test_noise_that_rises_and_falls_gets_the_headset_advice(self) -> None:
        changing = np.concatenate([level(0.002, 0.5), level(0.05, 0.5)] * 3)
        takes = [level(0.002, 3), level(0.05, 2), changing, level(0.08, 2)]
        code, out = self.calibrate(["", "", "q", "", "", "s"], takes)
        self.assertEqual(code, 0)
        self.assertIn("rises and falls", out)
        self.assertAlmostEqual(listen.calibrations()["Brio"]["level"], 0.01)  # from the usual room only

    def test_steady_noise_is_measured_and_set_aside(self) -> None:
        takes = [level(0.002, 3), level(0.05, 2), level(0.01, 3), level(0.2, 2)]
        _, out = self.calibrate(["", "", "q", "", "", "s"], takes)
        self.assertIn("This noise is steady", out)

    def test_short_sounds_and_words_are_measured_side_by_side_and_saved(self) -> None:
        rng = np.random.default_rng(0)
        quiet = level(0.0, 1)

        def burst(sound: np.ndarray) -> np.ndarray:
            return np.concatenate([quiet, sound.astype("float32"), quiet])
        time = np.arange(int(listen.RATE * 0.3)) / listen.RATE
        cough = burst(rng.normal(0, 0.1, len(time)))  # noise: no pitch
        word = burst(0.1 * np.sin(2 * np.pi * 150 * time))  # a vowel-like tone at 150 Hz
        sounds, words = len(calibrate.NOISES), len(calibrate.WORDS)
        takes = [level(0.002, 3), level(0.05, 2)] + [cough] * (sounds - 1) + [word] * words
        answers = ["", "", "q", "s", ""] + ["s"] + [""] * (sounds - 1 + words)  # skips the cough prompt
        code, out = self.calibrate(answers, takes)
        saved = json.loads((self.state / "sound-events.json").read_text())
        self.assertEqual(code, 0)
        self.assertNotIn("cough", saved["sounds"])
        self.assertAlmostEqual(saved["sounds"]["clap"]["length"], 0.3, delta=0.04)
        self.assertLess(saved["sounds"]["clap"]["voicing"], 0.5)
        self.assertGreater(saved["words"]["hey"]["voicing"], 0.9)
        self.assertRegex(out, r"clap +0\.30 s +\d+ dB +0\.\d\d")
        self.assertIn("voicing tell the sounds from the words.", out)  # loudness too, in this fake

    def test_a_missed_sound_can_be_tried_again(self) -> None:
        takes = [level(0.002, 3), level(0.05, 2), level(0.0, 3), level(0.05, 0.5)]
        answers = ["", "", "q", "s", "", ""] + ["s"] * (len(calibrate.NOISES) - 1 + len(calibrate.WORDS))
        answers.insert(6, "")  # Enter on "Heard nothing ... Try again"
        _, out = self.calibrate(answers, takes)
        self.assertIn("Heard nothing above the room. Try again:", out)
        saved = json.loads((self.state / "sound-events.json").read_text())
        self.assertIn("cough", saved["sounds"])

    def test_an_unreadable_microphone_stops_before_recording_or_saving(self) -> None:
        with mock.patch("sys.stdin", mock.Mock(isatty=lambda: True)), \
                mock.patch.object(listen, "record") as record, \
                mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            self.assertEqual(calibrate.run(), 1)  # TempState reads the name as None
        record.assert_not_called()
        self.assertIn("No microphone found", err.getvalue())
        self.assertEqual(listen.calibrations(), {})

    def test_state_writes_stay_in_the_state_folder_and_leave_no_temporary_file(self) -> None:
        with self.assertRaises(ValueError):
            state.write(self.state.parent / "elsewhere.json", "{}")
        state.write(self.state / "x.json", "{}")
        self.assertEqual(sorted(p.name for p in self.state.iterdir()), ["x.json"])

    def test_a_microphone_name_drops_characters_a_terminal_would_act_on(self) -> None:
        sd = mock.Mock(query_devices=mock.Mock(return_value={"name": "Pods\x1b[2J\n"}))
        self.assertEqual(INPUT_NAME(sd), "Pods[2J")

    def test_a_sound_below_the_room_is_reported_as_nothing(self) -> None:
        self.assertEqual(calibrate.event(level(0.001, 3), 0.006)["length"], 0.0)


class TestTranscribe(unittest.TestCase):
    def test_transcribes_through_the_configured_model_and_releases_it(self) -> None:
        model = mock.Mock()
        model.generate.return_value = SimpleNamespace(text="  hello there ")
        loader = mock.Mock(return_value=model)
        env = {"VOICE_PRESSURE_LEVEL": "1", "VOICE_STT_MODEL": "fake/stt"}
        with mock.patch.dict(os.environ, env), \
                mock.patch.object(models, "load_stt", loader), \
                mock.patch.object(models, "release") as release:
            text = listen.transcribe(np.zeros(1600, dtype="float32"))
        self.assertEqual(text, "hello there")
        loader.assert_called_once_with("fake/stt")
        release.assert_called_once()

    def test_empty_audio_loads_nothing(self) -> None:
        with mock.patch.object(models, "load_stt") as loader:
            self.assertEqual(listen.transcribe(np.zeros(0, dtype="float32")), "")
        loader.assert_not_called()

    def test_run_loads_while_recording_then_prints_copies_and_releases(self) -> None:
        model = mock.Mock()
        model.generate.return_value = SimpleNamespace(text="dictated text")
        order: list[str] = []
        load = mock.Mock(side_effect=lambda repo: order.append("load") or model)
        record = mock.Mock(side_effect=lambda *a: order.append("record") or np.ones(10, dtype="float32"))
        with mock.patch.dict(os.environ, {"VOICE_PRESSURE_LEVEL": "1"}), \
                mock.patch.object(models, "require"), \
                mock.patch.object(models, "load_stt", load), \
                mock.patch.object(listen, "record", record), \
                mock.patch.object(listen, "copy") as copy, \
                mock.patch.object(models, "release") as release, \
                mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            self.assertEqual(listen.run(), 0)
        self.assertEqual(out.getvalue().strip(), "dictated text")
        copy.assert_called_once_with("dictated text")
        self.assertEqual(sorted(order), ["load", "record"])  # both ran, the load on its own thread
        release.assert_called_once()

    def test_run_checks_the_model_is_there_before_recording(self) -> None:
        with mock.patch.object(models, "require", side_effect=models.ModelMissing("run `voice setup` first")), \
                mock.patch.object(listen, "record") as record, self.assertRaises(models.ModelMissing):
            listen.run()
        record.assert_not_called()


class TestToggle(TempState):
    def setUp(self) -> None:
        super().setUp()
        patcher = mock.patch.object(models, "require")  # the model is never on a test machine
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_first_press_starts_an_isolated_detached_recorder_that_holds_the_lock(self) -> None:
        with mock.patch.dict(os.environ, {"VOICE_PRESSURE_LEVEL": "1"}), \
                mock.patch.object(listen.subprocess, "Popen", return_value=SimpleNamespace(pid=4242)) as popen, \
                mock.patch.object(listen.os, "kill") as kill:
            self.assertEqual(listen.toggle(1800.0, True, False), 0)
        argv, opts = popen.call_args.args[0], popen.call_args.kwargs
        # -I: the child never imports from the folder the shortcut ran in, or from PYTHONPATH
        self.assertEqual(argv[:6], [sys.executable, "-I", "-m", "voice.cli", "listen", "--until-stopped"])
        self.assertEqual(argv[6], str(opts["pass_fds"][0]))  # the child is told which descriptor is the lock
        self.assertEqual(opts["cwd"], self.state)
        self.assertTrue(opts["start_new_session"])
        # The child writes its own pid once its handler is in; a SIGUSR1 before that would kill it.
        self.assertEqual(listen.PIDFILE.read_text(), "")
        kill.assert_not_called()

    def test_second_press_signals_the_running_recorder(self) -> None:
        self.held(listen.PIDFILE, 4242)
        with mock.patch.object(listen.subprocess, "Popen") as popen, \
                mock.patch.object(listen.os, "kill") as kill:
            self.assertEqual(listen.toggle(1800.0, True, False), 0)
        kill.assert_called_once_with(4242, listen.signal.SIGUSR1)
        popen.assert_not_called()

    def test_a_recorder_that_exits_as_the_press_lands_is_not_an_error(self) -> None:
        self.held(listen.PIDFILE, 4242)
        with mock.patch.object(listen.os, "kill", side_effect=ProcessLookupError):
            self.assertEqual(listen.toggle(1800.0, True, False), 0)

    def test_a_press_while_the_recorder_is_starting_does_nothing(self) -> None:
        self.held(listen.PIDFILE, None)
        with mock.patch.dict(os.environ, {"VOICE_PRESSURE_LEVEL": "1"}), \
                mock.patch.object(listen.subprocess, "Popen") as popen, \
                mock.patch.object(listen.os, "kill") as kill:
            self.assertEqual(listen.toggle(1800.0, True, False), 0)
        kill.assert_not_called()
        popen.assert_not_called()

    def test_a_stale_pid_is_never_signalled_and_a_new_recorder_starts(self) -> None:
        state.folder()
        listen.PIDFILE.write_text("4242")  # left by a recorder that was killed; nobody holds the lock
        with mock.patch.dict(os.environ, {"VOICE_PRESSURE_LEVEL": "1"}), \
                mock.patch.object(listen.subprocess, "Popen", return_value=SimpleNamespace(pid=5151)) as popen, \
                mock.patch.object(listen.os, "kill") as kill:
            listen.toggle(1800.0, True, False)
        kill.assert_not_called()
        popen.assert_called_once()

    def test_background_recording_copies_releases_the_lock_and_keeps_the_transcript_out_of_notifications(self):
        notes: list[tuple[str, str]] = []
        lock = self.held(listen.PIDFILE, None)  # as toggle hands it over: held, no pid yet
        handler = {}

        def record(*args, on_open=None, base=None):
            self.assertIn(listen.signal.SIGUSR1, handler)  # the pid goes out only once a press can't kill it
            self.assertEqual(state.holder(listen.PIDFILE), os.getpid())  # held while it records
            self.assertEqual(cue.call_args_list, [])  # no start sound before the microphone is open
            on_open()
            return np.ones(10, dtype="float32")

        with mock.patch.object(listen, "record", side_effect=record) as recorder, \
                mock.patch.object(listen, "transcribe",
                                  side_effect=lambda *a, **kw: self.assertIsNone(state.holder(listen.PIDFILE))
                                  or "walked and talked"), \
                mock.patch.object(listen, "copy") as copy, \
                mock.patch.object(listen, "cue") as cue, \
                mock.patch.object(listen, "notify", side_effect=lambda t, m: notes.append((t, m))), \
                mock.patch.object(listen.signal, "signal", side_effect=handler.__setitem__), \
                mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            self.assertEqual(listen.run_until_stopped(1800.0, True, False, lock_fd=lock), 0)
        self.assertNotIn("walked and talked", out.getvalue())  # stdout is the log file; no transcript on disk
        self.assertIsNone(recorder.call_args.args[1])  # no silence cutoff in toggle mode
        copy.assert_called_once_with("walked and talked")
        self.assertEqual([c.args[0] for c in cue.call_args_list], ["start", "stop"])
        self.assertEqual(notes[0][0], "voice: listening")
        self.assertEqual(notes[-1], ("voice: copied", "3 words"))
        for _, message in notes:  # macOS keeps notification text in its own database
            self.assertNotIn("walked", message)

    def stop_take(self, audio, transcribed="some words", **kwargs):
        """One background take with the sounds, notifications and clipboard faked; returns
        (exit code, notifications, the transcribe mock)."""
        notes: list[tuple[str, str]] = []

        def record(*args, on_open=None, base=None):
            on_open()
            return audio

        with mock.patch.object(listen, "record", side_effect=record), \
                mock.patch.object(listen, "transcribe", side_effect=kwargs.pop("transcribe", None),
                                  return_value=transcribed) as transcribe, \
                mock.patch.object(listen, "copy", return_value=kwargs.pop("copied", True)), \
                mock.patch.object(listen, "cue") as self.cues, \
                mock.patch.object(listen, "notify", side_effect=lambda t, m: notes.append((t, m))), \
                mock.patch.object(listen.signal, "signal"):
            code = listen.run_until_stopped(1800.0, True, False, **kwargs)
        return code, notes, transcribe

    def test_a_silent_take_never_loads_the_model_and_an_all_zero_one_points_at_the_microphone(self):
        _, notes, transcribe = self.stop_take(np.full(16000, 0.001, dtype="float32"))
        transcribe.assert_not_called()
        self.assertEqual(notes[-1], ("voice: nothing heard", "No speech was recognized."))
        _, notes, transcribe = self.stop_take(np.zeros(16000, dtype="float32"))
        transcribe.assert_not_called()
        self.assertIn("Microphone", notes[-1][1])

    def test_critical_pressure_at_the_stop_waits_then_keeps_the_take(self):
        levels = iter([4, 4, 1])
        with mock.patch.object(models, "pressure_level", side_effect=lambda: next(levels)), \
                mock.patch.object(models, "available_bytes", return_value=None), \
                mock.patch.object(listen.time, "sleep") as sleep:
            code, notes, transcribe = self.stop_take(np.ones(16000, dtype="float32"))
        self.assertEqual(code, 0)
        self.assertIn("voice: waiting for memory", [t for t, _ in notes])
        sleep.assert_called()
        self.assertTrue(transcribe.call_args.kwargs.get("force") or transcribe.call_args.args[1])
        self.assertEqual(notes[-1], ("voice: copied", "2 words"))

    def test_takes_transcribe_one_at_a_time(self):
        def transcribe(audio, force=False):
            self.assertIsNone(state.hold(listen.TRANSCRIBING))  # held by this take while it transcribes
            return "one at a time"

        code, notes, _ = self.stop_take(np.ones(16000, dtype="float32"), transcribe=transcribe)
        self.assertEqual(code, 0)
        self.assertIsNotNone(state.hold(listen.TRANSCRIBING))  # released afterwards

    def test_a_failure_notification_and_the_log_hold_no_error_text(self):
        # The notification names the log, and the log (stderr of the background half) gets
        # the error's type and stack but never its message, which could quote the take.
        notes: list[tuple[str, str]] = []
        log = io.StringIO()
        with mock.patch.object(listen, "record", side_effect=lambda *a, **k: np.ones(10, dtype="float32")), \
                mock.patch.object(listen, "transcribe", side_effect=RuntimeError("the dictated words")), \
                mock.patch.object(listen, "cue"), \
                mock.patch.object(listen, "notify", side_effect=lambda t, m: notes.append((t, m))), \
                mock.patch.object(listen.signal, "signal"), contextlib.redirect_stderr(log):
            code = listen.run_until_stopped(1800.0, True, False)
        self.assertEqual(code, 1)
        self.assertEqual(notes[-1][0], "voice: failed")
        self.assertIn(str(listen.LOG), notes[-1][1])
        self.assertNotIn("dictated", notes[-1][1])
        self.assertIn("RuntimeError", log.getvalue())
        self.assertNotIn("dictated", log.getvalue())

    def test_a_failed_copy_is_reported(self):
        _, notes, _ = self.stop_take(np.ones(16000, dtype="float32"), copied=False)
        self.assertEqual(notes[-1][0], "voice: copy failed")

    def test_a_missing_model_is_named_in_a_notification(self):
        missing = models.ModelMissing("x is not on this machine; run `voice setup` first")
        _, notes, _ = self.stop_take(np.ones(16000, dtype="float32"), transcribe=missing)
        self.assertEqual(notes[-1][0], "voice: model missing")
        self.assertIn("voice setup", notes[-1][1])

    def test_the_background_half_refuses_a_descriptor_that_is_not_its_lock(self):
        with tempfile.TemporaryFile() as other, self.assertRaises(SystemExit):
            listen.run_until_stopped(1800.0, True, False, lock_fd=other.fileno())

    def test_preload_starts_loading_before_the_recording(self):
        order: list[str] = []
        model = mock.Mock()
        model.generate.return_value = SimpleNamespace(text="early load")

        @contextlib.contextmanager
        def loading(*args):
            order.append("load")
            yield SimpleNamespace(result=lambda: model)

        with mock.patch.object(models, "loading", side_effect=loading):
            code, notes, transcribe = self.stop_take(np.ones(16000, dtype="float32"), preload=True)
        self.assertEqual(order, ["load"])
        transcribe.assert_not_called()  # the preloaded model transcribes
        self.assertEqual(notes[-1], ("voice: copied", "2 words"))

    def test_a_refused_start_is_heard_and_seen(self):
        notes: list[tuple[str, str]] = []
        with mock.patch.dict(os.environ, {"VOICE_PRESSURE_LEVEL": "4"}), \
                mock.patch.object(models, "require"), \
                mock.patch.object(listen.subprocess, "Popen") as popen, \
                mock.patch.object(listen, "cue") as cue, \
                mock.patch.object(listen, "notify", side_effect=lambda t, m: notes.append((t, m))):
            self.assertEqual(listen.toggle(1800.0, True, False), 3)
        popen.assert_not_called()
        cue.assert_called_once_with("error")
        self.assertEqual(notes[-1][0], "voice: not started")
        # Pressure is checked first, so pin it to normal here or the machine's own level decides.
        with mock.patch.dict(os.environ, {"VOICE_PRESSURE_LEVEL": "1"}), \
                mock.patch.object(models, "require", side_effect=models.ModelMissing("run `voice setup` first")), \
                mock.patch.object(listen.subprocess, "Popen") as popen, \
                mock.patch.object(listen, "cue"), \
                mock.patch.object(listen, "notify", side_effect=lambda t, m: notes.append((t, m))):
            self.assertEqual(listen.toggle(1800.0, True, False), 4)
        popen.assert_not_called()
        self.assertIn("voice setup", notes[-1][1])

    def test_a_start_refused_for_memory_names_the_holder_and_the_next_step(self):
        notes: list[tuple[str, str]] = []
        with mock.patch.dict(os.environ, {"VOICE_MEMORY_AVAILABLE_MB": "512"}), \
                mock.patch.object(models, "stt_model", return_value=models.STT_MODEL), \
                mock.patch.object(models, "needed_bytes", return_value=3 * 2**30), \
                mock.patch.object(models, "biggest_process", return_value="ollama (40G)"), \
                mock.patch.object(listen.subprocess, "Popen") as popen, \
                mock.patch.object(listen, "cue"), \
                mock.patch.object(listen, "notify", side_effect=lambda t, m: notes.append((t, m))):
            self.assertEqual(listen.toggle(1800.0, True, False), 3)
        popen.assert_not_called()
        self.assertEqual(notes, [("voice: not started",
                                  "Not enough free memory: parakeet-tdt-0.6b-v2 needs 3.0 GB and 0.5 GB is free. "
                                  "ollama (40G) uses the most; quit or unload it, or run `voice shrink` for a "
                                  "smaller model, then retry, or pass --force.")])

    def test_notify_never_waits_for_osascript(self):
        with mock.patch.object(listen.subprocess, "run", side_effect=AssertionError("blocking")), \
                mock.patch.object(listen.subprocess, "Popen") as popen:
            listen.notify("voice: t", "m")
        self.assertEqual(popen.call_args.args[0][0], "/usr/bin/osascript")

    def test_a_key_press_does_not_import_numpy(self):
        probe = "import sys; from voice import listen; print('numpy' in sys.modules)"
        result = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True)
        self.assertEqual(result.stdout.strip(), "False", result.stderr)

    def _stop_with_paste(self, pasted: bool) -> tuple[mock.Mock, list[tuple[str, str]]]:
        notes: list[tuple[str, str]] = []
        with mock.patch.object(listen, "record", return_value=np.ones(10, dtype="float32")), \
                mock.patch.object(listen, "transcribe", return_value="to the cursor"), \
                mock.patch.object(listen, "copy") as copy, \
                mock.patch.object(listen, "paste", return_value=pasted) as paste, \
                mock.patch.object(listen, "cue"), \
                mock.patch.object(listen, "notify", side_effect=lambda t, m: notes.append((t, m))), \
                mock.patch.object(listen.signal, "signal"):
            self.assertEqual(listen.run_until_stopped(1800.0, True, False, paste_too=True), 0)
        copy.assert_called_once_with("to the cursor")
        paste.assert_called_once()
        return copy, notes

    def test_paste_keeps_the_text_on_the_clipboard_and_says_so(self) -> None:
        _, notes = self._stop_with_paste(pasted=True)
        self.assertEqual(notes[-1], ("voice: pasted", "3 words"))

    def test_a_blocked_paste_leaves_the_text_on_the_clipboard_and_urges_no_grant(self) -> None:
        _, notes = self._stop_with_paste(pasted=False)
        self.assertEqual(notes[-1],
                         ("voice: copied, paste blocked", "The text is on the clipboard. See README: --paste."))

    def test_paste_flag_reaches_the_background_recorder(self) -> None:
        with mock.patch.dict(os.environ, {"VOICE_PRESSURE_LEVEL": "1"}), \
                mock.patch.object(listen.subprocess, "Popen", return_value=SimpleNamespace(pid=4242)) as popen:
            listen.toggle(1800.0, True, False, paste_too=True)
        self.assertIn("--paste", popen.call_args.args[0])

    def test_macos_tools_run_by_absolute_path_never_through_path(self) -> None:
        with mock.patch.object(listen.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as run, \
                mock.patch.object(listen.subprocess, "Popen") as popen:
            listen.copy("x")
            listen.paste()
            listen.notify("voice: t", "m")
            listen.cue("start")
        programs = [c.args[0][0] for c in run.call_args_list + popen.call_args_list]
        self.assertEqual(programs, ["/usr/bin/osascript"] * 3 + ["/usr/bin/afplay"])

    def test_a_transcript_goes_on_the_clipboard_marked_concealed_through_stdin(self) -> None:
        # Clipboard-history apps skip an item marked org.nspasteboard.ConcealedType (nspasteboard.org).
        secret = "the dictated words"
        with mock.patch.object(listen.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as run:
            listen.copy(secret)
        (call,) = run.call_args_list
        argv, opts = call.args[0], call.kwargs
        self.assertEqual(argv[:3], ["/usr/bin/osascript", "-l", "JavaScript"])
        self.assertIn("org.nspasteboard.ConcealedType", " ".join(argv))
        self.assertNotIn(secret, " ".join(argv))  # never in argv, where ps shows it
        self.assertEqual(opts["input"], secret)

    def test_a_failed_concealed_copy_falls_back_to_pbcopy(self) -> None:
        with mock.patch.object(listen.subprocess, "run", return_value=SimpleNamespace(returncode=1)) as run:
            listen.copy("words")
        self.assertEqual([c.args[0][0] for c in run.call_args_list], ["/usr/bin/osascript", "/usr/bin/pbcopy"])
        self.assertEqual(run.call_args_list[-1].kwargs["input"], "words")

    def test_record_stops_when_told_and_ignores_silence_when_none(self) -> None:
        reads = {"n": 0}

        def stop() -> bool:
            reads["n"] += 1
            return reads["n"] > 30  # three seconds of quiet, well past any silence cutoff

        fake = SimpleNamespace(InputStream=FakeStream)
        with mock.patch.dict(sys.modules, {"sounddevice": fake}):
            audio = listen.record(1800.0, None, stop)
        self.assertEqual(len(audio), 30 * int(listen.RATE * listen.FRAME))

    def test_record_reports_the_first_speech_once(self) -> None:
        class Loud(FakeStream):
            def read(self, n: int):
                return np.full((n, 1), 0.5, dtype="float32"), False

        for stream, expected in ((FakeStream, 0), (Loud, 1)):
            spoke: list[int] = []
            fake = SimpleNamespace(InputStream=stream)
            with mock.patch.dict(sys.modules, {"sounddevice": fake}):
                listen.record(1.0, None, base=0.01, on_speech=lambda found=spoke: found.append(1))
            self.assertEqual(len(spoke), expected, stream.__name__)


class TestChunking(unittest.TestCase):
    def test_long_audio_is_chunked_only_where_the_model_supports_it(self) -> None:
        calls: list[dict] = []

        class Chunky:
            def generate(self, audio, *, chunk_duration=None):
                calls.append({"chunk_duration": chunk_duration})
                return SimpleNamespace(text="ok")

        class Plain:
            def generate(self, audio):
                calls.append({})
                return SimpleNamespace(text="ok")

        long = np.zeros(int(listen.RATE * (listen.CHUNK_SECONDS + 1)), dtype="float32")
        listen.transcribe_with(Chunky(), long)
        listen.transcribe_with(Plain(), long)
        listen.transcribe_with(Chunky(), long[: listen.RATE])
        self.assertEqual(calls, [{"chunk_duration": listen.CHUNK_SECONDS}, {}, {"chunk_duration": None}])


class TestLoading(unittest.TestCase):
    def test_background_load_is_released_even_on_error(self) -> None:
        loader = mock.Mock(return_value="model")
        with mock.patch.dict(os.environ, {"VOICE_PRESSURE_LEVEL": "1"}), \
                mock.patch.object(models, "release") as release, self.assertRaises(ValueError), \
                models.loading(loader, "some/repo") as pending:
            self.assertEqual(pending.result(), "model")
            raise ValueError
        release.assert_called_once()

    def test_refuses_before_loading_under_pressure(self) -> None:
        loader = mock.Mock()
        with mock.patch.dict(os.environ, {"VOICE_PRESSURE_LEVEL": "4"}), \
                self.assertRaises(models.MemoryPressure), models.loading(loader, "some/repo"):
            pass
        loader.assert_not_called()


class TestSpeak(TempState):
    def test_holds_the_lock_while_it_speaks_and_releases_it_after(self) -> None:
        def play(*args) -> None:
            self.assertEqual(state.holder(speak.PIDFILE), os.getpid())

        with mock.patch.object(speak, "play", side_effect=play) as player, mock.patch("signal.signal"):
            self.assertEqual(speak.run("hello"), 0)
        player.assert_called_once_with("hello", False, None, None, None, None)
        self.assertIsNone(state.holder(speak.PIDFILE))

    def test_stop_signals_only_a_live_speaker(self) -> None:
        state.folder()
        speak.PIDFILE.write_text("4242")  # stale: its speaker is gone, and the pid may be anything now
        with mock.patch.object(speak.os, "kill") as kill:
            speak.run(None, stop=True)
        kill.assert_not_called()
        self.held(speak.PIDFILE, 4242)
        with mock.patch.object(speak.os, "kill") as kill:
            speak.run(None, stop=True)
        kill.assert_called_once_with(4242, speak.signal.SIGTERM)

    def test_flag_beats_environment_beats_default_and_accent_follows_the_voice(self) -> None:
        with mock.patch.dict(os.environ, {"VOICE_NAME": "am_michael", "VOICE_SPEED": "1.2"}):
            self.assertEqual(speak.settings(), ("am_michael", 1.2, "a"))
            self.assertEqual(speak.settings("bf_emma", 0.9), ("bf_emma", 0.9, "b"))
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(speak.settings(), ("am_onyx", 1.3, "a"))

    def test_a_voice_can_be_named_by_its_short_name(self) -> None:
        listed = ["af_heart", "am_fenrir", "am_santa", "bf_emma", "em_santa"]
        with mock.patch.object(speak, "voices", return_value=listed):
            with mock.patch.dict(os.environ, {"VOICE_NAME": "fenrir"}, clear=True):
                self.assertEqual(speak.settings(), ("am_fenrir", speak.DEFAULT_SPEED, "a"))
                self.assertEqual(speak.settings("Emma"), ("bf_emma", speak.DEFAULT_SPEED, "b"))
            with mock.patch.dict(os.environ, {"VOICE_NAME": "santa"}, clear=True), \
                    self.assertRaises(SystemExit) as caught:
                speak.settings()
            self.assertIn("am_santa or em_santa", str(caught.exception))
            with mock.patch.dict(os.environ, {"VOICE_NAME": "em_santa"}, clear=True):
                self.assertEqual(speak.settings()[2], "a")  # every voice reads English
            with mock.patch.dict(os.environ, {"VOICE_NAME": "nobody"}, clear=True):
                self.assertEqual(speak.settings()[0], "nobody")  # voice_file reports it
            # a blend resolves each name and reads with its first voice's pronunciation
            self.assertEqual(speak.settings("emma, heart,fenrir"),
                             ("bf_emma,af_heart,am_fenrir", speak.DEFAULT_SPEED, "b"))

    def test_a_voice_plays_from_the_loaded_models_own_folder_and_nowhere_else(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "voices").mkdir()
            (Path(tmp) / "voices" / "bf_emma.safetensors").write_bytes(b"")
            model = mock.Mock()
            model.generate.return_value = []

            @contextlib.contextmanager
            def loaded(*args):
                yield model

            with mock.patch.dict(os.environ, {"VOICE_MODEL": tmp}), \
                    mock.patch.dict(sys.modules, {"sounddevice": mock.Mock()}), \
                    mock.patch.object(models, "loaded", loaded):
                self.assertEqual(speak.voices(), ["bf_emma"])
                speak.play("hello", voice="bf_emma")
                for name in ("af_missing", "../voices/bf_emma", "/etc/x.safetensors",
                             "bf_emma,af_missing", "bf_emma,", "bf_emma,/etc/x.safetensors"):
                    with self.assertRaises(SystemExit) as caught:
                        speak.play("hello", voice=name)
                    self.assertIn("no voice named", str(caught.exception))
                # Kokoro averages comma-separated files, so a repeated name weighs more
                self.assertEqual(speak.voice_file("bf_emma,bf_emma"),
                                 ",".join([str(Path(tmp) / "voices" / "bf_emma.safetensors")] * 2))
                speak.voice_file(",".join(["bf_emma"] * speak.MAX_BLEND))
                with self.assertRaises(SystemExit) as caught:
                    speak.voice_file(",".join(["bf_emma"] * (speak.MAX_BLEND + 1)))
                self.assertIn("at most 16 names", str(caught.exception))
        kwargs = model.generate.call_args.kwargs
        # a path, so mlx-audio neither falls back to its own default repo nor tries a download
        self.assertEqual(kwargs["voice"], str(Path(tmp) / "voices" / "bf_emma.safetensors"))
        self.assertEqual(kwargs["lang_code"], "b")
        model.generate.assert_called_once()
        with tempfile.TemporaryDirectory(suffix=",x") as tmp, \
                mock.patch.dict(os.environ, {"VOICE_MODEL": tmp}):
            (Path(tmp) / "voices").mkdir()
            (Path(tmp) / "voices" / "bf_emma.safetensors").write_bytes(b"")
            self.assertTrue(speak.voice_file("bf_emma").endswith("bf_emma.safetensors"))
            with self.assertRaises(SystemExit) as caught:
                speak.voice_file("bf_emma,bf_emma")
            self.assertIn("can't blend", str(caught.exception))

    def test_a_bad_speed_setting_is_a_clear_error(self) -> None:
        with mock.patch.dict(os.environ, {"VOICE_SPEED": "fast"}), self.assertRaises(SystemExit) as caught:
            speak.settings()
        self.assertIn("VOICE_SPEED", str(caught.exception))

    def test_empty_text_plays_nothing(self) -> None:
        with mock.patch.object(speak, "play") as play:
            self.assertEqual(speak.run("   "), 0)
        play.assert_not_called()

    def test_the_next_sentence_is_made_while_the_last_one_plays(self) -> None:
        events: list[str] = []

        def generate(*args, **kwargs):
            for n in (1, 2, 3):
                events.append(f"made {n}")
                yield SimpleNamespace(audio=n, sample_rate=24000)

        model = SimpleNamespace(generate=generate)
        # the larger output buffer: at sounddevice's 34 ms default, making the next sentence
        # while one plays starved the audio callback and speech came out warped and slow
        sd = SimpleNamespace(play=lambda audio, rate, latency: events.append(f"play {audio}")
                             if latency == speak.PLAY_LATENCY else events.append(f"latency {latency}"),
                             wait=lambda: events.append("wait"))

        @contextlib.contextmanager
        def loaded(*args):
            yield model

        with mock.patch.dict(sys.modules, {"sounddevice": sd}), mock.patch.object(models, "loaded", loaded), \
                mock.patch.object(speak, "voice_file", return_value="/v/af_heart.safetensors"):
            speak.play("three sentences", robot=0.0)  # the fake sentences are numbers, not audio
        self.assertEqual(events, ["made 1", "wait", "play 1", "made 2", "wait", "play 2",
                                  "made 3", "wait", "play 3", "wait"])

    def test_the_speaker_lets_a_stop_end_it_at_once(self) -> None:
        # A Python handler would wait for the playback call to return; the default ends it now.
        with mock.patch.object(speak, "play"), mock.patch.object(speak.signal, "signal") as handler:
            speak.run("hello")
        self.assertNotIn(speak.signal.SIGTERM, [c.args[0] for c in handler.call_args_list])

    def test_an_older_request_still_waiting_steps_aside(self) -> None:
        real_hold = state.hold

        def hold(path, wait=False):
            speak.TICKET.write_text("a newer request")  # arrived while this one waited for the lock
            return real_hold(path, wait)

        with mock.patch.object(speak, "play") as play, mock.patch.object(speak.state, "hold", side_effect=hold):
            self.assertEqual(speak.run("old news"), 0)
        play.assert_not_called()

    def test_stop_also_cancels_requests_waiting_their_turn(self) -> None:
        speak.run(None, stop=True)
        self.assertEqual(speak.TICKET.read_text(), "stop")

    def test_before_setup_speak_says_to_run_setup(self) -> None:
        with mock.patch.object(speak, "voice_folder", return_value=None), \
                self.assertRaises(models.ModelMissing) as caught:
            speak.voice_file("af_heart")
        self.assertIn("voice setup", str(caught.exception))

    def test_robot_amount_flag_beats_environment_beats_full_and_bad_values_are_clear_errors(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(speak.robot_amount(), 1.0)
            self.assertEqual(speak.robot_amount(0.0), 0.0)  # a flag can turn it off
        with mock.patch.dict(os.environ, {"VOICE_ROBOT": "0.25"}):
            self.assertEqual(speak.robot_amount(), 0.25)
            self.assertEqual(speak.robot_amount(1.0), 1.0)
        for value in ("loud", "-0.1", "1.5", "nan"):
            with mock.patch.dict(os.environ, {"VOICE_ROBOT": value}), self.assertRaises(SystemExit) as caught:
                speak.robot_amount()
            self.assertIn("from 0 to 1", str(caught.exception))

    def test_the_robot_effect_mixes_in_a_ring_modulated_copy_without_a_break_between_sentences(self) -> None:
        import numpy as np

        def same_shape(a, b) -> None:  # equal up to loudness, which robotize matches to the input
            self.assertGreater(np.corrcoef(a, b)[0, 1], 0.9999)

        rate, voice = 24000, np.full(480, 0.1, dtype=np.float32)
        np.testing.assert_allclose(speak.robotize(voice, rate, 0.0), voice)
        carrier = np.sin(2 * np.pi * speak.ROBOT_HZ * np.arange(480) / rate)
        same_shape(speak.robotize(voice, rate, 1.0), carrier)
        same_shape(speak.robotize(voice, rate, 0.25), 0.75 + 0.25 * carrier)
        # the next sentence continues the sine where the last one left off
        same_shape(speak.robotize(voice[200:], rate, 1.0, 200), carrier[200:])
        # a loud sentence is clipped rather than wrapped
        self.assertLessEqual(float(np.abs(speak.robotize(np.ones(480), rate, 1.0)).max()), 1.0)
        ramp = np.linspace(-0.5, 0.5, 480, dtype=np.float32)
        loudness = np.sqrt(np.mean(ramp ** 2))
        for style in speak.ROBOT_STYLES:
            wet = speak.robotize(ramp, rate, 1.0, style=style)
            self.assertEqual(wet.shape, ramp.shape, style)
            self.assertFalse(np.allclose(wet, ramp), style)  # each style changes the sound
            # and keeps the sentence as loud as it was
            self.assertAlmostEqual(float(np.sqrt(np.mean(wet ** 2))), float(loudness), places=4, msg=style)
        self.assertEqual(speak.robotize(np.zeros(480, dtype=np.float32), rate, 1.0).tolist(), [0.0] * 480)
        crushed = speak.robotize(ramp, rate, 1.0, style="crush")
        self.assertLessEqual(len(np.unique(crushed)), 17)  # 16 levels, plus zero
        with self.assertRaises(ValueError):
            speak.robotize(ramp, rate, 0.2, style="loud")
        with self.assertRaises(ValueError):
            speak.robotize(np.ones((10, 2)), rate, 0.2)

    def test_robot_style_flag_beats_environment_beats_steel(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(speak.robot_style(), "steel")
        with mock.patch.dict(os.environ, {"VOICE_ROBOT_STYLE": "tin"}):
            self.assertEqual(speak.robot_style(), "tin")
            self.assertEqual(speak.robot_style("crush"), "crush")
        with mock.patch.dict(os.environ, {"VOICE_ROBOT_STYLE": "loud"}), self.assertRaises(SystemExit) as caught:
            speak.robot_style()
        self.assertIn("ring, metal, tin, steel, silicon, crush", str(caught.exception))

    def test_render_applies_the_robot_effect_across_sentences(self) -> None:
        import numpy as np

        model = SimpleNamespace(generate=lambda *a, **k: iter(
            [SimpleNamespace(audio=np.ones(100, dtype=np.float32), sample_rate=24000)] * 2))
        played: list = []
        sd = SimpleNamespace(play=lambda audio, rate, latency: played.append(audio), wait=lambda: None)
        speak.render(model, "two sentences", "v", 1.0, "a", sd, robot=1.0, style="ring")
        sentence = np.ones(100, dtype=np.float32)  # the second one picks the sine up at sample 100
        np.testing.assert_allclose(np.concatenate(played), np.concatenate(
            [speak.robotize(sentence, 24000, 1.0, 0, "ring"), speak.robotize(sentence, 24000, 1.0, 100, "ring")]))

    def test_a_speed_setting_out_of_range_is_a_clear_error(self) -> None:
        for value in ("0", "9", "nan"):
            with mock.patch.dict(os.environ, {"VOICE_SPEED": value}), self.assertRaises(SystemExit):
                speak.settings()


class TestShrink(unittest.TestCase):
    """A tiny real model folder, so the cast runs for real without loading a speech model."""

    def setUp(self) -> None:
        import mlx.core as mx

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.src = Path(tmp.name) / "src" / "parakeet-tiny"
        self.src.mkdir(parents=True)
        mx.save_safetensors(str(self.src / "model.safetensors"),
                            {"w": mx.ones((4, 4), dtype=mx.float32), "steps": mx.arange(3, dtype=mx.int32)})
        (self.src / "config.json").write_text('{"model_type": "tdt"}')
        (self.src / "tokenizer.model").write_bytes(b"tok")
        self.models = Path(tmp.name) / "share" / "voice" / "models"
        for patcher in (mock.patch.object(models, "MODELS", self.models),
                        mock.patch.dict(os.environ, {"VOICE_STT_MODEL": str(self.src), "VOICE_PRESSURE_LEVEL": "1"})):
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_shrink(self) -> str:
        with mock.patch("sys.stdout", new_callable=io.StringIO) as out, \
                mock.patch("sys.stderr", new_callable=io.StringIO):
            self.assertEqual(shrink.run(), 0)
        return out.getvalue()

    def test_writes_a_16_bit_copy_and_prints_the_setting_that_uses_it(self) -> None:
        import mlx.core as mx

        out = self.run_shrink()
        dst = self.models / "parakeet-tiny-bf16"
        weights = mx.load(str(dst / "model.safetensors"))
        self.assertEqual((weights["w"].dtype, weights["steps"].dtype), (mx.bfloat16, mx.int32))
        self.assertEqual((dst / "config.json").read_text(), '{"model_type": "tdt"}')
        self.assertEqual((dst / "tokenizer.model").read_bytes(), b"tok")
        self.assertEqual(out.strip(), f"export VOICE_STT_MODEL={dst}")
        self.assertEqual(sorted(p.name for p in self.models.iterdir()), ["parakeet-tiny-bf16"])  # no partial left

    def test_a_second_run_reuses_the_copy(self) -> None:
        first = self.run_shrink()
        stamp = (self.models / "parakeet-tiny-bf16" / "model.safetensors").stat().st_mtime_ns
        self.assertEqual(self.run_shrink(), first)
        self.assertEqual((self.models / "parakeet-tiny-bf16" / "model.safetensors").stat().st_mtime_ns, stamp)

    def test_a_model_already_in_16_bit_is_left_alone(self) -> None:
        dst = self.models / "parakeet-tiny-bf16"
        self.run_shrink()
        with mock.patch.dict(os.environ, {"VOICE_STT_MODEL": str(dst)}):
            self.assertIn(f"export VOICE_STT_MODEL={dst}", self.run_shrink())
        self.assertEqual(sorted(p.name for p in self.models.iterdir()), ["parakeet-tiny-bf16"])

    def test_critical_pressure_refuses_before_writing(self) -> None:
        with mock.patch.dict(os.environ, {"VOICE_PRESSURE_LEVEL": "4"}), self.assertRaises(models.MemoryPressure):
            shrink.run()
        self.assertFalse(self.models.exists())

    def test_the_copy_is_private_and_a_side_file_linking_elsewhere_is_left_out(self) -> None:
        outside = self.src.parent / "outside.txt"
        outside.write_text("not part of the model")
        (self.src / "vocab.txt").symlink_to(outside)
        self.run_shrink()
        dst = self.models / "parakeet-tiny-bf16"
        self.assertEqual(dst.stat().st_mode & 0o777, 0o700)
        self.assertFalse((dst / "vocab.txt").exists())
        self.assertTrue((dst / "tokenizer.model").exists())

    def test_the_printed_setting_is_quoted_for_the_shell(self) -> None:
        spaced = self.src.parent / "parakeet tiny"
        self.src.rename(spaced)
        with mock.patch.dict(os.environ, {"VOICE_STT_MODEL": str(spaced)}):
            out = self.run_shrink()
        self.assertEqual(shlex.split(out.strip()), ["export", f"VOICE_STT_MODEL={self.models / 'parakeet tiny-bf16'}"])

    def test_a_folder_without_weights_is_an_error_not_a_copy(self) -> None:
        (self.src / "model.safetensors").unlink()
        with mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            self.assertEqual(shrink.run(), 1)
        self.assertIn("no weights", err.getvalue())
        self.assertFalse(self.models.exists())


class TestSetup(unittest.TestCase):
    def test_setup_downloads_even_when_the_environment_says_offline(self) -> None:
        # huggingface_hub reads HF_HUB_OFFLINE once, at import; setup must clear it first.
        probe = ("from voice import setup; setup.hub(); import huggingface_hub.constants as c; "
                 "print(c.HF_HUB_OFFLINE)")
        result = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True,
                                env={**os.environ, "HF_HUB_OFFLINE": "1"})
        self.assertEqual(result.stdout.strip(), "False", result.stderr)

    def test_setup_fetches_pinned_revisions_skips_local_folders_and_says_what_next(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.dict(os.environ, {"VOICE_STT_MODEL": tmp}), \
                mock.patch("huggingface_hub.snapshot_download", return_value="/cache/snap") as hub, \
                mock.patch("sys.stdin", mock.Mock(isatty=lambda: False)), \
                mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            self.assertEqual(setup.run(), 0)
        (call,) = hub.call_args_list  # the local speech-to-text folder needs no download
        self.assertEqual(call.args, (models.TTS_MODEL,))
        self.assertEqual(call.kwargs, {"revision": models.REVISIONS[models.TTS_MODEL]})
        self.assertIn("voice listen", err.getvalue())  # what to try next, with no terminal to walk through

    def guided(self, answers: list[str], heard: str, claude: str | None) -> tuple[str, mock.Mock, mock.Mock]:
        """Run setup in a terminal with the downloads, the models and the devices faked."""
        which = {"claude": claude, "voice": "/bin/voice"}
        with mock.patch.object(setup, "download"), \
                mock.patch("sys.stdin", mock.Mock(isatty=lambda: True)), \
                mock.patch("builtins.input", side_effect=answers), \
                mock.patch.object(speak, "run") as spoke, \
                mock.patch.object(models, "loaded", return_value=contextlib.nullcontext("model")), \
                mock.patch.object(listen, "record", return_value=np.ones(10, "float32")), \
                mock.patch.object(listen, "transcribe_with", return_value=heard), \
                mock.patch.object(setup.shutil, "which", side_effect=which.get), \
                mock.patch.object(setup.subprocess, "run") as opened, \
                mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            self.assertEqual(setup.run(), 0)
        return err.getvalue(), spoke, opened

    def test_in_a_terminal_setup_checks_the_speaker_microphone_and_claude_code(self) -> None:
        out, spoke, opened = self.guided(["", "n", "n"], heard="testing one two", claude="/bin/claude")
        spoke.assert_called_once()
        self.assertIn("Heard: testing one two", out)
        self.assertIn("run `voice chat`", out)
        self.assertIn("/bin/voice listen --toggle", out)
        self.assertIn("/bin/voice chat --toggle", out)
        opened.assert_not_called()

    def test_setup_points_to_claude_code_and_the_microphone_setting_and_opens_shortcuts(self) -> None:
        out, _, opened = self.guided(["", "y", "n"], heard="", claude=None)
        self.assertIn("Privacy & Security > Microphone", out)
        self.assertIn("Claude Code is not installed", out)
        opened.assert_called_once_with(["/usr/bin/open", "-a", "Shortcuts"], check=False)


class TestCli(unittest.TestCase):
    def test_shrink_runs_offline(self) -> None:
        with mock.patch("voice.shrink.run", return_value=0) as run:
            self.assertEqual(cli.main(["shrink", "--force"]), 0)
        run.assert_called_once_with(force=True)
        self.assertEqual(os.environ.get("HF_HUB_OFFLINE"), "1")

    def test_speak_reads_stdin(self) -> None:
        with mock.patch("voice.speak.run", return_value=0) as run, \
                mock.patch("sys.stdin", io.StringIO("from stdin\n")):
            self.assertEqual(cli.main(["speak"]), 0)
        run.assert_called_once_with("from stdin\n", stop=False, force=False, voice=None, speed=None,
                                    warm=False, release=False, robot=None, style=None)

    def test_configured_flags_and_text_on_stdin_reach_the_speaker(self) -> None:
        # the Claude Code hook runs the configured command, flags included, and writes the text to stdin
        with mock.patch("voice.speak.run", return_value=0) as run, \
                mock.patch("sys.stdin", io.StringIO("the reply")):
            self.assertEqual(cli.main(["speak", "--voice", "bf_emma", "--speed", "1.1", "--robot", "0.25",
                                       "--robot-style", "tin"]), 0)
        run.assert_called_once_with("the reply", stop=False, force=False, voice="bf_emma", speed=1.1,
                                    warm=False, release=False, robot=0.25, style="tin")
        with contextlib.redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit):
            cli.main(["speak", "--robot", "2", "hi"])
        self.assertIn("2 is not between 0 and 1", err.getvalue())

    def test_chat_passes_options_it_does_not_know_to_claude_and_no_other_command_does(self) -> None:
        with mock.patch("voice.chat.run", return_value=0) as run, mock.patch("voice.chat.leave") as leave:
            cli.main(["chat", "--model", "haiku", "--force"])
        run.assert_called_once_with(["--model", "haiku"], force=True, silence=4.0, name="claude")
        leave.assert_called_once_with(0)
        with mock.patch("voice.chat.run", return_value=0) as run, mock.patch("voice.chat.leave"):
            cli.main(["chat", "--silence", "5", "--continue"])
        run.assert_called_once_with(["--continue"], force=False, silence=5.0, name="claude")
        # A closed window or a kill: the session has cleaned up, and the process still ends at once
        with mock.patch("voice.chat.run", side_effect=SystemExit(129)), mock.patch("voice.chat.leave") as leave:
            cli.main(["chat"])
        leave.assert_called_once_with(129)
        with mock.patch("voice.chat.toggle_running", return_value=0) as toggle:
            self.assertEqual(cli.main(["chat", "--toggle"]), 0)
        toggle.assert_called_once_with()
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            cli.main(["chat", "--toggle", "--model", "haiku"])
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            cli.main(["voices", "--model", "haiku"])

    def test_chat_picks_the_agent_and_passes_its_resume_options_through(self) -> None:
        cases = (
            (["chat", "--claude", "--continue"], ["--continue"], "claude"),
            (["chat", "--codex", "resume", "--last"], ["resume", "--last"], "codex"),
            (["chat", "--codex", "-c", "model=o3"], ["-c", "model=o3"], "codex"),
            (["chat", "--copilot", "--resume=abc"], ["--resume=abc"], "copilot"),
            (["chat", "--pi", "-c"], ["-c"], "pi"),
            (["chat", "--agy", "-c"], ["-c"], "agy"),
            (["chat", "--harness", "antigravity", "-c"], ["-c"], "antigravity"),
            (["chat", "--harness", "a1", "--resume"], ["--resume"], "a1"),
            # -- ends voice's options, so the agent gets one voice also has
            (["chat", "--codex", "--", "--force", "x"], ["--force", "x"], "codex"),
            (["chat", "--", "--", "-x"], ["--", "-x"], "claude"),
            # a shortened option is never guessed to be voice's own: it goes to the agent
            (["chat", "--sil", "2"], ["--sil", "2"], "claude"),
        )
        for argv, passed, name in cases:
            with self.subTest(argv=argv), mock.patch("voice.chat.run", return_value=0) as run, \
                    mock.patch("voice.chat.leave"):
                cli.main(argv)
            run.assert_called_once_with(passed, force=False, silence=4.0, name=name)
        for argv in (["chat", "--codex", "--pi"], ["chat", "--toggle", "--codex"], ["chat", "--harness="]):
            with self.subTest(argv=argv), contextlib.redirect_stderr(io.StringIO()) as err, \
                    self.assertRaises(SystemExit) as raised, mock.patch("voice.chat.run") as run:
                cli.main(argv)
            self.assertEqual(raised.exception.code, 2)
            self.assertIn("voice chat: error:", err.getvalue())
            run.assert_not_called()

    def test_version_names_the_program(self) -> None:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as raised:
            cli.main(["--version"])
        self.assertEqual(raised.exception.code, 0)
        self.assertTrue(out.getvalue().startswith("voice "))

    def test_another_platform_is_refused_at_startup_naming_why(self) -> None:
        for system, machine in (("win32", "AMD64"), ("linux", "x86_64"), ("darwin", "x86_64")):
            with self.subTest(system=system, machine=machine), mock.patch.object(cli.sys, "platform", system), \
                    mock.patch.object(cli.platform, "machine", return_value=machine), \
                    mock.patch("voice.speak.run") as run, \
                    contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(cli.main(["speak", "hi"]), cli.UNSUPPORTED)
            run.assert_not_called()
            self.assertEqual(out.getvalue(), "")
            self.assertIn("voice runs only on a Mac with Apple Silicon", err.getvalue())
            self.assertIn(f"this computer is {system} on {machine}", err.getvalue())
        # --help and --version still answer there
        with mock.patch.object(cli.sys, "platform", "win32"), mock.patch.object(cli.platform, "machine",
                                                                               return_value="AMD64"):
            for argv in (["--help"], ["--version"], ["speak", "--help"]):
                with self.subTest(argv=argv), contextlib.redirect_stdout(io.StringIO()) as out, \
                        self.assertRaises(SystemExit) as raised:
                    cli.main(argv)
                self.assertEqual(raised.exception.code, 0)
                self.assertTrue(out.getvalue())

    def test_warm_and_release_take_no_text_and_need_no_stdin(self) -> None:
        with mock.patch("voice.speak.run", return_value=0) as run, mock.patch("sys.stdin", io.StringIO("")):
            self.assertEqual(cli.main(["speak", "--warm"]), 0)
            self.assertEqual(cli.main(["speak", "--release"]), 0)
        self.assertTrue(run.call_args_list[0].kwargs["warm"])
        self.assertTrue(run.call_args_list[1].kwargs["release"])
        for argv in (["speak", "--release", "hi"], ["speak", "--warm", "--stop"]):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                cli.main(argv)

    def test_every_command_but_setup_runs_offline_before_any_import(self) -> None:
        probe = ("import os, sys; from unittest import mock; from voice import cli\n"
                 "with mock.patch('voice.speak.run', return_value=0):\n"
                 "    cli.main(['speak', 'x'])\n"
                 "print(os.environ.get('HF_HUB_OFFLINE'), 'huggingface_hub' in sys.modules)")
        result = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True,
                                env={**os.environ, "HF_HUB_OFFLINE": "0"})
        self.assertEqual(result.stdout.split()[0], "1", result.stderr)
        with mock.patch("voice.setup.run", return_value=0), mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("HF_HUB_OFFLINE", None)
            cli.main(["setup"])
            self.assertNotIn("HF_HUB_OFFLINE", os.environ)

    def test_the_background_half_gets_its_lock_descriptor(self) -> None:
        with mock.patch("voice.listen.run_until_stopped", return_value=0) as run:
            self.assertEqual(cli.main(["listen", "--until-stopped", "7", "--max-seconds", "1800", "--paste",
                                       "--preload"]), 0)
        run.assert_called_once_with(1800.0, True, False, True, 7, True)

    def refused(self, argv: list[str]) -> str:
        """The error argparse prints for a refused command line (exit 2)."""
        with mock.patch("sys.stderr", new_callable=io.StringIO) as err, self.assertRaises(SystemExit) as caught:
            cli.main(argv)
        self.assertEqual(caught.exception.code, 2, argv)
        return err.getvalue()

    def test_numbers_must_be_finite_and_in_range(self) -> None:
        for argv in (["listen", "--max-seconds", "0"], ["listen", "--max-seconds", "nan"],
                     ["listen", "--max-seconds", "inf"], ["listen", "--silence", "0.01"],
                     ["speak", "--speed", "0", "x"], ["speak", "--speed", "nan", "x"], ["speak", "--speed", "9", "x"]):
            self.assertIn("between", self.refused(argv))

    def test_flags_that_would_do_nothing_together_are_refused(self) -> None:
        for argv in (["listen", "--toggle", "--no-copy"], ["listen", "--paste"], ["listen", "--preload"],
                     ["listen", "--toggle", "--silence", "2"], ["speak", "--stop", "some text"]):
            self.assertTrue(self.refused(argv), argv)

    def test_speak_on_a_terminal_with_no_text_shows_usage_instead_of_waiting(self) -> None:
        tty = io.StringIO()
        tty.isatty = lambda: True
        with mock.patch("voice.speak.run") as run, mock.patch("sys.stdin", tty), \
                mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            self.assertEqual(cli.main(["speak"]), 2)
        run.assert_not_called()
        self.assertIn("usage", err.getvalue())

    def test_overlong_text_on_stdin_is_refused(self) -> None:
        with mock.patch("voice.speak.run") as run, mock.patch("sys.stdin", io.StringIO("x" * 100_001)), \
                mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            self.assertEqual(cli.main(["speak"]), 2)
        run.assert_not_called()
        self.assertIn("100000", err.getvalue().replace(",", ""))

    def test_a_missing_model_exits_4_and_names_setup(self) -> None:
        missing = models.ModelMissing("x is not on this machine; run `voice setup` first")
        with mock.patch("voice.listen.run", side_effect=missing), \
                mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            self.assertEqual(cli.main(["listen"]), 4)
        self.assertIn("voice setup", err.getvalue())

    def test_memory_pressure_exits_3(self) -> None:
        with mock.patch("voice.listen.run", side_effect=models.MemoryPressure("critical")):
            self.assertEqual(cli.main(["listen"]), 3)

    def test_stop_runs_end_to_end_without_a_model(self) -> None:
        with tempfile.TemporaryDirectory() as state:
            result = subprocess.run(VOICE + ["speak", "--stop"], capture_output=True, text=True,
                                    env={**os.environ, "XDG_STATE_HOME": state})
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_listen_under_critical_pressure_exits_before_recording(self) -> None:
        result = subprocess.run(VOICE + ["listen"], capture_output=True, text=True,
                                env={**os.environ, "VOICE_PRESSURE_LEVEL": "4"}, timeout=60)
        self.assertEqual(result.returncode, 3)
        self.assertIn("memory pressure is critical", result.stderr)
        self.assertNotIn("listening", result.stderr)


if __name__ == "__main__":
    unittest.main()
