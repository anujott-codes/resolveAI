"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import RepositoryIndex from "./repository-index";

type Connection = { connected: boolean; login: string | null };
type Repository = { id: number; full_name: string; private: boolean };
type Project = { id: string; full_name: string };
type Issue = { number: number; title: string; state: string; html_url: string };
type IssuePage = { items: Issue[]; has_more: boolean };

function message(error: unknown) {
  return error instanceof Error ? error.message : "Couldn’t complete the request. Try again.";
}

function issueLink(url: string) {
  try {
    const parsed = new URL(url);
    return parsed.origin === "https://github.com" ? parsed.href : undefined;
  } catch {
    return undefined;
  }
}

function authorizeInPopup(popup: Window, url: string, state: string, signal: AbortSignal) {
  return new Promise<string>((resolve, reject) => {
    const channel = new BroadcastChannel(`resolveai-github-${state}`);

    function finish(code?: string, error?: string) {
      clearTimeout(timeout);
      signal.removeEventListener("abort", cancel);
      channel.close();
      popup.close();
      if (code) resolve(code);
      else reject(new Error(error ?? "GitHub authorization was canceled."));
    }

    function cancel() {
      finish();
    }

    channel.onmessage = ({ data }) => {
      if (data?.state === state) finish(typeof data.code === "string" ? data.code : undefined);
    };
    const timeout = setTimeout(() => finish(undefined, "GitHub authorization timed out. Try again."), 10 * 60 * 1000);
    signal.addEventListener("abort", cancel, { once: true });
    if (signal.aborted) cancel();
    else popup.location.href = url;
  });
}

export default function GitHubProjects({ token, apiUrl, onSessionExpired }: {
  token: string;
  apiUrl: string;
  onSessionExpired: () => void;
}) {
  const [connection, setConnection] = useState<Connection | null>(null);
  const [projects, setProjects] = useState<Project[]>([]);
  const [repositories, setRepositories] = useState<Repository[] | null>(null);
  const [repositoryId, setRepositoryId] = useState("");
  const [projectId, setProjectId] = useState("");
  const [selectedIssue, setSelectedIssue] = useState<Issue | null>(null);
  const [issues, setIssues] = useState<IssuePage | null>(null);
  const [issueState, setIssueState] = useState<"open" | "closed">("open");
  const [page, setPage] = useState(1);
  const [pending, setPending] = useState("");
  const [loading, setLoading] = useState(true);
  const [issuesLoading, setIssuesLoading] = useState(false);
  const [error, setError] = useState("");
  const [issuesError, setIssuesError] = useState("");
  const [notice, setNotice] = useState("");
  const [attempt, setAttempt] = useState(0);
  const [issueAttempt, setIssueAttempt] = useState(0);
  const activeOAuth = useRef<AbortController | null>(null);
  const expireSession = useRef(onSessionExpired);
  useEffect(() => { expireSession.current = onSessionExpired; }, [onSessionExpired]);

  const request = useCallback(async <T,>(path: string, options?: RequestInit): Promise<T> => {
    const response = await fetch(`${apiUrl}${path}`, {
      ...options,
      headers: {
        Authorization: `Bearer ${token}`,
        ...(options?.body ? { "Content-Type": "application/json" } : {}),
      },
      cache: "no-store",
    });
    if (response.status === 401) expireSession.current();
    if (!response.ok) {
      const problem = await response.json().catch(() => null);
      throw new Error(typeof problem?.detail === "string" ? problem.detail : "ResolveAI couldn’t complete the request.");
    }
    if (response.headers.get("content-type")?.startsWith("text/event-stream")) return response as T;
    return response.status === 204 ? undefined as T : response.json();
  }, [apiUrl, token]);

  useEffect(() => {
    const controller = new AbortController();
    const options = { signal: controller.signal };
    setLoading(true);
    setError("");
    void Promise.allSettled([
      request<Connection>("/github/connection", options),
      request<Project[]>("/projects", options),
    ]).then(([github, saved]) => {
      if (controller.signal.aborted) return;
      if (github.status === "fulfilled") setConnection(github.value);
      else setError(message(github.reason));
      if (saved.status === "fulfilled") setProjects(saved.value);
      else setError(message(saved.reason));
      setLoading(false);
    });
    return () => controller.abort();
  }, [attempt, request]);

  useEffect(() => {
    if (!connection?.connected || !projectId) return;
    const controller = new AbortController();
    setIssues(null);
    setIssuesError("");
    setIssuesLoading(true);
    void request<IssuePage>(`/projects/${projectId}/issues?state=${issueState}&page=${page}`, {
      signal: controller.signal,
    }).then((data) => {
      if (!controller.signal.aborted) setIssues(data);
    }).catch((error: unknown) => {
      if (!controller.signal.aborted) setIssuesError(message(error));
    }).finally(() => {
      if (!controller.signal.aborted) setIssuesLoading(false);
    });
    return () => controller.abort();
  }, [connection, issueAttempt, issueState, page, projectId, request]);

  useEffect(() => { setSelectedIssue(null); }, [projectId, connection]);

  useEffect(() => () => activeOAuth.current?.abort(), []);

  async function run(action: string, work: () => Promise<void>) {
    setPending(action);
    setError("");
    setNotice("");
    try {
      await work();
    } catch (error) {
      setError(message(error));
    } finally {
      setPending("");
    }
  }

  function connect() {
    if (typeof BroadcastChannel !== "function") {
      setError("This browser can’t connect GitHub. Try a current browser.");
      return;
    }
    const popup = window.open("about:blank", "_blank", "popup,width=580,height=740");
    if (!popup) {
      setError("Allow popups for ResolveAI and try connecting again.");
      return;
    }
    popup.opener = null;
    popup.document.body.textContent = "Opening GitHub…";
    const controller = new AbortController();
    activeOAuth.current = controller;
    void run("connect", async () => {
      try {
        const start = await request<{ authorization_url: string; state: string }>("/github/connect", {
          method: "POST", signal: controller.signal,
        });
        if (popup.closed) throw new Error("GitHub authorization was canceled.");
        const code = await authorizeInPopup(popup, start.authorization_url, start.state, controller.signal);
        setPending("complete");
        const connected = await request<Connection>("/github/connect/complete", {
          method: "POST", body: JSON.stringify({ code, state: start.state }), signal: controller.signal,
        });
        setRepositories(null);
        setRepositoryId("");
        setConnection(connected);
      } finally {
        popup.close();
        activeOAuth.current = null;
      }
    });
  }

  function disconnect() {
    if (!window.confirm("Disconnect GitHub and delete local source and indexes for all your projects? Projects will remain. Reindex after reconnecting.")) return;
    void run("disconnect", async () => {
      const result = await request<{ revocation: string }>("/github/connection", { method: "DELETE" });
      setConnection({ connected: false, login: null });
      setRepositories(null);
      setRepositoryId("");
      setIssues(null);
      if (result.revocation === "unconfirmed") {
        setNotice("Disconnected from ResolveAI. GitHub didn’t confirm revocation. You can revoke access in GitHub settings.");
      } else {
        setNotice("GitHub disconnected.");
      }
    });
  }

  function loadRepositories() {
    void run("repositories", async () => {
      const items = await request<Repository[]>("/github/repositories");
      setRepositories(items);
      setRepositoryId("");
    });
  }

  function createProject() {
    void run("create", async () => {
      const project = await request<Project>("/projects", {
        method: "POST", body: JSON.stringify({ repository_id: Number(repositoryId) }),
      });
      setProjects((saved) => [...saved, project].sort((a, b) => a.full_name.localeCompare(b.full_name)));
      setPage(1);
      setProjectId(project.id);
      setRepositoryId("");
      setNotice("Project created.");
    });
  }

  function deleteProject(project: Project) {
    if (!window.confirm(`Delete the ResolveAI project for ${project.full_name}?`)) return;
    void run("delete", async () => {
      await request<void>(`/projects/${project.id}`, { method: "DELETE" });
      setProjects((saved) => saved.filter(({ id }) => id !== project.id));
      if (projectId === project.id) setProjectId("");
      setNotice("Project deleted.");
    });
  }

  const busy = loading || Boolean(pending);

  return (
    <div className="mt-7 grid gap-6 border-t border-divider pt-5">
      <section aria-labelledby="github-title" className="grid gap-3">
        <h2 id="github-title" className="text-lg font-semibold">GitHub</h2>
        {loading ? <p role="status">Loading GitHub and projects…</p> : connection && <>
          <p className="text-sm text-muted">
            {connection.connected ? `Connected as @${connection.login}` : "Connect a GitHub account to browse repositories."}
          </p>
          <div className="flex flex-wrap gap-x-4">
            <button className="mode-button" type="button" disabled={busy} onClick={connect}>
              {connection.connected ? "Reconnect GitHub" : "Connect GitHub"}
            </button>
            {connection.connected && <>
              <button className="mode-button" type="button" disabled={busy} onClick={disconnect}>Disconnect</button>
              <button className="mode-button" type="button" disabled={busy} onClick={loadRepositories}>
                {pending === "repositories" ? "Loading repositories…" : "Browse repositories"}
              </button>
            </>}
            {pending === "connect" && <button className="mode-button" type="button" onClick={() => activeOAuth.current?.abort()}>
              Cancel connection
            </button>}
          </div>
        </>}
        {!loading && !connection && <button className="mode-button justify-self-start" type="button" onClick={() => setAttempt(attempt + 1)}>
          Retry loading GitHub
        </button>}
        {connection?.connected && repositories?.length === 0 && <p className="text-sm text-muted">
          No repositories available. Install the ResolveAI GitHub App on repositories you can access, then browse again.
        </p>}
        {connection?.connected && repositories && repositories.length > 0 && <>
          <div className="grid gap-1.5">
            <label htmlFor="github-repository">Repository</label>
            <select id="github-repository" className="project-select" value={repositoryId} disabled={busy}
              onChange={(event) => setRepositoryId(event.target.value)}>
              <option value="">Select a repository</option>
              {repositories.map((repo) => <option key={repo.id} value={repo.id}>
                {repo.full_name}{repo.private ? " (private)" : ""}
              </option>)}
            </select>
          </div>
          <button className="primary-button" type="button" disabled={busy || !repositoryId} onClick={createProject}>
            {pending === "create" ? "Creating project…" : "Create project"}
          </button>
        </>}
        {error && <p className="feedback error" role="alert">{error}</p>}
        {notice && <p className="feedback" role="status">{notice}</p>}
      </section>
      <section aria-labelledby="projects-title" className="grid gap-3">
        <h2 id="projects-title" className="text-lg font-semibold">Projects</h2>
        {!loading && projects.length === 0 && <p className="text-sm text-muted">No projects yet.</p>}
        <ul className="grid gap-1">
          {projects.map((project) => <li key={project.id} className="flex flex-wrap items-center justify-between gap-x-3 border-b border-divider">
            <button className="mode-button break-all text-left" type="button" aria-pressed={project.id === projectId}
              onClick={() => { setProjectId(project.id); setPage(1); }}>
              {project.full_name}
            </button>
            <button className="mode-button" type="button" disabled={busy} aria-label={`Delete ${project.full_name}`}
              onClick={() => deleteProject(project)}>Delete</button>
          </li>)}
        </ul>
        {projectId && (connection?.connected
          ? <RepositoryIndex key={projectId} projectId={projectId} request={request}
              repository={projects.find(project => project.id === projectId)?.full_name ?? ""}
              issue={selectedIssue} clearIssue={() => setSelectedIssue(null)} />
          : <p className="text-sm text-muted">Connect GitHub to index this project.</p>)}
        {projectId && <section aria-labelledby="issues-title" className="grid gap-2">
          <h3 id="issues-title" className="font-semibold">Issues</h3>
          {!connection?.connected ? <p className="text-sm text-muted">Connect GitHub to view issues.</p> : <>
            <div className="grid gap-1.5">
              <label htmlFor="github-issue-state">Issue state</label>
              <select id="github-issue-state" className="project-select" value={issueState} onChange={(event) => {
                setIssueState(event.target.value === "closed" ? "closed" : "open");
                setPage(1);
              }}>
                <option value="open">Open</option>
                <option value="closed">Closed</option>
              </select>
            </div>
            {issuesLoading && <p role="status">Loading issues…</p>}
            {issuesError && <>
              <p className="feedback error" role="alert">{issuesError}</p>
              <button className="mode-button justify-self-start" type="button" onClick={() => setIssueAttempt(issueAttempt + 1)}>Retry loading issues</button>
            </>}
            {issues && <>
              {issues.items.length === 0 ? <p className="text-sm text-muted">No issues on this page.</p> :
                <ul className="grid gap-2 text-sm">
                  {issues.items.map((issue) => <li key={issue.number} className="flex items-center justify-between gap-3">
                    <a className="break-words text-accent underline" href={issueLink(issue.html_url)} target="_blank" rel="noreferrer">
                      #{issue.number} {issue.title}
                    </a>
                    <button type="button" className="mode-button" aria-label={`Investigate issue #${issue.number}`}
                      onClick={() => {
                        setSelectedIssue(issue);
                        document.getElementById("investigation-query")?.focus();
                      }}>Investigate</button>
                  </li>)}
                </ul>}
              {(page > 1 || issues.has_more) && <div className="flex flex-wrap gap-x-4">
                <button className="mode-button" type="button" disabled={page === 1} onClick={() => setPage(page - 1)}>Previous page</button>
                <button className="mode-button" type="button" disabled={!issues.has_more} onClick={() => setPage(page + 1)}>Next page</button>
              </div>}
            </>}
          </>}
        </section>}
      </section>
    </div>
  );
}
