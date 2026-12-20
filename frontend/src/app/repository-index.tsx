import { useEffect, useState } from "react";

import InvestigationForm from "./investigation-form";

type IndexStatus = {
  status: "not_indexed" | "pending" | "indexing" | "ready" | "unchanged" | "failed";
  active_commit_sha: string | null;
  file_count: number;
  chunk_count: number;
  refreshing: boolean;
  error: string | null;
};

const labels = {
  not_indexed: "Not indexed",
  pending: "Waiting to index…",
  indexing: "Indexing Python files…",
  ready: "Ready",
  unchanged: "Already up to date",
  failed: "Indexing failed",
};

export default function RepositoryIndex({ projectId, request, issue, clearIssue, repository }: {
  issue: { number: number; title: string } | null;
  clearIssue: () => void;
  repository: string;
  projectId: string;
  request: <T>(path: string, options?: RequestInit) => Promise<T>;
}) {
  const [index, setIndex] = useState<IndexStatus | null>(null);
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);
  const [submitting, setSubmitting] = useState(false);
  const base = `/projects/${projectId}`;

  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      try {
        const result = await request<IndexStatus>(base + "/index/status", { signal: controller.signal });
        if (controller.signal.aborted) return;
        setIndex(result);
        setError("");
        if (result.status === "pending" || result.status === "indexing") {
          timer = setTimeout(poll, 2000);
        }
      } catch (err) {
        if (!controller.signal.aborted) setError(err instanceof Error ? err.message : "Unable to load index status.");
      }
    }
    void poll();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [attempt, base, request]);

  const sha = index?.active_commit_sha;
  const working = submitting || index?.status === "pending" || index?.status === "indexing";

  async function start() {
    setSubmitting(true);
    try {
      setIndex(await request<IndexStatus>(base + (sha ? "/refresh" : "/index"), { method: "POST" }));
      setAttempt(value => value + 1);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to start indexing.");
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <>
      <section aria-labelledby="index-title" className="grid gap-2 rounded-xl border border-divider p-4">
        <h3 id="index-title" className="font-semibold">Repository index</h3>
        <p className="text-sm text-muted">Indexing sends Python code and file paths to Google Gemini, including private code.</p>
        <p role="status" className="text-sm text-muted">
          {index?.refreshing ? "Refreshing repository…" : index ? labels[index.status] : error ? "Status unavailable" : "Loading…"}
        </p>
        {sha && <p className="text-sm text-muted">
          Indexed commit <code title={sha}>{sha.slice(0, 8)}</code> · {index.file_count} files · {index.chunk_count} chunks
        </p>}
        {(error || index?.error) && <p role="alert" className="feedback error">{error || index?.error}</p>}
        {error ? <button type="button" className="mode-button justify-self-start" onClick={() => setAttempt(value => value + 1)}>
          Retry loading status
        </button> : index && <button type="button" className="mode-button justify-self-start" disabled={working} onClick={start}>
          {sha ? "Refresh repository" : index.status === "failed" ? "Retry indexing" : "Index repository"}
        </button>}
      </section>
      <InvestigationForm key={sha ?? "unindexed"} base={base} repository={repository}
        ready={Boolean(sha)} request={request} issue={issue} clearIssue={clearIssue} />
    </>
  );
}
