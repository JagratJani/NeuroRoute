import React, { useEffect, useState } from "react";
import { request, ApiError, type User } from "./api";
import { GoogleButton, takeGoogleCallback, takeGoogleEntry } from "./GoogleButton";
import { Monogram } from "./Icons";

type WorkspaceProps = {
  user: User;
  logout: () => Promise<void>;
  expired: () => void;
};
const changeKey = "neuroroute-account-change";

export function AccountGate({
  workspace: Workspace,
}: {
  workspace: React.ComponentType<WorkspaceProps>;
}) {
  const [user, setUser] = useState<User>();
  const [loading, setLoading] = useState(true);
  const [notice, setNotice] = useState("");
  const [initialSignup, setInitialSignup] = useState(false);
  const [version, setVersion] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    const callback = takeGoogleCallback();
    setInitialSignup(false);
    function restoreCancelledEntry() {
      const entry = takeGoogleEntry();
      if (entry) {
        setInitialSignup(entry === "register");
        setNotice("Google sign-in was cancelled. You can try again.");
      }
    }
    if (!callback) restoreCancelledEntry();
    const account = callback
      ? request<User>("/auth/google/callback", {body: callback, signal: controller.signal})
      : request<User>("/auth/me", {signal: controller.signal});
    account.then(account => {
        if (controller.signal.aborted) return;
        setUser(account);
        if (callback) notifyTabs();
      })
      .catch((error) => {
        if (callback && !controller.signal.aborted) {
          setInitialSignup(callback.intent === "register");
          setNotice(error instanceof ApiError ? error.message : "Google sign-in could not finish. Please try again.");
          return;
        }
        if (
          !controller.signal.aborted &&
          !(error instanceof ApiError && error.status === 401)
        )
          setNotice(
            "Could not check your session. Check your connection and try again.",
          );
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    function changed(event: StorageEvent) {
      if (event.key === changeKey) {
        controller.abort();
        setUser(undefined);
        setLoading(true);
        setNotice("");
        setVersion((v) => v + 1);
      }
    }
    window.addEventListener("storage", changed);
    // Back from Google's chooser can restore the existing page from browser history.
    const pageShown = (event: PageTransitionEvent) => {
      if (event.persisted) restoreCancelledEntry();
    };
    window.addEventListener("pageshow", pageShown);
    return () => {
      controller.abort();
      window.removeEventListener("storage", changed);
      window.removeEventListener("pageshow", pageShown);
    };
  }, [version]);
  function notifyTabs() {
    localStorage.setItem(changeKey, crypto.randomUUID());
  }
  function expired() {
    setUser(undefined);
    setNotice("Your session has ended. Log in again.");
  }
  useEffect(() => {
    if (!user) return;
    const controller = new AbortController();
    const check = () => {
      if (document.visibilityState === "visible")
        request("/auth/me", { user, signal: controller.signal }).catch((e) => {
          if (
            !controller.signal.aborted &&
            e instanceof ApiError &&
            e.status === 401
          )
            expired();
        });
    };
    const timer = window.setInterval(check, 30000);
    document.addEventListener("visibilitychange", check);
    return () => {
      controller.abort();
      clearInterval(timer);
      document.removeEventListener("visibilitychange", check);
    };
  }, [user]);
  if (loading)
    return (
      <div className="auth-page" role="status">
        Opening NeuroRoute…
      </div>
    );
  if (user)
    return (
      <Workspace
        key={user.id}
        user={user}
        expired={expired}
        logout={async () => {
          await request("/auth/logout", { body: {}, user });
          setUser(undefined);
          setNotice("");
          notifyTabs();
        }}
      />
    );
  return (
    <AccountForm
      key={version}
      notice={notice}
      initialSignup={initialSignup}
      clearNotice={() => setNotice("")}
      enter={(account) => {
        setInitialSignup(false);
        setUser(account);
        setNotice("");
        notifyTabs();
      }}
    />
  );
}

function AccountForm({
  notice,
  initialSignup,
  clearNotice,
  enter,
}: {
  notice: string;
  initialSignup: boolean;
  clearNotice: () => void;
  enter: (user: User) => void;
}) {
  const [signup, setSignup] = useState(initialSignup),
    [email, setEmail] = useState(""),
    [password, setPassword] = useState("");
  const [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  const title = signup ? "Sign up" : "Log in";
  async function authenticate(path: string, body: object) {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      enter(await request<User>(path, {body}));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not connect. Try again.");
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="auth-page">
      <form className="auth-card" onSubmit={event=>{
        event.preventDefault();
        void authenticate(signup ? "/auth/register" : "/auth/login", {email,password});
      }}>
        <div className="auth-brand">
          <Monogram /> NeuroRoute
        </div>
        <h1>{title}</h1>
        <GoogleButton key={title} intent={signup ? "register" : "login"}/>
        <label>
          Email
          <input
            required
            autoComplete="email"
            type="email"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
          />
        </label>
        <label>
          Password
          <input
            required
            type="password"
            minLength={signup ? 10 : 1}
            maxLength={256}
            autoComplete={signup ? "new-password" : "current-password"}
            value={password}
            onChange={(e) => setPassword(e.target.value)}
          />
        </label>
        {signup && <small>Use at least 10 characters.</small>}
        {(error || notice) && <p role="alert">{error || notice}</p>}
        <button className="auth-primary" disabled={busy}>
          {title}
        </button>
        <div>
          {signup ? "Already registered?" : "New to NeuroRoute?"}{" "}
          <button
            type="button"
            disabled={busy}
            onClick={() => {
              setSignup(!signup);
              clearNotice();
              setPassword("");
              setError("");
            }}
          >
            {signup ? "Log in" : "Sign up"}
          </button>
        </div>
      </form>
    </div>
  );
}
