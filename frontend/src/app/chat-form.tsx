import { useEffect, useRef, useState } from "react";
import { readEvents } from "./chat-stream";

type Chat = { id: string; title: string; issue_number: number | null };
type Message = {
  id: string; sequence: number; role: "assistant" | "user"; content: string; status: string;
  commit_sha: string; issue_number: number | null; warnings: string[];
  citations: { id: string; file_path: string; start_line: number; end_line: number }[];
  proposed_changes: { file_path: string; explanation: string; diff: string; start_line: number }[];
};
type Action = {
  id: string; message_id: string; repository: string; issue_number: number;
  payload: { kind: string; value: string }; status: string; result: string | null; expires_at: string;
};
type Props = {
  base: string; repository: string; sha?: string | null;
  request: <T>(path: string, options?: RequestInit) => Promise<T>;
  issue: { number: number; title: string } | null;
  clearIssue: () => void;
};

function Copy({ text }: { text: string }) {
  const [label, setLabel] = useState("Copy");
  return <button type="button" className="mode-button" onClick={async () => {
    try { await navigator.clipboard.writeText(text); setLabel("Copied"); }
    catch { setLabel("Select and copy manually"); }
  }}>{label}</button>;
}

function Entry({ msg, sha, repository }: { msg: Message; sha?: string | null; repository: string }) {
  const assistant = msg.role === "assistant";
  return <article className="grid min-w-0 gap-2 border-l-2 border-divider pl-3 text-sm leading-relaxed [overflow-wrap:anywhere]">
    <div className="flex flex-wrap items-center gap-2">
      <strong className="text-accent">{assistant ? "ResolveAI" : "You"}</strong>
      {msg.issue_number && <span>#{msg.issue_number}</span>}
      {assistant && <code title={msg.commit_sha}>{msg.commit_sha.slice(0, 8)}</code>}
      {msg.status !== "completed" && <span>{msg.status.replaceAll("_", " ")}</span>}
    </div>
    {assistant && sha !== msg.commit_sha &&
      <p className="feedback">Historical answer. The original local snapshot is unavailable.</p>}
    {msg.content.split(/`{3}/).map((part, i) => i % 2
      ? <div key={i} className="min-w-0"><pre className="overflow-auto rounded-lg bg-canvas p-3">{part}</pre>
          <Copy text={part.replace(/^[\w+-]*\n/, "")} /></div>
      : <p key={i} className="whitespace-pre-wrap">{part}</p>)}
    {msg.citations.map(c => <a key={c.id} className="text-accent underline" target="_blank" rel="noreferrer"
      href={`https://github.com/${repository}/blob/${msg.commit_sha}/${c.file_path.split("/").map(encodeURIComponent).join("/")}#L${c.start_line}-L${c.end_line}`}>
      [{c.id}] {c.file_path} · L{c.start_line}–{c.end_line}</a>)}
    {msg.warnings.map(w => <p key={w} className="text-muted">{w}</p>)}
    {msg.proposed_changes.map(c => <section className="min-w-0" key={c.file_path + ":" + c.start_line}>
      <strong>Proposed change · {c.file_path}</strong>
      <p>{c.explanation}</p>
      <pre className="overflow-auto rounded-lg bg-canvas p-3">{c.diff.split("\n").map((line, i) =>
        <span key={i} className={line.startsWith("+") ? "text-green-800" : line.startsWith("-") ? "text-red-800" : ""}>
          {line}{"\n"}</span>)}</pre>
      <Copy text={c.diff} />
    </section>)}
  </article>;
}

export default function ChatForm({ base, repository, request, issue, clearIssue, sha }: Props) {
  const root = base + "/chats";
  const [chats, setChats] = useState<Chat[]>([]);
  const [id, setId] = useState("");
  const [messages, setMessages] = useState<Message[]>([]);
  const [actions, setActions] = useState<Action[]>([]);
  const [query, setQuery] = useState("");
  const [cleared, setCleared] = useState(false);
  const [live, setLive] = useState("");
  const [activity, setActivity] = useState("");
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [refresh, setRefresh] = useState(0);
  const active = useRef<AbortController | null>(null);
  const chat = chats.find(c => c.id === id);
  const number = issue?.number ?? (cleared ? null : chat?.issue_number);
  const path = root + "/" + id;

  function fail(err: unknown) {
    setError(err instanceof Error ? err.message : "Unable to load chat.");
  }

  useEffect(() => () => active.current?.abort(), []);
  useEffect(() => {
    const controller = new AbortController();
    const options = { signal: controller.signal };
    setLoading(true);
    async function load() {
      const list = await request<Chat[]>(root, options);
      const selected = list.find(c => c.id === id) ?? list[0];
      const url = root + "/" + selected?.id;
      const history = selected ? await request<Message[]>(url + "/messages", options) : [];
      const approvals = selected ? await request<Action[]>(url + "/actions", options) : [];
      if (controller.signal.aborted) return;
      setChats(list);
      setId(selected?.id ?? "");
      setMessages(history);
      setActions(approvals);
    }
    load().catch(err => {
      if (!controller.signal.aborted) { setMessages([]); setActions([]); setChats([]); fail(err); }
    }).finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [id, request, root, refresh, sha]);

  function switchChat(next: string) {
    setMessages([]); setActions([]); setId(next); setError(""); setQuery(""); setCleared(false); clearIssue();
  }

  async function perform(fn: (signal: AbortSignal) => Promise<void>) {
    const controller = new AbortController();
    active.current = controller;
    setBusy(true); setError("");
    try { await fn(controller.signal); }
    catch (err) { if (!controller.signal.aborted) fail(err); }
    finally {
      if (!controller.signal.aborted) {
        setBusy(false); setActivity(""); setLive(""); setRefresh(value => value + 1);
      }
    }
  }

  async function send(signal: AbortSignal) {
    const selected = chat ?? await request<Chat>(root, { method: "POST", signal });
    if (!chat) setId(selected.id);
    setActivity("Starting investigation…");
    const response = await request<Response>(root + "/" + selected.id + "/messages", {
      method: "POST", signal, body: JSON.stringify({ query: query.trim() || undefined, issue_number: number ?? null }),
    });
    await readEvents(response, (event, data) => {
      const value = JSON.parse(data);
      if (event === "activity") setActivity(value.message);
      if (event === "text_delta") setLive(previous => previous + value.text);
      if (event === "message_completed") { setQuery(""); setCleared(false); clearIssue(); }
    });
  }

  const disabled = busy || loading;
  return <section className="grid min-w-0 gap-4 py-2" aria-label="Project chats">
    <div className="flex flex-wrap items-center gap-x-4">
      <h3 className="mr-auto font-semibold">Chats</h3>
      <button className="mode-button" disabled={disabled} onClick={() => perform(async signal => {
        const row = await request<Chat>(root, { method: "POST", signal });
        switchChat(row.id);
      })}>New chat</button>
      {chat && <>
        <button className="mode-button" disabled={disabled} onClick={() => {
          const title = window.prompt("Chat title", chat.title)?.trim();
          if (title) void perform(async signal => { await request(path, { method: "PATCH", body: JSON.stringify({ title }), signal }); });
        }}>Rename</button>
        <button className="mode-button" disabled={disabled} onClick={() => {
          if (window.confirm("Delete this conversation and all its messages?")) void perform(async signal => {
            await request(path, { method: "DELETE", signal }); switchChat("");
          });
        }}>Delete chat</button>
      </>}
    </div>
    {chat && <select aria-label="Current chat" className="project-select w-full" disabled={disabled}
      value={id} onChange={e => switchChat(e.target.value)}>
      {chats.map(c => <option key={c.id} value={c.id}>{c.title}</option>)}
    </select>}
    {loading && <p role="status">Loading conversation…</p>}
    {!loading && !messages.length && <p className="text-sm text-muted">Ask a question or select an issue below to begin.</p>}
    {messages[0]?.sequence > 1 && <button className="mode-button" disabled={disabled} onClick={async () => {
      try {
        const older = await request<Message[]>(path + "/messages?before=" + messages[0].sequence);
        setMessages(current => current[0]?.id === messages[0].id ? [...older, ...current] : current);
      } catch (err) { fail(err); }
    }}>Load earlier messages</button>}
    {messages.map(msg => <div className="grid min-w-0 gap-3" key={msg.id}>
      <Entry msg={msg} sha={sha} repository={repository} />
      {actions.filter(a => a.message_id === msg.id).map(a => <section key={a.id} className="rounded-lg border border-divider p-3 text-sm">
        <strong>{a.repository} #{a.issue_number} · {a.payload.kind.replaceAll("_", " ")}</strong>
        <pre className="my-2 whitespace-pre-wrap [overflow-wrap:anywhere]">{a.payload.value}</pre>
        <p role="status">{a.result ?? a.status}</p>
        {a.status === "pending" && <div className="flex gap-4">
          {["approve", "reject"].map(choice => <button key={choice} className="mode-button capitalize" disabled={disabled}
            onClick={() => perform(async signal => {
              await request(path + "/actions/" + a.id + "/" + choice, { method: "POST", signal });
            })}>{choice}</button>)}
        </div>}
      </section>)}
    </div>)}
    {activity && <p className="text-sm text-muted" role="status">{activity}</p>}
    {live && <p className="whitespace-pre-wrap text-sm [overflow-wrap:anywhere]">{live}</p>}
    {error && <p role="alert" className="feedback error">{error}</p>}
    <form className="grid gap-3" onSubmit={e => { e.preventDefault(); void perform(send); }}>
      {number && <div className="feedback flex items-center justify-between gap-2">
        <span>#{number} {issue?.title}</span>
        <button type="button" className="mode-button" disabled={disabled} onClick={() => { clearIssue(); setCleared(true); }}>Clear</button>
      </div>}
      <label htmlFor="investigation-query">{number ? "Additional instructions (optional)" : "Ask about this codebase"}
        <textarea id="investigation-query" className="project-select w-full resize-y text-base" rows={3}
          placeholder="Describe a bug, share an error or ask a follow-up…" disabled={disabled}
          maxLength={4000} value={query} onChange={e => setQuery(e.target.value)} />
      </label>
      <p className="text-sm text-muted">Gemini receives your question, recent conversation, issue details and relevant source excerpts, including private code.</p>
      {!sha && <p className="feedback">Index this repository to send messages.</p>}
      <button type="submit" className="primary-button" disabled={disabled || !sha || (!number && !query.trim())}>
        {activity ? "Investigating…" : "Send message"}
      </button>
    </form>
  </section>;
}
