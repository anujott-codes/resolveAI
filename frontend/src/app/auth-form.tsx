"use client";

import { useEffect, useState } from "react";
import type { FormEvent } from "react";
import GitHubProjects from "./github-projects";

const apiUrl = process.env.NEXT_PUBLIC_API_URL ?? "http://127.0.0.1:8000";

type Identity = { id: string; name: string; email: string };
type AccessToken = { access_token: string; expires_in: number };
type SignedIn = { identity: Identity; expiresAt: number; accessToken: string };

export default function AuthForm() {
  const [mode, setMode] = useState<"login" | "register">("login");
  const [email, setEmail] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [session, setSession] = useState<SignedIn | null>(null);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const registering = mode === "register";

  useEffect(() => {
    if (!session) return;

    const timer = setTimeout(() => {
      setSession(null);
      setNotice("Your session expired. Sign in again to continue.");
    }, Math.max(0, session.expiresAt - Date.now()));
    return () => clearTimeout(timer);
  }, [session]);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const fields = new FormData(form);
    setShowPassword(false);
    setPending(true);
    setError("");
    setNotice("");

    try {
      const response = await fetch(`${apiUrl}/auth/${mode}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(Object.fromEntries(fields)),
      });

      if (response.status === 409) {
        setError("An account already uses this email. Sign in instead.");
        return;
      }
      if (response.status === 401) {
        setError("Incorrect email or password.");
        return;
      }
      if (response.status === 422) {
        setError("Check your entries and try again.");
        return;
      }
      if (!response.ok) {
        setError("ResolveAI couldn’t complete the request. Try again.");
        return;
      }

      form.reset();
      if (registering) {
        const identity: Identity = await response.json();
        setEmail(identity.email);
        setMode("login");
        setNotice("Account created. Sign in to continue.");
        return;
      }

      // Keep the token in React state for authenticated requests.
      const token: AccessToken = await response.json();
      const expiresAt = Date.now() + token.expires_in * 1000;
      const identityResponse = await fetch(`${apiUrl}/auth/me`, {
        headers: { Authorization: `Bearer ${token.access_token}` },
        cache: "no-store",
      });
      if (!identityResponse.ok) {
        setError(identityResponse.status === 401 ? "Sign in again to continue." : "Couldn’t load your account. Try again.");
        return;
      }
      const identity: Identity = await identityResponse.json();
      setSession({ identity, expiresAt, accessToken: token.access_token });
    } catch {
      setError("Couldn’t reach ResolveAI. Try again.");
    } finally {
      setPending(false);
    }
  }

  return (
    <section className="auth-panel" aria-labelledby="auth-title">
      {session ? (
        <>
          <h1 id="auth-title">Welcome, {session.identity.name}</h1>
          <p className="mt-2 break-words text-muted">{session.identity.email}</p>
          <button className="primary-button mt-7" type="button" onClick={() => {
            setSession(null);
            setNotice("You’ve signed out.");
          }}>
            Sign out
          </button>
          <GitHubProjects token={session.accessToken} apiUrl={apiUrl} onSessionExpired={() => {
            setSession(null);
            setNotice("Your session expired. Sign in again to continue.");
          }} />
        </>
      ) : (
        <>
          <h1 id="auth-title">{registering ? "Create your account" : "Sign in"}</h1>
          <form className="mt-7 grid gap-4" method="post" onSubmit={submit} aria-busy={pending}>
            <fieldset className="grid min-w-0 gap-4" disabled={pending}>
              {registering ? (
                <label>
                  Name
                  <input name="name" autoComplete="name" required maxLength={100} />
                </label>
              ) : null}
              <label>
                Email address
                <input name="email" type="email" autoComplete="username" required maxLength={254}
                  value={email} onChange={(event) => setEmail(event.target.value)} />
              </label>
              <div className="grid gap-1.5">
                <label htmlFor="password">Password</label>
                <div className="password-field">
                  <input key={mode} id="password" name="password" type={showPassword ? "text" : "password"}
                    required maxLength={128}
                    minLength={registering ? 8 : undefined}
                    autoComplete={registering ? "new-password" : "current-password"}
                    aria-describedby={registering ? "password-hint" : undefined} />
                  <button
                    className="password-toggle"
                    type="button"
                    aria-label={showPassword ? "Hide password" : "Show password"}
                    onClick={() => setShowPassword((visible) => !visible)}
                  >
                    <svg aria-hidden="true" width="20" height="20" viewBox="0 0 24 24" fill="none"
                      stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round">
                      <path d="M2 12s3.5-6 10-6 10 6 10 6-3.5 6-10 6-10-6-10-6Z" />
                      <circle cx="12" cy="12" r="2.5" />
                      {showPassword ? <path d="m4 4 16 16" /> : null}
                    </svg>
                  </button>
                </div>
                {registering ? <span id="password-hint" className="text-sm font-normal text-muted">Use at least 8 characters.</span> : null}
              </div>
              {error ? <p role="alert" className="feedback error">{error}</p> : null}
              {notice ? <p role="status" className="feedback">{notice}</p> : null}
              <button className="primary-button" type="submit">
                {pending ? "Please wait…" : registering ? "Create account" : "Sign in"}
              </button>
            </fieldset>
          </form>
          <div className="mt-5 flex flex-wrap items-center gap-x-2 border-t border-divider pt-3 text-sm text-muted">
            {registering ? "Already have an account?" : "New to ResolveAI?"}
            <button className="mode-button" type="button" disabled={pending} onClick={() => {
              setMode(registering ? "login" : "register");
              setShowPassword(false);
              setError("");
              setNotice("");
            }}>
              {registering ? "Sign in" : "Create an account"}
            </button>
          </div>
        </>
      )}
    </section>
  );
}
