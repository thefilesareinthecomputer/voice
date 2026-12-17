# Changelog

All notable changes to this project are listed here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.5.0] - 2026-12-16

### Added

- `voice chat --agy` runs voice chat with Antigravity (`agy`), and `voice chat --harness antigravity` does the same. Options `voice` does not know go to it unchanged, so `voice chat --agy --continue` picks the last conversation back up. The hooks load for that session only, from a folder in voice's state folder that joins the session's workspace; nothing in `~/.gemini` changes. See "Other agents" in the README for what that means. Plain `voice chat` still runs Claude Code exactly as before.

## [0.4.2] - 2026-12-12

### Changed

- The default speaking speed is now 1.3, up from 1.0, since onyx sounds slow at its own pace. The voice is still `am_onyx` with `steel`. For the previous pace, set `VOICE_SPEED=1.0`.
- After a release, `develop` moves to the next patch's dev version (`0.4.1` -> `0.4.2.dev1`) instead of the next minor's, and the maintainer picks patch, minor or major when releasing. See "Branches and releases" in CONTRIBUTING.md.

## [0.4.1] - 2026-12-12

### Changed

- The default voice is now `am_onyx`, still with the `steel` robot effect at full strength. For the previous default, set `VOICE_NAME=river`.

## [0.4.0] - 2026-12-12

### Added

- `voice chat` no longer opens the microphone when the agent says it is still working and will report back, such as while background agents run. The voice chat note asks the agent to end such a reply with `<speak wait>`; that line is read aloud and the microphone stays closed until the next reply. Control+Q opens it sooner, and after 15 minutes with no report it opens on its own. This needs a harness that starts a turn on its own when background work ends, as Claude Code does.
- Releases are tagged and published by CI, and each carries `constraints.txt`, the package versions its tests ran against. `voice` installs straight from GitHub too, pinned to a release: see Install in the README.
- Every command refuses at startup with exit 5 on a computer that isn't a Mac with Apple Silicon, and says why. Before, only `install.sh` checked, so an install from GitHub failed later and less clearly.

### Changed

- `./install.sh` installs the newest release, built from its tag, instead of the files in the folder, so the checkout can change or switch branches without affecting `voice`. `./install.sh v<version>` installs a given release, and an older one rolls back. Update with `./install.sh` alone; `git pull` is no longer needed.
- Development runs the working tree with `uv run voice` instead of an editable install, and needs uv 0.13 (see CONTRIBUTING.md). `develop` now carries a dev version, such as `0.4.0.dev1`.
- `voice chat` waits four seconds of quiet before ending your turn, up from three. `--silence` still sets it.
- `voice chat` writes one `take:` line per turn to `chat.log` with the take's length and levels (never what was said), so the speech level can be tuned from real numbers.

### Fixed

- Speech no longer comes out warped and slow when the computer is busy. The speaker makes the next part of a reply while the current part plays, and with a 34 ms output buffer that work could keep the audio from being refilled in time. The buffer is now 0.15 s, which adds about a tenth of a second before a reply starts.
- Turns no longer end while you're still talking softly. In a quiet room, once speech starts, a pause has to drop under half the speech level, so quiet words, trailing syllables and breaths mid-sentence no longer count as the silence that ends the turn. The pause line never drops under three times the room's noise floor, so in a room with a TV or voices the turn still ends as before.

## [0.3.0] - 2026-12-05

### Added

- `voice speak --voice` and `VOICE_NAME` take a blend: a comma-separated list of voices, averaged, where repeating a name weights it. `heart,heart,heart,echo` is three parts heart to one part echo. A blend reads with its first voice's pronunciation.
- A robot effect, so listeners remember they are hearing a machine. `voice speak --robot AMOUNT` (0 to 1, or `VOICE_ROBOT`) sets how much to mix in, and `--robot-style` (or `VOICE_ROBOT_STYLE`) picks `ring`, `metal`, `tin`, `steel`, `silicon` or `crush`. It applies to `voice chat` too, and keeps each sentence as loud as the plain voice. A resident speaker started before this change plays with no effect until it restarts (`voice speak --release`).

### Changed

- The default voice is now `af_river` with the `steel` robot effect at full strength, a sci-fi comms sound. For the plain voice from before, set `VOICE_NAME=heart VOICE_ROBOT=0`.
- `develop` is now the default branch, so Dependabot opens every update there, security fixes included. Dependabot waits 7 days after a release before proposing it (security fixes excepted), groups minor and patch updates, and groups security fixes. CodeQL now gates merges to `main`. The `.gitignore` covers the repo standard's patterns (env files, keys, local settings, agent mail, graphs, archives).

### Fixed

- The resident speaker answers a request holding a number too big for a float with an error, instead of stopping.

### Dependencies

- `filelock` 4.2.4 to 4.3.3, which fixes the security advisories published against 4.2.4. Tested by CI and a live `voice speak` (the model loader takes its cache locks through it).

## [0.2.1] - 2026-12-01

### Changed

- `voice` works while a large local LLM is loaded. Before a load, it now compares the free memory with what the model needs (its weights plus 1 GB), instead of refusing at critical memory pressure alone. When the model fits, it loads at any pressure level. When it doesn't, the refusal says how much is needed and free, names the process using the most memory, and suggests `voice shrink` for the dictation model. The keyboard shortcut and `voice chat` show the same text in their notification. Where free memory can't be read, the old pressure-level rule applies.
- The README's Troubleshooting covers a key combination that only beeps: the shortcut has no key combination assigned on that Mac.

### Dependencies

- `astral-sh/setup-uv` 10.3.3 to 10.4.0 in CI. Tested by CI.
- The `uv_build` build backend requirement is now `>=0.13.10,<0.14`. Tested by CI.

## [0.2.0] - 2026-11-30

### Added

- `voice chat` works with other agents: `--codex`, `--copilot` and `--pi` pick Codex, GitHub Copilot CLI or Pi, and `--claude` names the default. Options `voice` does not know go to the agent unchanged, so `voice chat --codex resume --last` and `voice chat --copilot --continue` pick a conversation back up. `voice chat --harness PROGRAM` runs any other agent that reports to the session through the socket contract in `docs/harness-contract.md`. Plain `voice chat` still runs Claude Code exactly as before.
- `voice --version` prints the installed version.
- In `voice chat`, `--` ends voice's own options, so `voice chat -- --force` sends `--force` to the agent. A shortened option such as `--sil` is no longer guessed to mean `--silence`; it goes to the agent as typed. `--toggle` with an agent flag, and an empty `--harness`, are now usage errors instead of being ignored.
- `install.sh` installs `voice` pinned to the tested versions and runs the setup, so installing is clone, `cd` and `./install.sh`. Run it again after `git pull` to update.
- `voice setup` walks a new user through the rest in a terminal: it plays a sentence, listens to one, checks for Claude Code, and shows the keyboard shortcuts with an offer to open the Shortcuts app.
- `voice chat` runs Claude Code in the terminal with a hands-free spoken loop, and it is the one way to use `voice` with Claude Code: the earlier `/voice` hook and command for ordinary sessions are gone. Claude speaks a short summary of each reply, the microphone opens once playback ends, and a pause of three seconds, or whatever `--silence` sets, submits what you said. Any key takes over from the loop, and Control+Q turns it off and on. `voice chat --toggle` does the same from a global keyboard shortcut. It needs no change to `~/.claude`. Claude is asked for the spoken summary only while the loop is on; with the loop off, Claude Code works as it always does.
- A background speaker: `voice speak --warm` keeps Kokoro loaded, so speech starts in about half a second instead of about four, and `voice speak --release` frees it. `voice serve` runs it in the foreground.
- `voice listen --toggle` for a keyboard shortcut: the first press starts a background recording with a sound and a notification, the next press stops it, and the text is transcribed and copied. No silence cutoff; a recording stops on its own after 30 minutes.
- `--paste` also pastes the text at the cursor when a toggle recording stops, and keeps it on the clipboard. It is opt-in; the README explains the System Events permission it asks for.
- Recordings longer than a minute are transcribed in chunks where the model supports it.
- `voice shrink` writes a 16-bit copy of the speech-to-text model: half the size on disk and about 0.3 GB less memory while it transcribes.
- `--preload` with `--toggle` loads the model while you talk, for a shorter wait after the stop press.
- `VOICE_TTS_MODEL` names the text-to-speech model; `VOICE_MODEL` still works.
- A Troubleshooting section in the README.
- A voice can be named by the part after the underscore, such as `heart` for `af_heart`, in `--voice` and `VOICE_NAME`. `VOICE_NAME=fenrir voice chat --continue` picks the voice for voice chat.
- An Updating section in the README, and steps in `CONTRIBUTING.md` for running changes and updating a development clone.
- `voice calibrate`, also offered at the end of `voice setup`, measures the room and your voice from up to four spots and saves a speech level for that microphone. It rates each spot, gives a fix for anything short of good, and checks whether your usual background noise is steady or changing. An optional last step measures short sounds such as a cough or a clap against short words by length, loudness and voicing, as groundwork for keeping such sounds from ending a turn.

### Changed

- The background speaker stops and frees its model after ten minutes with no request, and `voice chat` runs its cleanup when the terminal window closes or the process is killed. Before, a session that ended that way left the speaker loaded until `voice speak --release`.
- In `voice chat`, what you say while Claude is mid-turn is no longer typed into the terminal, where a question or permission dialog on screen would take the text and drop it. The message is held and sent when the turn ends, and a question or permission dialog counts as a turn even when another agent started it. Every message is also written to `~/.local/state/claude-voice/chat-<pid>.unsent.txt` before it is typed and removed only once Claude Code reports that same message as a prompt, so a message that does not arrive, or a session that is killed, leaves the text on disk.
- The start sound and notification come once the microphone is open, and notifications no longer hold up the recording, so the first words are no longer lost.
- The microphone ignores what it hears while the start sound plays. Through built-in speakers that sound counted as speech, so a pause ended the turn before you said a word.
- In `voice chat`, a pause after a sound with no words (a click, a cough, room noise) keeps listening instead of ending the turn; mouse movement and clicks no longer stop the speech or the listening; and turning a loop on switches any other running voice chat to plain typing.
- The level that counts as speech scales with the Mac's output volume instead of staying fixed, from half at the lowest volume to double at the highest. It also never falls below three times the room's measured background noise, so steady noise such as a fan no longer keeps a turn from ending.
- The background speaker and the microphone recover when the audio device changes or the Mac wakes from sleep, instead of failing every time until restarted.
- `voice chat` no longer goes quiet after Escape or Control+C stops Claude, after a command such as `/clear`, or after a turn Claude starts by itself; a microphone or model failure says so instead of reading as silence; a speaker that died is started again; and stopping speech never freezes the terminal. A turn Claude starts by itself no longer cuts off the summary playing or you mid-sentence, a reply that lands during a summary plays after it, and Control+Q on a loop left waiting starts listening instead of turning it off.
- MLX and the Parakeet code import while you talk, which shortens the wait after the stop press.
- Takes transcribe one at a time, so a quick second take never loads a second model or overwrites a newer clipboard.
- A start that is refused (critical memory pressure, a missing model) says so with the error sound and a notification.
- Critical memory pressure at the stop press waits up to a minute and then transcribes, instead of discarding the recording.
- A silent take skips the model, and an all-zero one points at the microphone permission.
- A missing model says to run `voice setup`, for `listen`, `speak` and `voices` alike; `setup` skips local folders and prints what to do next.
- The 16-bit copy from `voice shrink` is used without a setting once it exists.
- `voice speak` makes each sentence while the last one plays, a stop ends playback at once, and a request that waited for its turn steps aside for a newer one or a stop.
- Numbers on the command line must be finite and in range, and flag combinations that would do nothing (`--toggle --no-copy`, `--paste` without `--toggle`, `--stop` with text) are refused. `voice speak` with no text on a terminal shows its usage instead of waiting.

### Fixed

- A `voice chat` whose window closed no longer stays running. It exits as soon as its own cleanup is done, instead of waiting on Python's shutdown, where one stayed alive for two days. Once a minute it also checks that the process that started it, such as the shell or `uv run`, is still there, and leaves through its cleanup once it isn't. A new `voice chat` also ends any earlier one left without a terminal: a SIGTERM first, then a SIGKILL after two seconds.
- `voice chat` no longer goes quiet after a turn Claude starts by itself while the microphone is open. Before, 30 seconds of silence during that turn turned the loop off, so its summary and every later one went unspoken and the microphone stayed closed until Control+Q. A reply that came in before the user said anything was also dropped. Now silence turns the loop off only while Claude is not working, and a reply that arrives while the microphone waits is spoken, after which the microphone opens again. Each time the loop turns off, `chat.log` records why.
- Every one of the 54 voices reads English. Before, a Japanese or Mandarin voice failed for a missing package, and the other non-English voices read English text with their own language's pronunciation rules.

### Security

- Models load only through the Kokoro and Parakeet loaders, whatever `VOICE_MODEL` or `VOICE_STT_MODEL` names, so a model can no longer steer mlx-audio into a family that runs code shipped with it.
- A pid file counts only while its process holds a lock on it, so the pid of an exited process is never signalled, a pid of 1 or less never is, and two quick presses can no longer start two recorders. The background half accepts only its own lock as `--until-stopped`, and a symlinked state folder is refused.
- The default models download and load at pinned revisions, and every load gets a resolved folder, so a folder in the current directory can never stand in for a repo name.
- `voice shrink` copies a model's side files only from the model folder or its own cache blobs, writes a private folder, and quotes the setting it prints.
- A failure notification names the log file instead of quoting the error, and the log records the error's type and stack without its message, so neither can hold what was said.
- The CI vulnerability audit runs on macOS, where the MLX packages' darwin-only markers match, and checkout keeps no credentials.
- The background recorder starts in isolated mode (`python -I`) from the state folder, so it never imports from the folder the shortcut ran in or from `PYTHONPATH`.
- `pbcopy`, `osascript`, `afplay` and `sysctl` run by absolute path, never through `PATH`.
- The state folder is readable only by its owner, and the pid and log files refuse symlinks.
- Notifications give a word count instead of the start of the transcript, because macOS keeps notification text.
- A transcript goes on the clipboard marked `org.nspasteboard.ConcealedType`, so clipboard-history apps that follow the convention leave it out of their history; plain `pbcopy` remains the fallback.
- The spaCy model's download URL includes its hash, and the README installs from the lock.
- A voice plays from the loaded model's own `voices` folder, and only a voice `voice voices` lists; before, mlx-audio looked the name up in its own default repo, so most voices failed offline.

## [0.1.0] - 2026-11-06

### Added

- `voice speak` reads text aloud with Kokoro-82M, from arguments or stdin; a new call stops the one already playing, and `--stop` stops it outright.
- `--voice` and `--speed` pick the speaking voice and speed for a call, and `voice voices` lists the voices in the local cache. The accent follows the voice name.
- `voice listen` records until a pause, transcribes with Parakeet TDT 0.6B v2, prints the text and copies it to the clipboard. The model loads while you speak.
- `voice setup` downloads the default models once; every other command runs offline.
- Each command loads one model in its own process and releases it before exiting, and refuses to load under critical memory pressure unless `--force` is given.

[Unreleased]: https://github.com/thefilesareinthecomputer/voice/compare/v0.5.0...HEAD
[0.5.0]: https://github.com/thefilesareinthecomputer/voice/compare/v0.4.2...v0.5.0
[0.4.2]: https://github.com/thefilesareinthecomputer/voice/compare/v0.4.1...v0.4.2
[0.4.1]: https://github.com/thefilesareinthecomputer/voice/compare/v0.4.0...v0.4.1
[0.4.0]: https://github.com/thefilesareinthecomputer/voice/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/thefilesareinthecomputer/voice/compare/v0.2.1...v0.3.0
[0.2.1]: https://github.com/thefilesareinthecomputer/voice/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/thefilesareinthecomputer/voice/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/thefilesareinthecomputer/voice/releases/tag/v0.1.0
