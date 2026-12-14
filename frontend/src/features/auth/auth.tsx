"use client";
import Link from "next/link";
import { useState, useEffect } from "react";
import { api } from "@/lib/api";

export function AuthScreen({ mode,returnTo="/" }: { mode: string;returnTo?:string }) {
  const [email, setEmail] = useState(""),
    [password, setPassword] = useState(""),
    [name, setName] = useState("");
  const [busy, setBusy] = useState(false),
    [error, setError] = useState(""),
    [notice, setNotice] = useState("");
  const [providers,setProviders] = useState<string[]>([]);
  useEffect(() => {
    if (mode === "login") void api<{items:string[]}>("/auth/providers").then(r => setProviders(r.items)).catch(() => {});
    if (mode === "verify-email") {
      const token = new URLSearchParams(window.location.search).get("token");
      if (token)
        api<{ message: string }>("/auth/email/verify", "POST", { token })
          .then((r) => setNotice(r.message))
          .catch((e) => setError(e.message));
    }
  }, [mode]);
  async function submit(event: React.FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      if (mode === "invite") {
        const params = new URLSearchParams(window.location.search);
        await api("/invitations/accept","POST",{workspace_id:params.get("workspace"),token:params.get("token")});
        setNotice("Invitation accepted. You can open your workspace.");
        return;
      }
      const path =
        mode === "forgot"
          ? "/auth/password/forgot"
          : mode === "reset"
            ? "/auth/password/reset"
            : "/auth/" + mode;
      const body =
        mode === "register"
          ? { email, password, display_name: name }
          : mode === "forgot"
            ? { email }
            : mode === "reset"
              ? {
                  password,
                  token: new URLSearchParams(window.location.search).get(
                    "token",
                  ),
                }
              : { email, password };
      const result = await api<{ message: string }>(path, "POST", body);
      if (mode === "login") {
        const next = new URLSearchParams(window.location.search).get("next");
        window.location.assign(
          next?.startsWith("/") && !next.startsWith("//") ? next : "/",
        );
      } else setNotice(result.message);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Request failed");
    } finally {
      setBusy(false);
    }
  }
  const title =
    {
      login: "Sign in",
      register: "Create your account",
      forgot: "Reset your password",
      reset: "Choose a new password",
      "verify-email": "Verify your email",
      invite: "Join your invited workspace",
    }[mode] ?? "Account";
  return (
    <main className="auth-page">
      <Link className="brand" href="/">
        FABLIS<span>Image dataset studio</span>
      </Link>
      <section className="panel form-stack">
        <h1>{title}</h1>
        {mode === "login" && providers.map(provider => <a className="button secondary" key={provider}
          href={`/api/v1/auth/oauth/${provider}/start?next=${encodeURIComponent(returnTo)}`}>Continue with {provider === "github" ? "GitHub" : "Google"}</a>)}
        {mode === "invite" && <>
          <p>Sign in with the verified email that received this invitation, then accept it.</p>
          <button disabled={busy || !!notice} onClick={e => void submit(e as unknown as React.FormEvent)}>Accept invitation</button>
          <Link href="/">Open workspace</Link>
        </>}
        {error && (
          <div className="error-notice" role="alert">
            {error}
          </div>
        )}
        {notice && (
          <div role="status" className="notice">
            {notice}
          </div>
        )}
        {mode !== "verify-email" && mode !== "invite" && !notice && (
          <form onSubmit={submit} className="form-stack">
            {mode === "register" && (
              <label>
                Your name
                <input
                  autoComplete="name"
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  required
                  maxLength={100}
                />
              </label>
            )}
            {mode !== "reset" && (
              <label>
                Email
                <input
                  type="email"
                  autoComplete="email"
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  required
                />
              </label>
            )}
            {mode !== "forgot" && (
              <label>
                Password
                <input
                  type="password"
                  autoComplete={
                    mode === "login" ? "current-password" : "new-password"
                  }
                  minLength={10}
                  maxLength={128}
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  required
                />
                <small>Use at least 10 characters.</small>
              </label>
            )}
            <button disabled={busy}>{busy ? "Please wait…" : title}</button>
          </form>
        )}
        <div className="auth-links">
          <Link href="/login">Sign in</Link>
          <Link href="/register">Create account</Link>
          <Link href="/forgot">Forgot password?</Link>
        </div>
        <p className="muted">
          Local email delivery is available in{" "}
          <a href="http://localhost:8025" target="_blank" rel="noreferrer">
            the development inbox
          </a>
          .
        </p>
      </section>
    </main>
  );
}
