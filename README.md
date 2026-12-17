<h1 align="center">voice</h1>

<p align="center">
  Voice chat with Claude Code, Codex, Copilot CLI, Pi or Antigravity, dictate into any app, and have text read aloud. All speech processing runs offline on your Mac.
</p>

<p align="center">
  <img alt="Python 3.12" src="https://img.shields.io/badge/python-3.12-3776AB?logo=python&logoColor=white">
  <img alt="Apple Silicon" src="https://img.shields.io/badge/Apple%20Silicon-MLX-000000?logo=apple&logoColor=white">
  <img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-2EA44F">
</p>

<p align="center">
  <a href="#install"><b>Install</b></a> &nbsp;|&nbsp;
  <a href="#voice-chat"><b>Voice chat</b></a> &nbsp;|&nbsp;
  <a href="#dictation"><b>Dictation</b></a> &nbsp;|&nbsp;
  <a href="#reading-aloud"><b>Reading aloud</b></a> &nbsp;|&nbsp;
  <a href="#troubleshooting"><b>Troubleshooting</b></a> &nbsp;|&nbsp;
  <a href="#reference"><b>Reference</b></a>
</p>

<br>

`voice` is a small command-line tool for Apple Silicon Macs. It does three things:

- `voice chat` is voice chat with your coding agent: Claude Code, Codex, GitHub Copilot CLI, Pi or Antigravity. You speak, and the agent answers out loud.
- `voice listen` turns your speech into text, from a keyboard shortcut in any app.
- `voice speak` reads text aloud.

All speech processing is offline. Speech-to-text and text-to-speech run as open models through [mlx-audio](https://github.com/Blaizzy/mlx-audio) on your Mac. Your audio never leaves the machine, and after `voice setup` downloads the models, `voice` makes no network requests. In voice chat, only the text of your message reaches the agent, which sends it wherever it normally does.

It doesn't need expensive hardware. It runs fast on an M1 MacBook Air with 16 GB of memory, the machine it was built and tested on.

## Install

You need:

- A Mac with Apple Silicon (M1 or newer), with about 3 GB of free disk space.
- [uv](https://docs.astral.sh/uv/). Install it with `brew install uv`.
- [Claude Code](https://code.claude.com/docs/en/overview), for voice chat. Codex, GitHub Copilot CLI, Pi or Antigravity work too, installed and signed in on their own.

You install a release. Each one is tagged `v<version>` on the [releases page](https://github.com/thefilesareinthecomputer/voice/releases). From a clone, run:

```bash
git clone https://github.com/thefilesareinthecomputer/voice.git
cd voice
./install.sh
```

The script installs the newest release and downloads the models, about 2.9 GB, once. Then it walks you through a short setup:

1. It plays a test sentence.
2. It listens to you say a few words. Allow microphone access when macOS asks.
3. It checks that Claude Code is installed.
4. It shows the keyboard shortcuts you can add, and offers to open the Shortcuts app.
5. It offers an optional calibration. See [Calibrating the microphone](#calibrating-the-microphone).

Without a clone, install a release straight from GitHub, then run the same setup:

```bash
uv tool install git+https://github.com/thefilesareinthecomputer/voice@v0.4.2 \
  -c https://raw.githubusercontent.com/thefilesareinthecomputer/voice/v0.4.2/constraints.txt
voice setup
```

- **Either way, `voice` runs from its own copy** in uv's tool folder. `install.sh` builds the release tag, not the files in the folder, so the clone can change, switch branches or move without affecting it.
- **`-c constraints.txt` installs the tested versions.** `uv tool install` ignores `uv.lock` and would otherwise pick the newest version of every library. Each release's `constraints.txt` pins them to the versions its tests ran against.
- **Don't add `-e`.** An editable install runs from the clone, so a branch switch, an edit or a moved folder changes or breaks `voice`, and agent harnesses that sandbox their tools refuse it.
- **`voice` runs only on a Mac with Apple Silicon.** Anywhere else every command refuses at startup with exit 5 and says why; `--help` and `--version` still answer.

## How to drive this repo's CLI

`voice --help` lists the commands, and `voice <command> --help` shows each one's options.

| Command | What it does |
|---|---|
| `voice speak "text"` | Reads the text aloud, or the text on stdin. `--stop` stops what is playing. |
| `voice speak --warm` | Starts the background speaker (about 450 MB), so speech starts at once. `--release` stops it and frees the memory. |
| `voice voices` | Lists the speaking voices. Pick one with `voice speak --voice`. |
| `voice listen` | Records until you pause, then prints the text and copies it to the clipboard. |
| `voice listen --toggle` | Starts a recording in the background, or stops the running one and copies the text. For a keyboard shortcut. |
| `voice chat` | Voice chat with Claude Code in this terminal. `--codex`, `--copilot`, `--pi`, `--agy` or `--harness PROGRAM` picks another agent. Options voice doesn't know go to the agent. |
| `voice chat --toggle` | Turns the running voice chat's loop off or on. For a keyboard shortcut. |
| `voice setup` | Downloads the models, then checks the speaker, the microphone and Claude Code. The only command that uses the network. |
| `voice calibrate` | Measures the room and your voice, and tunes speech detection to this microphone. |
| `voice shrink` | Writes a 16-bit copy of the speech-to-text model: half the size, less memory. |

How to read what it prints:

- **stdout** holds the result: the text `voice listen` heard, the list from `voice voices`.
- **stderr** holds messages about the run and errors. Each error names the next thing to do.
- **The exit code** says what happened: 0 success, 1 the command failed (the message says why), 2 a usage mistake, 3 too little free memory to load a model (`--force` loads anyway), 4 a model isn't downloaded yet (run `voice setup`), 5 this computer can't run voice. `voice chat` exits with the agent's exit code.

## Updating

An update installs a newer release. From the `voice` folder you cloned, run:

```bash
./install.sh
```

1. `./install.sh` fetches the release tags and installs the newest release. The script also downloads any model the new version needs, then runs the setup steps again. You can answer no to the optional ones.
2. Restart what is already running, which keeps the old code until it restarts. Quit any `voice chat` and start it again; `voice chat --continue` picks the conversation back up. Run `voice speak --release` to stop the background speaker. `voice chat` and `voice speak --warm` start it again with the new code.

- **Without a clone**, run the install command from [Install](#install) with the new tag and `--reinstall`, then `voice setup`.
- **To roll back**, install an older release: `./install.sh v<version>`, or the GitHub command with that tag. Releases before v0.4.0 have no `constraints.txt` to pin them, so these commands refuse them.
- **`uv tool upgrade` does not update `voice`.** A tag never moves, so it reports nothing to upgrade.
- **Always pass `-c`.** A reinstall without it silently drops every pin and picks the newest libraries.

The [CHANGELOG](CHANGELOG.md) lists what changed.

## Voice chat

In any project folder, run:

```bash
voice chat
```

Talk after the tick. Pause for four seconds when you're done. The agent does the work, reads you a short summary, and then listens again.

- **Continue a conversation.** `voice chat --continue` reopens the last conversation in this folder. To move a Claude Code session you have open into voice, quit it, then run this.
- **Type any time.** Any key stops the speech or the listening, and goes to the agent as usual. The mouse doesn't stop anything.
- **Control+Q.** If it's talking or listening, Control+Q turns it off. If it's quiet, Control+Q makes it listen.
- **It turns itself off** after 30 seconds with no words while the agent isn't working, or when you say "voice chat off". If the agent starts work on its own, for example when a background task finishes, it reads you that summary too and then listens again.
- **Sounds.** A tick means it's listening. A pop means your words are on their way.
- **Use other apps.** The terminal can sit in the background. To approve a permission request, switch back to it.
- **One at a time.** Starting a second voice chat turns the first one's loop off. It also ends any earlier voice chat whose terminal window is gone.

`--silence 5` waits five seconds before ending your turn. Any other option goes to `claude`, or to the agent you picked below, such as `--model` or `--resume`. To send an option `voice` also has, such as `--force`, put it after `--`: `voice chat -- --force`.

**How it works.** `voice chat` starts Claude Code itself, so you install nothing in Claude Code and nothing in `~/.claude` changes. While the loop is on, each message you send includes a short note. It asks Claude to end its reply with one `<speak>...</speak>` line, and only that line is read aloud. When Claude is still working and will report back on its own, such as while background agents run, the line opens with `<speak wait>`: it is read aloud, and the microphone stays closed until the next reply. Control+Q opens it sooner, and after 15 minutes with no report it opens on its own. While the loop is off, Claude Code works as usual. While the loop is on, voice chat uses about 2.2 GB of memory.

### Other agents

Pick the agent with a flag. Everything else works the same way.

```bash
voice chat --codex
voice chat --copilot
voice chat --pi
voice chat --agy
```

`voice chat` with no flag runs Claude Code, and so does `voice chat --claude`. Options `voice` doesn't know go to the agent unchanged, so each agent's own way to pick up a conversation works:

| Agent | Last conversation | Pick one |
|---|---|---|
| Claude Code | `voice chat --continue` | `voice chat --resume` |
| Codex | `voice chat --codex resume --last` | `voice chat --codex resume` |
| Copilot CLI | `voice chat --copilot --continue` | `voice chat --copilot --resume` |
| Pi | `voice chat --pi --continue` | `voice chat --pi --resume` |
| Antigravity | `voice chat --agy --continue` | `voice chat --agy --conversation ID` |

- **Codex** asks you to trust the voice chat hooks the first time. Choose to trust them, or the loop never hears back from Codex. It asks again after an update changes the hook command. `voice chat` sets Codex's `UserPromptSubmit` and `Stop` hooks with `-c` for that session, which may replace hooks of your own for those two events in `~/.codex/config.toml`. If you have any, check that they still run.
- **Copilot CLI** loads a small plugin that `voice chat` writes to `copilot-plugin/` in the state folder (see Files under Privacy). Nothing in `~/.copilot` changes.
- **Pi** loads the extension that ships with `voice`. Nothing in `~/.pi` changes.
- **Antigravity** (`agy`) loads its voice chat hooks from a folder that `voice chat` writes to `agy-workspace/` in the state folder and adds to the session's workspace with `--add-dir`. Nothing in `~/.gemini` changes. The folder holds only the hooks file, and each session writes it again. Because it is part of the workspace, the agent can read and edit it as it can your project's files. Antigravity keeps what a hook adds, so each message sent while the loop is on leaves the short voice chat note in the conversation as a system message. `voice chat --harness antigravity` runs it too.
- **Another agent** can join with `voice chat --harness PROGRAM` once it reports its prompts and replies to the session. [docs/harness-contract.md](docs/harness-contract.md) describes how.

## Dictation

In a terminal, run `voice listen` and talk. When you pause, the text is printed and copied to the clipboard.

### From a keyboard shortcut

Press a key to start recording in any app. Press it again to stop. The text goes to your clipboard.

1. Open the **Shortcuts** app. Turn on **Settings > Advanced > Allow Running Scripts**. This lets every shortcut run shell commands, so only import shortcuts you trust.
2. Make a new shortcut with one **Run Shell Script** action. Set its script to:
   ```bash
   ~/.local/bin/voice listen --toggle
   ```
3. In the shortcut's details, choose **Add Keyboard Shortcut** and press a key combination, such as Control+Option+Command+D.
4. Press it to start. You hear a sound, and the orange microphone dot shows in the menu bar.
5. Press it again to stop. Then press Command+V to paste.

For voice chat, make a second shortcut the same way with `~/.local/bin/voice chat --toggle`. It turns the newest voice chat's loop on or off from any app.

Use the full path in Shortcuts, because Shortcuts can't find `voice` by name. `which voice` shows the path on your Mac.

A recording stops on its own after 30 minutes. The text takes a few seconds to arrive after you stop. Add `--preload` to load the model while you talk instead. The text arrives sooner, but about 1.7 GB of memory stays in use while you record.

<details>
<summary><b>Pasting automatically with <code>--paste</code>, and what it asks for</b></summary>

<br>

`voice listen --toggle --paste` also presses Command+V at your cursor when the recording stops, through System Events. macOS credits that request to whichever app is in front, so each app you dictate into asks once for permission to control System Events.

Allowing it gives that app, and any plugins or scripts it runs, lasting control of System Events, which can type into and click through every other app. If you decline, the text stays on the clipboard. The paste goes into whatever app is in front when the recording stops. For these reasons `--paste` is off unless you add it.

</details>

| `voice listen` option | Default | What it does |
|---|---|---|
| `--toggle` | off | start a background recording, or stop the one running |
| `--silence` | 1.5 s | how long a pause ends the recording, from 0.2 to 30 s; not with `--toggle` |
| `--max-seconds` | 60 s, or 30 min with `--toggle` | the longest recording, from 1 s to 3 hours |
| `--no-copy` | off | print only, leave the clipboard alone; not with `--toggle` |
| `--preload` | off | with `--toggle`, load the model while you talk |
| `--paste` | off | with `--toggle`, also paste at the cursor (see **Pasting automatically with `--paste`**) |

## Reading aloud

```bash
voice speak "The build passed and the release is ready."
echo "Text from another program" | voice speak
voice speak --voice emma --speed 1.1 "A different voice, a little faster."
voice speak --stop
```

- A new `speak` stops the one already playing.
- On its own, `speak` takes about 4 seconds to start. `voice speak --warm` keeps the model loaded in the background, about 450 MB, so each `speak` starts in about half a second. `voice speak --release` frees it, and it frees itself after ten minutes with no request.
- `--speed` goes from 0.5 to 2.0.
- `voice voices` lists the 54 voices. In a name such as `af_heart`, the first letter is the language the voice was trained on: `a` American English, `b` British English, `e` Spanish, `f` French, `h` Hindi, `i` Italian, `j` Japanese, `p` Brazilian Portuguese, `z` Mandarin. The second letter is `f` female or `m` male. Every voice reads English: `b` voices with British pronunciation, all others with American, each in its own sound. The default is `am_onyx`, with the `steel` robot effect at full strength (below). Top picks with that effect, besides onyx: `af_river`, `af_heart`, `jm_kumo`, `am_eric`, `bf_emma` and `bm_fable`. Try one with `VOICE_NAME=river`.
- `VOICE_NAME` sets the voice for every command, including `voice chat`: `VOICE_NAME=fenrir voice chat --continue`. The part after the underscore is enough, as in `fenrir` or `heart`, here and with `--voice`. A few short names belong to more than one voice, such as `santa` (`am_santa`, `em_santa` and `pm_santa`); use the full name for those.
- A comma-separated list blends voices, and repeating a name weights it: `voice speak --voice heart,heart,heart,echo "Hello."` is three parts heart to one part echo. This works with `VOICE_NAME` too.
- The voice plays through a robot effect, so listeners remember they are hearing a machine. `--robot` sets how much, from 0 (none) to 1 (the default), and `--robot-style` picks it: `ring` (a film robot's flutter), `metal` (a brighter clang), `tin` (spoken inside a metal can), `steel` (the default: deeper and more resonant, like a starship's comms), `silicon` (steel ringing louder and longer) or `crush` (a cheap digital chip). The effect keeps each sentence as loud as the plain voice. `VOICE_ROBOT` and `VOICE_ROBOT_STYLE` set them for every command, including `voice chat`; for the plain voice from before, use `VOICE_NAME=heart VOICE_ROBOT=0`.

## A smaller dictation model

`voice shrink` makes a 16-bit copy of the dictation model. The copy is half the size (1.24 GB instead of 2.5 GB), uses about 0.3 GB less memory, and gave the same transcripts in testing.

```bash
voice shrink
```

It needs about 3.5 GB of free memory for a minute. After that, every command uses the copy automatically.

## Calibrating the microphone

`voice` decides what counts as speech from how loud the microphone hears it. Out of the box, that level scales with your Mac's output volume and rises above the room's background noise as it listens. `voice calibrate` tunes it to your microphone, your room and your voice in one to three minutes:

```bash
voice calibrate
```

Every prompt ends with "Press Enter to start", and each recording runs from a tick to a pop. Optional steps and spots also accept `s` to skip.

1. It measures the room while you stay quiet for three seconds.
2. You read one sentence from up to four spots: where you usually sit, the other side of the screen, across the room, and facing away. Each spot is rated good, borderline or too quiet, with a fix for anything short of good. Skip the spots where you won't talk to voice, since each one you keep makes it listen for a quieter voice.
3. Optionally, you turn on the noise you often work with, such as music, a fan or people talking. It tells you whether that noise is steady, which `voice` sets aside on its own, or rises and falls, which calls for a headset microphone.
4. Optionally, you make a few short sounds (a cough, a throat clear, a sneeze, a chair, a clap, a desk tap), then say a few short words. It shows each one's length, loudness and voicing (how strongly it has a voice's pitch), and which of those tells the sounds from the words on your microphone. The numbers go to `sound-events.json` in the state folder. For now they're for tuning; they don't change how `voice` listens yet.

The level is saved for that microphone only, from the quietest spot that passed. Other microphones keep the defaults. Run it again after you move rooms or change microphones.

## Troubleshooting

- **`command not found: voice`.** Run `uv tool update-shell`, then open a new terminal window.
- **Nothing is heard, or "No sound reached the microphone."** The app that runs `voice` has no microphone access. That's your terminal, or Shortcuts for the keyboard shortcut. Turn it on in **System Settings > Privacy & Security > Microphone**.
- **Your turn ends too early, never ends, or misses quiet words.** Run `voice calibrate`. It rates how well the microphone hears you and suggests a fix. In voice chat, `chat.log` in `~/.local/state/claude-voice/` has a `take:` line per turn with its length, the level speech had to pass, the level under which it counts as a pause, and the room's noise floor. For a longer pause, start it with `--silence 6`.
- **No sound plays.** Run `voice speak "hello"`. If that's silent too, check your Mac's sound output.
- **The key combination only beeps, and no microphone dot shows.** The shortcut has no key combination on this Mac, so macOS beeps at an unknown key. A shortcut that syncs from another Mac can arrive without one. Open it in Shortcuts, then add it under **Add Keyboard Shortcut**.
- **The shortcut does nothing, or you hear the error sound.** A notification says why. "model missing" means you need to run `voice setup`. "Not enough free memory" names the process using the most memory, often a local LLM. Unload it or quit it, or run `voice shrink`, then press again.
- **"Waiting for memory."** Memory was very low when you stopped. Your recording is kept, and it transcribes when memory frees up.
- **"Failed."** The error is in `~/.local/state/claude-voice/`, in `listen.log` or `chat.log`. The logs never hold what you said.

## Reference

### Models

| Job | Default model | Download | License |
|---|---|---|---|
| Speech-to-text | [`mlx-community/parakeet-tdt-0.6b-v2`](https://huggingface.co/mlx-community/parakeet-tdt-0.6b-v2), English | about 2.5 GB | [CC-BY-4.0](https://huggingface.co/nvidia/parakeet-tdt-0.6b-v2), by NVIDIA |
| Text-to-speech | [`mlx-community/Kokoro-82M-bf16`](https://huggingface.co/mlx-community/Kokoro-82M-bf16) | about 390 MB | [Apache-2.0](https://huggingface.co/hexgrad/Kokoro-82M), by hexgrad |

- The models are not part of this repository. `voice setup` downloads them from Hugging Face, under their own licenses.
- They are pinned to the exact revisions this version was tested against, and every command reads those revisions. A later upload to the same Hugging Face repo changes nothing until a `voice` release says so.
- By default, mlx-audio picks the loader from the model's own files, and some model families run code that ships with the model. `voice` loads only these two families, whose loaders read weight files and nothing else.
- You can point `voice` at another build of either model with the variables under [Configuration](#configuration), such as the multilingual `mlx-community/parakeet-tdt-0.6b-v3`, which covers 25 languages.

Measured on an M1 with 16 GB: Parakeet loads in about 3 s and transcribes 8 seconds of speech in under half a second, peaking at 1.7 to 1.9 GB. The 16-bit copy peaked at 1.65 GB against 1.94 GB for the original on the same recording. Kokoro peaks at about 450 MB.

### Configuration

| Variable | Default | What it sets |
|---|---|---|
| `VOICE_STT_MODEL` | the 16-bit copy once `voice shrink` made it, else `mlx-community/parakeet-tdt-0.6b-v2` | the speech-to-text model: a Parakeet build, as a Hugging Face repo or a local folder |
| `VOICE_TTS_MODEL` (or `VOICE_MODEL`) | `mlx-community/Kokoro-82M-bf16` | the text-to-speech model: a Kokoro build, as a repo or a folder; the voices come from its `voices` folder |
| `VOICE_NAME` | `am_onyx` | the speaking voice, by full or short name (`onyx`), or a comma-separated blend; `--voice` overrides it |
| `VOICE_SPEED` | `1.3` | the speaking speed, from 0.5 to 2.0, where 1.0 is the voice's own pace; `--speed` overrides it |
| `VOICE_ROBOT` | `1` | how much robot effect to mix in, from 0 (none) to 1; `--robot` overrides it |
| `VOICE_ROBOT_STYLE` | `steel` | the robot effect: `ring`, `metal`, `tin`, `steel`, `silicon` or `crush`; `--robot-style` overrides it |

A local folder is an absolute path or one starting with `~`. Any other name is a Hugging Face repo, never a folder in the current directory.

### Installing by hand

`install.sh` runs these commands for the release you pick, then `voice setup`:

```bash
CLONE="$HOME/voice"   # where you cloned it
c="$(mktemp)" && git -C "$CLONE" fetch --tags \
  && git -C "$CLONE" show v0.4.2:constraints.txt > "$c" \
  && uv tool install --reinstall "git+file://$CLONE@v0.4.2" -c "$c"; rm -f "$c"
```

It copies the release's `constraints.txt`, the exact package versions from its `uv.lock` that the tests and the weekly vulnerability audit use, into a temporary file. Then it builds `voice` from the release tag with those versions, so the checkout and any work in it stay as they are. Each step runs only if the one before it worked, and the temporary file is removed either way.

### Memory

Every command is its own short process: it loads one model, does its job and frees the model before it exits. There are two exceptions: the background speaker holds Kokoro from `voice speak --warm` until `--release` or ten minutes with no request, and `voice chat` holds Parakeet while its loop is on. Closing the terminal window or ending `voice chat` with a kill still releases what that session loaded.

Before loading a model, `voice` checks that the free memory covers it. Free memory is your Mac's memory less what Activity Monitor calls Memory Used, and a model counts as its weights plus 1 GB. The dictation model needs about 3.3 GB, or about 2.2 GB after `voice shrink`.

- **Enough free memory:** the model loads, even at critical memory pressure. A large local LLM that leaves room doesn't stop `voice`.
- **Not enough:** `voice` refuses instead of pushing the machine into swap. The message says how much the model needs, how much is free, and which process uses the most memory.
- **Free memory can't be read:** `voice` falls back to macOS's memory-pressure level and refuses only at critical.

`--force` loads anyway.

### Privacy

- **Audio:** your speech is recorded into memory, transcribed and discarded.
- **Transcript:** the text goes to your clipboard, and to your cursor with `--paste`. In a terminal, `voice listen` also prints it. On the clipboard it is marked concealed, the [nspasteboard.org](http://nspasteboard.org) convention that tells clipboard-history apps to leave it out of their history. Notifications say how many words were heard, never what they were, because macOS keeps notification text.
- **Universal Clipboard:** when Handoff is on, macOS can share the clipboard with your other nearby Apple devices. Turn off Handoff in **System Settings > General > AirDrop & Handoff** to keep the text on this Mac.
- **Network:** after `voice setup`, `voice` makes no network requests. Every other command sets `HF_HUB_OFFLINE=1` before any model library is imported.
- **Voice chat:** what you say is typed into Claude Code, or the agent you picked, as your message, so it goes wherever that agent's messages go. With Copilot CLI and Antigravity, the hook reads the reply back from the agent's own session file to speak it. Until the agent reports that message, a copy stays in `~/.local/state/claude-voice/chat-<pid>.unsent.txt`, readable only by you, so a message that never arrives is not lost. The summary Claude speaks is played locally and never stored.
- **Voice chat and other programs:** any program running as you can reach a session's socket and turn its loop on, the same as `voice chat --toggle`, and the start sound plays when it does. It can also send a made-up prompt or reply, so the loop stops listening or speaks text of its choosing, or turn the loop off. While the microphone is open, any sound it hears, including speech another program plays, is typed in as your message. A leading `/`, `!` or `#` is stripped first, so it arrives as plain text and can't run a slash command, a shell command or a memory write.
- **Files:** `voice` keeps its lock files, sockets, error logs and microphone calibration (a level per microphone name) and sound measurements (numbers only, no audio), and the voice chat plugin for Copilot CLI (`copilot-plugin/`) and hooks folder for Antigravity (`agy-workspace/`), in `~/.local/state/claude-voice/` (under `$XDG_STATE_HOME` when that is set), a folder only you can read. `voice shrink` writes its copies to `~/.local/share/voice/models/`, each in a folder only you can read. The logs never hold a transcript. `voice` trusts a pid file only while its process is alive and holds a lock on that file, so it never signals a process that has exited.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) to set up a clone and for what a change needs, and [SECURITY.md](SECURITY.md) to report a vulnerability.

## License

The code is [MIT](LICENSE). The models are downloaded separately and keep their own licenses, listed under [Models](#models).
