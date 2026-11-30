// Reports Pi's prompts and replies to a running `voice chat` session.
//
// `voice chat --pi` loads this file with `pi -e`. It speaks the socket contract in
// docs/harness-contract.md: one JSON line per connection to the socket named by
// VOICE_CHAT_SOCKET. Outside a voice chat session the variable is unset and nothing happens.
// A slow or missing session never holds Pi up: each exchange gives up after two seconds.

import net from "node:net";
import path from "node:path";

const TIMEOUT_MS = 2000;

// Only a session's own socket: chat-<pid>.sock in voice's private state folder, as the Python
// hook requires. Whatever answers on the socket adds text to Pi's system prompt.
function sessionSocket(value: string | undefined): string | undefined {
  if (!value || !path.isAbsolute(value)) return undefined;
  const name = path.basename(value);
  if (!/^chat-\d+\.sock$/.test(name) || path.basename(path.dirname(value)) !== "claude-voice") return undefined;
  return value;
}

const SOCKET = sessionSocket(process.env.VOICE_CHAT_SOCKET);

type Answer = { on?: boolean; instruction?: string };

function send(event: Record<string, unknown>, answer: boolean): Promise<Answer | null> {
  return new Promise((resolve) => {
    if (!SOCKET) {
      resolve(null);
      return;
    }
    let done = false;
    let buffer = "";
    const sock = net.createConnection(SOCKET);
    const finish = (value: Answer | null) => {
      if (done) return;
      done = true;
      sock.destroy();
      resolve(value);
    };
    sock.setTimeout(TIMEOUT_MS, () => finish(null));
    sock.on("error", () => finish(null));
    sock.on("close", () => finish(null));
    sock.on("connect", () => {
      sock.write(JSON.stringify(event) + "\n");
      if (!answer) sock.end();
    });
    sock.on("data", (chunk) => {
      buffer += chunk.toString();
      const end = buffer.indexOf("\n");
      if (end < 0) return;
      try {
        finish(JSON.parse(buffer.slice(0, end)));
      } catch {
        finish(null);
      }
    });
  });
}

function replyText(messages: unknown[]): string {
  for (let i = messages.length - 1; i >= 0; i--) {
    const message = messages[i] as { role?: string; content?: unknown };
    if (message?.role !== "assistant" || !Array.isArray(message.content)) continue;
    const text = message.content
      .filter((part: { type?: string; text?: unknown }) => part?.type === "text" && typeof part.text === "string")
      .map((part: { text: string }) => part.text)
      .join("");
    if (text.trim()) return text;
  }
  return "";
}

export default function (pi: any) {
  let reply = "";

  pi.on("before_agent_start", async (event: { prompt: string; systemPrompt: string }) => {
    reply = "";
    const answer = await send({ event: "prompt", text: event.prompt ?? "" }, true);
    if (answer?.on && typeof answer.instruction === "string") {
      return { systemPrompt: `${event.systemPrompt}\n\n${answer.instruction}` };
    }
  });

  pi.on("agent_end", async (event: { messages: unknown[] }) => {
    reply = replyText(event.messages ?? []) || reply;
  });

  // Pi may continue on its own after agent_end; agent_settled says it will not.
  // An aborted run sends nothing, as Claude Code sends no Stop after an interruption.
  pi.on("agent_settled", async (event: { aborted: boolean }) => {
    if (!event.aborted) await send({ event: "reply", text: reply }, false);
    reply = "";
  });

  pi.on("ui_prompt_start", async () => {
    await send({ event: "dialog" }, false);
  });
}
