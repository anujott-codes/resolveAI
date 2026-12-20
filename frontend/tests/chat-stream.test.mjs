import assert from "node:assert/strict";
import test from "node:test";
import { readEvents } from "../src/app/chat-stream.ts";

test("decodes split UTF-8, ignores heartbeat frames and preserves ordering", async () => {
  const bytes = new TextEncoder().encode(
    ': keep-alive\r\n\r\nevent: text_delta\r\ndata: {"text":"café"}\r\n\r\nevent: message_completed\ndata: {}\n\n'
  );
  const response = new Response(new ReadableStream({
    start(controller) {
      for (const byte of bytes) controller.enqueue(Uint8Array.of(byte));
      controller.close();
    },
  }));
  const received = [];
  await readEvents(response, (name, data) => received.push([name, JSON.parse(data)]));
  assert.deepEqual(received, [["text_delta", { text: "café" }], ["message_completed", {}]]);
});

test("surfaces server errors and detects truncated responses", async () => {
  await assert.rejects(readEvents(new Response('event: error\ndata: {"detail":"Retry"}\n\n'), () => {}), /Retry/);
  await assert.rejects(readEvents(new Response('event: text_delta\ndata: {}\n\n'), () => {}), /interrupted/);
});
