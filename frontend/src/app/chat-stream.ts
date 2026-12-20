export async function readEvents(response: Response, receive: (event: string, value: string) => void) {
  if (!response.body) throw new Error("Streaming unavailable.");
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let pending = "";
  let complete = false;
  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      pending += value;
      const frames = pending.split(/\r?\n\r?\n/);
      pending = frames.pop() ?? "";
      for (const frame of frames) {
        if (frame.startsWith(":")) continue;
        const lines = frame.split(/\r?\n/);
        const name = lines.find(line => line.startsWith("event:"))?.slice(6).trim();
        const data = lines.filter(line => line.startsWith("data:")).map(line => line.slice(5)).join("\n");
        if (!name || !data) continue;
        if (name === "error") throw new Error(JSON.parse(data).detail);
        receive(name, data);
        if (name === "message_completed") complete = true;
      }
    }
    if (!complete) throw new Error("Response interrupted. Check history before resending.");
  } finally {
    await reader.cancel().catch(() => {});
  }
}
