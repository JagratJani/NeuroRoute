import { useEffect, useRef, useState } from "react";
import { request, type User } from "./api";

interface IdentityClient {
  initialize(options: {client_id: string; nonce: string; callback: (response: {credential: string}) => void}): void;
  renderButton(element: HTMLElement, options: {type: "standard"; text: "signin_with" | "signup_with" | "continue_with"; theme: "outline"}): void;
}
declare global {
  interface Window { google?: {accounts: {id: IdentityClient}} }
}

let loading: Promise<IdentityClient> | undefined;
function loadGoogle(): Promise<IdentityClient> {
  if (window.google?.accounts.id) return Promise.resolve(window.google.accounts.id);
  if (!loading) {
    loading = new Promise<IdentityClient>((resolve, reject) => {
      const script = document.createElement("script");
      script.src = "https://accounts.google.com/gsi/client";
      script.async = true;
      script.onload = () => window.google?.accounts.id
        ? resolve(window.google.accounts.id)
        : reject(new Error("Google sign-in could not initialize."));
      script.onerror = () => reject(new Error("Could not load Google sign-in. Check your connection or browser settings."));
      document.head.append(script);
    }).catch(error => { loading = undefined; throw error; });
  }
  return loading;
}

type Entry = "login" | "register";
const intentKey = "neuroroute-google-entry";

export function takeGoogleEntry(): Entry | undefined {
  const intent = sessionStorage.getItem(intentKey);
  sessionStorage.removeItem(intentKey);
  return intent === "register" || intent === "login" ? intent : undefined;
}

export function takeGoogleCallback() {
  if (window.location.pathname !== "/auth/google/callback") return;
  const params = new URLSearchParams(window.location.search);
  const intent = takeGoogleEntry() || "login";
  window.history.replaceState(null, "", "/");
  return { intent, state: params.get("state") || "", code: params.get("code"), error: params.get("error") };
}

export function GoogleButton({intent}: {intent: Entry}) {
  const lifetime = useRef(new AbortController());
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => {
    const controller = lifetime.current = new AbortController();
    return () => controller.abort();
  }, []);
  async function begin() {
    if (busy) return;
    setBusy(true);
    setError("");
    const signal = lifetime.current.signal;
    try {
      const result = await request<{authorization_url: string}>("/auth/google/start", {
        body: {intent, redirect: true}, signal
      });
      if (signal.aborted) return;
      sessionStorage.setItem(intentKey, intent);
      window.location.assign(result.authorization_url);
    } catch (err) {
      if (!signal.aborted) setError(err instanceof Error ? err.message : "Could not start Google sign-in.");
    } finally {
      if (!signal.aborted) setBusy(false);
    }
  }
  return <div className="google-flow">
    <button type="button" disabled={busy} onClick={begin}>
      {intent === "login" ? "Log in with Google" : "Sign up with Google"}
    </button>
    {error && <p role="alert">{error}</p>}
  </div>;
}

export function GoogleLinkButton({user,onSuccess}: {
  user: User; onSuccess: (account:User)=>void;
}) {
  const host = useRef<HTMLDivElement>(null);
  const lifetime = useRef(new AbortController());
  const [clientId,setClientId] = useState("");
  const [password,setPassword] = useState("");
  const [phase,setPhase] = useState<"ready"|"loading"|"choose">("ready");
  const [error,setError] = useState("");
  useEffect(()=>{
    const controller = lifetime.current = new AbortController();
    request<{client_id:string}>("/auth/google/config",{signal:controller.signal})
      .then(config=>{if(!controller.signal.aborted)setClientId(config.client_id)})
      .catch(()=>{if(!controller.signal.aborted)setError("Could not load Google sign-in settings. Refresh to retry.")});
    return ()=>controller.abort();
  },[]);
  function fail(err:unknown) {
    if(lifetime.current.signal.aborted)return;
    host.current?.replaceChildren();
    setError(err instanceof Error ? err.message : "Google sign-in failed. Try again.");
    setPhase("ready");
  }
  async function begin(){
    setError("");setPhase("loading");
    const signal=lifetime.current.signal;
    try {
      const google=await loadGoogle();
      const {state}=await request<{state:string}>("/auth/google/start",{
        body:{intent:"link",password},user,signal
      });
      if(signal.aborted||!host.current)return;
      setPassword("");
      google.initialize({client_id:clientId,nonce:state,callback:async ({credential})=>{
        if(signal.aborted)return;
        try {
          const account=await request<User>("/auth/google",{body:{intent:"link",state,credential},user,signal});
          if(!signal.aborted)onSuccess(account);
        }catch(err){fail(err)}
      }});
      google.renderButton(host.current,{type:"standard",text:"continue_with",theme:"outline"});
      setPhase("choose");
    }catch(err){fail(err)}
  }
  return <div className="google-flow">
    {clientId && phase!=="choose" && <>
      <label>Confirm your NeuroRoute password<input type="password" autoComplete="current-password" value={password} onChange={e=>setPassword(e.target.value)}/></label>
      <button type="button" disabled={phase==="loading" || !password} onClick={begin}>Link Google</button>
    </>}
    <div ref={host} className="google-button"/>
    {phase==="choose" && <button type="button" onClick={()=>{host.current?.replaceChildren();setPhase("ready")}}>Start again</button>}
    {error && <p role="alert">{error}</p>}
  </div>;
}
