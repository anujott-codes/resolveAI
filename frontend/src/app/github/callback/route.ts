import { randomBytes } from "node:crypto";

export function GET() {
  const nonce = randomBytes(16).toString("base64");
  return new Response(`<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>GitHub authorization · ResolveAI</title></head>
<body>
  <p id="status">Return to ResolveAI to finish connecting GitHub. You can close this window.</p>
  <script nonce="${nonce}">
    const params = new URLSearchParams(location.search);
    history.replaceState(null, "", location.pathname);
    const state = params.get("state");
    if (state && /^[A-Za-z0-9_-]{43}$/.test(state) && typeof BroadcastChannel === "function") {
      const channel = new BroadcastChannel("resolveai-github-" + state);
      channel.postMessage({ code: params.get("code"), state });
      channel.close();
    }
  </script>
</body>
</html>`, {
    headers: {
      "Content-Type": "text/html; charset=utf-8",
      "Cache-Control": "no-store",
      "Referrer-Policy": "no-referrer",
      "Content-Security-Policy": `default-src 'none'; script-src 'nonce-${nonce}'; base-uri 'none'; frame-ancestors 'none'`,
    },
  });
}
