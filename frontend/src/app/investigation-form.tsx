import { useEffect, useRef, useState } from "react";

type Citation = {
  id: string;
  commit_sha: string;
  file_path: string;
  start_line: number;
  end_line: number;
};

type Result = {
  status: "completed" | "partial" | "insufficient_evidence";
  answer: string;
  citations: Citation[];
  commit_sha: string;
  warnings: string[];
};

function Answer({ result, repository }: { result: Result; repository: string }) {
  return (
    <article className="grid min-w-0 gap-3 border-l-2 border-accent pl-4 text-sm leading-relaxed">
      <h4 className="font-semibold" role="status">
        {result.status === "completed" ? "Answer" : result.status === "partial" ? "Partial answer" : "Insufficient evidence"}
        <code className="ml-2 font-normal text-muted" title={result.commit_sha}>{result.commit_sha.slice(0, 8)}</code>
      </h4>
      {result.answer.split(/\x60{3}/).map((part, i) => i % 2
        ? <pre key={i} className="overflow-x-auto rounded-lg bg-canvas p-3"><code>{part.replace(/^[\w+-]*\n/, "")}</code></pre>
        : <div key={i} className="whitespace-pre-wrap [overflow-wrap:anywhere]">{part.trim()}</div>)}
      {result.citations.length > 0 && <ul aria-label="Source citations" className="grid gap-1">
        {result.citations.map(c => {
          const path = c.file_path.split("/").map(encodeURIComponent).join("/");
          const href = `https://github.com/${repository}/blob/${c.commit_sha}/${path}#L${c.start_line}-L${c.end_line}`;
          return <li key={c.id}><a className="break-all font-mono text-accent underline underline-offset-4"
            href={href} target="_blank" rel="noreferrer">[{c.id}] {c.file_path} · L{c.start_line}–{c.end_line}</a></li>;
        })}
      </ul>}
      {result.warnings.map(warning => <p className="feedback" key={warning}>{warning}</p>)}
    </article>
  );
}

export default function InvestigationForm({ base, repository, ready, request, issue, clearIssue }: {
  base: string;
  repository: string;
  ready: boolean;
  request: <T>(path: string, options?: RequestInit) => Promise<T>;
  issue: { number: number; title: string } | null;
  clearIssue: () => void;
}) {
  const [query, setQuery] = useState("");
  const [result, setResult] = useState<Result | null>(null);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const active = useRef<AbortController | null>(null);

  useEffect(() => {
    setResult(null);
    setError("");
    setPending(false);
    return () => active.current?.abort();
  }, [issue?.number]);

  async function submit() {
    const controller = new AbortController();
    active.current = controller;
    setPending(true);
    setResult(null);
    setError("");
    try {
      const data = await request<Result>(base + "/investigate", {
        method: "POST", signal: controller.signal,
        body: JSON.stringify({ issue_number: issue?.number, query: query.trim() || undefined }),
      });
      if (!controller.signal.aborted) setResult(data);
    } catch (err) {
      if (!controller.signal.aborted) setError(err instanceof Error ? err.message : "Investigation failed.");
    } finally {
      if (!controller.signal.aborted) setPending(false);
    }
  }

  return (
    <section aria-labelledby="investigation-title" className="grid min-w-0 gap-4 py-2">
      <h3 className="font-semibold" id="investigation-title">Investigate repository</h3>
      <form className="grid min-w-0 gap-3" onSubmit={event => { event.preventDefault(); void submit(); }}>
        {issue && <div className="feedback flex items-center justify-between gap-3">
          <span className="break-words">#{issue.number} {issue.title}</span>
          <button className="mode-button" type="button" onClick={clearIssue}>Clear</button>
        </div>}
        <label htmlFor="investigation-query">{issue ? "Additional instructions (optional)" : "Ask about this codebase"}
          <textarea id="investigation-query" className="project-select w-full resize-y text-base" rows={3}
            placeholder={issue ? "Focus on a specific file or symptom…" : "Describe a bug or ask how a function works…"}
            value={query} maxLength={4000} disabled={pending} onChange={event => setQuery(event.target.value)} />
        </label>
        <p className="text-sm text-muted">Gemini receives your question, issue details and relevant source excerpts, including private code.</p>
        {!ready && <p className="feedback">Index this repository before investigating.</p>}
        <button type="submit" className="primary-button" disabled={!ready || pending || (!issue && !query.trim())}>
          {pending ? "Investigating…" : issue ? `Investigate #${issue.number}` : "Investigate repository"}
        </button>
      </form>
      {pending && <p role="status" className="text-sm text-muted">Checking the indexed source for evidence…</p>}
      {error && <p role="alert" className="feedback error">{error}</p>}
      {result && <Answer result={result} repository={repository} />}
    </section>
  );
}
