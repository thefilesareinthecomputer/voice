# Harness contract

How an agent harness reports to `voice chat`.

A harness is the terminal program you talk to, such as Claude Code.
A session is one running `voice chat`, which owns that terminal.
The loop is the session's spoken mode: listen, send, speak the reply.
The user turns it off and on with Control+Q, and it starts on.
Claude Code, Codex, GitHub Copilot CLI, Pi and Antigravity are built in.
Any other harness can join by speaking this contract itself.
It then needs no change to `voice`.

## Running it

```bash
voice chat --harness PROGRAM [options for PROGRAM]
voice chat --harness PROGRAM -- [options for PROGRAM]
```

`voice chat` looks `PROGRAM` up on `PATH` and runs it in the terminal.
Every option `voice` does not know goes to `PROGRAM` unchanged.
`voice` keeps its own options: `--force`, `--silence` and the agent flags.
Everything after `--` goes to `PROGRAM`, even those.

A built-in name such as `--harness codex` runs the built-in adapter.

The program gets two environment variables:

| Variable | Value |
|---|---|
| `VOICE_CHAT_SOCKET` | Path of the session's Unix socket |
| `VOICE_CHAT_HARNESS` | The name the session was started with |

Outside a voice chat session `VOICE_CHAT_SOCKET` is unset.
The harness then does nothing.

## Sending an event

1. Connect to `VOICE_CHAT_SOCKET` as a stream socket.
2. Write one JSON object on one line, ending in `\n`.
3. For `prompt`, read one JSON line back. For the others, close.

Send one event per connection.
Keep a line under 1 MB.
Give up after about two seconds, and ignore every error.
A missing or slow session must never hold up or fail the harness.

## Events

### prompt

Send it when the user's message is submitted, before the model runs.

```json
{"event": "prompt", "text": "the message as submitted"}
```

The session answers with one line:

```json
{"on": true, "instruction": "Voice chat is on: ..."}
```

or `{"on": false}`.

While `on` is true, add `instruction` to the model's context for this turn only.
It asks the model to end its reply with one `<speak>...</speak>` line.
When the model will report back on its own, such as while background agents run, it opens the line with `<speak wait>` instead.
The session speaks that line too, but keeps the microphone closed until the next reply, until the user presses Control+Q, or for at most 15 minutes.
This helps only a harness that starts a turn on its own when background work ends and then sends its `reply`.
While `on` is false, add nothing, and the harness behaves as usual.
A harness that cannot drop context per turn, such as one that relies on a prompt cache, may instead add the instruction once and keep it while `on` stays true.
It then adds it again when the instruction text changes, and adds a short note that voice chat is off when `on` turns false.
Either way, it sends `prompt` on every turn and acts on that turn's answer.

Send `text` exactly as submitted.
The session uses it to tell when a message it typed has arrived.

### reply

Send it once the agent has finished and will not continue on its own.

```json
{"event": "reply", "text": "the full text of the final reply"}
```

The session speaks the `<speak>...</speak>` line, then listens again.
It speaks the line only when it ends `text`, with nothing but whitespace after it.
Send the reply as the model wrote it, without trimming or appending.
Markdown marks are dropped, and the spoken line keeps its first 400 characters.
A reply with no such line skips straight to listening.
After the user interrupts a turn with Escape or Control+C, send nothing.
The session sees those keys itself and reopens the microphone.

### dialog

Send it just before a question or permission prompt opens.

```json
{"event": "dialog"}
```

While a dialog is open, the session holds what the user says.
It types the message in when the turn ends, so a dialog never swallows it.

### notice

Optional. Send it when the harness needs the user's attention mid-turn.

```json
{"event": "notice", "text": "Needs your permission to run a command", "dialog": true}
```

The session speaks `text` only while the loop is on, a turn is running,
and nothing else is being spoken or heard. It keeps the first 400 characters.
Set `dialog` to true when a dialog is on screen.

## How the session types

The session types the user's words into the terminal and presses Enter.
It uses a bracketed paste when the program has turned that on.
It strips a leading `/`, `!` or `#`, so speech never runs a command.
Control+Q belongs to the session and never reaches the harness.
Every other key goes through.

## Examples

`src/voice/pi_extension.ts` speaks this contract for Pi.
It is about 90 lines and a good starting point.

A minimal sender in Python:

```python
import json, os, socket

def send(event: dict, answer: bool = False) -> dict | None:
    path = os.environ.get("VOICE_CHAT_SOCKET")
    if not path:
        return None
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(2)
            sock.connect(path)
            sock.sendall(json.dumps(event).encode() + b"\n")
            return json.loads(sock.makefile().readline()) if answer else None
    except (OSError, ValueError):
        return None
```

## Built-in harnesses

Claude Code, Codex, Copilot and Antigravity report through their own hooks.
Each hook runs `voice chat --hook`, which passes the payload to the session.
Pi loads `pi_extension.ts`, which speaks this contract directly.
The Copilot plugin and the Antigravity hooks folder go in the state folder: `~/.local/state/claude-voice/`,
or `$XDG_STATE_HOME/claude-voice/` when that variable holds an absolute path.

| Harness | How `voice chat` starts it |
|---|---|
| Claude Code | `--settings` with hooks, for this session only |
| Codex | `-c hooks.*` options; Codex asks once to trust them |
| Copilot CLI | `--plugin-dir` with a plugin in the state folder |
| Pi | `-e` with `pi_extension.ts` |
| Antigravity | `--add-dir` with a folder in the state folder that holds `.agents/hooks.json` |

Antigravity has no hook for a submitted prompt.
Its `PreInvocation` hook runs before every model call, and the first of a turn is sent as the `prompt`.
Its `Stop` payload names the transcript, and the hook reads the reply from there.
A subagent's events and an interrupted turn are not sent.
The instruction goes in as a system message, which Antigravity keeps in the conversation.
It is added with every prompt while the loop is on: added once and kept, it was followed for one reply only.
