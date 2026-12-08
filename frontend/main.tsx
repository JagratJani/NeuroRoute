import React, { useState, useEffect, useRef } from "react";
import { createRoot } from "react-dom/client";
import Markdown from "react-markdown";
import gfm from "remark-gfm";
import { GoogleLinkButton } from "./GoogleButton";
import { AccountGate } from "./Account";
import {
  ask,
  request,
  ApiError,
  type User,
  type ChatSummary,
  type Message,
  type Run,
  type Mode,
} from "./api";
import { Metrics } from "./Metrics";
import { Icon, Monogram } from "./Icons";
import "./style.css";

const mobile = "(max-width: 799px)";
function Answer({
  run,
  selected,
  inspect,
}: {
  run: Run;
  selected: boolean;
  inspect: () => void;
}) {
  const sources = new Map<string, string[]>();
  for (const s of run.sources.filter(s => !s.url))
    sources.set(s.source, [...(sources.get(s.source) ?? []), s.text]);
  return (
    <article className={selected ? "answer selected" : "answer"}>
      <span className="avatar">
        <Monogram />
      </span>
      <div className="label">
        {run.sources.length ? "Guided answer" : "NeuroRoute"}
      </div>
      <div className="markdown">
        {run.route === "audio_lookup" ? <div style={{whiteSpace:"pre-wrap"}}>{run.answer}</div> : <Markdown
          remarkPlugins={[gfm]}
          skipHtml
          components={{ img: ({ alt }) => <span>{alt}</span> }}
        >
          {run.answer}
        </Markdown>}
      </div>
      {run.attachment_used && <small>{run.attachment_used.result_id ? "Saved result" : "File"} &middot; {run.attachment_used.supporting_results?.map(ref => ref.name).join(", ") || run.attachment_used.name}</small>}
      <p className="note">
        {run.status} · {run.confidence} confidence · {run.reason}
      </p>
      {run.sources.some(s => s.url) && <ol aria-label="Search sources">
        {run.sources.filter(s => s.url?.startsWith("https://")).map((s, i) =>
          <li key={i}><a href={s.url} target="_blank" rel="noreferrer">{s.source}</a></li>)}
      </ol>}
      {run.search_suggestions && <iframe title="Google Search suggestions" style={{width:"100%",border:0}}
        sandbox="allow-popups allow-popups-to-escape-sandbox" referrerPolicy="no-referrer" srcDoc={run.search_suggestions}/>}
      {sources.size > 0 && <h4>Retrieved sources</h4>}
      {[...sources].map(([name, items]) => (
        <details key={name}>
          <summary>
            {name} · {items.length} excerpts
          </summary>
          {items.map((item, i) => (
            <p key={i}>{item}</p>
          ))}
        </details>
      ))}
      <button type="button" aria-pressed={selected} onClick={inspect}>
        <Icon name="metrics" /> View metrics
      </button>
    </article>
  );
}
function Workspace({
  user,
  logout,
  expired,
}: {
  user: User;
  logout: () => Promise<void>;
  expired: () => void;
}) {
  const [chatId, setChatId] = useState<string>();
  const [summaries, setSummaries] = useState<ChatSummary[]>([]);
  const [loadingHistory, setLoadingHistory] = useState(false);
  const historySheet = useRef<HTMLDialogElement>(null);
  const lifetime = useRef(new AbortController());
  useEffect(() => () => lifetime.current.abort(), []);
  function report(e: unknown) {
    if (lifetime.current.signal.aborted) return;
    if (e instanceof ApiError && e.status === 401) expired();
    else
      setError(
        e instanceof Error ? e.message : "Request failed. Please retry.",
      );
  }
  function resetComposer() {
    setDraft("");
    setFile(undefined);
    setSelectedFile('');
    setDocs(false);
    setMode("adaptive");
    setError("");
    if (upload.current) upload.current.value = "";
  }
  const activeKey = "neuroroute.active." + user.id;
  useEffect(() => {
    const saved = sessionStorage.getItem(activeKey);
    if (saved) void openChat(saved);
  }, [activeKey]);
  function newChat() {
    sessionStorage.removeItem(activeKey);
    setChatId(undefined);
    setTurns([]);
    select(undefined);
    resetComposer();
  }
  async function showHistory() {
    setLoadingHistory(true);
    setError("");
    try {
      const items = await request<ChatSummary[]>("/conversations", {
        user,
        signal: lifetime.current.signal,
      });
      if (lifetime.current.signal.aborted) return;
      setSummaries(items);
      historySheet.current?.showModal();
    } catch (e) {
      report(e);
    } finally {
      setLoadingHistory(false);
    }
  }
  async function openChat(id: string) {
    setLoadingHistory(true);
    try {
      const messages = await request<Message[]>("/conversations/" + id, {
        user,
        signal: lifetime.current.signal,
      });
      if (lifetime.current.signal.aborted) return;
      const loaded: { question: string; run?: Run }[] = [];
      for (const message of messages) {
        if (message.role === "user") loaded.push({ question: message.text });
        else loaded[loaded.length - 1].run = message.run;
      }
      sessionStorage.setItem(activeKey, id);
      setChatId(id);
      setTurns(loaded);
      select(loaded.at(-1)?.run);
      resetComposer();
      historySheet.current?.close();
    } catch (e) {
      historySheet.current?.close();
      report(e);
    } finally {
      setLoadingHistory(false);
    }
  }
  const [turns, setTurns] = useState<{ question: string; run?: Run }[]>([]);
  const [selected, select] = useState<Run>();
  const [draft, setDraft] = useState(""),
    [mode, setMode] = useState<Mode>("adaptive"),
    [docs, setDocs] = useState(false);
  const [selectedFile, setSelectedFile] = useState("");
  const uploads = turns.flatMap(t => t.run?.uploaded_file ? [t.run.uploaded_file] : []);
  const [file, setFile] = useState<File>(),
    [pending, setPending] = useState(false),
    [error, setError] = useState("");
  const accountMenu=useRef<HTMLDialogElement>(null);
  const [menuOpen,setMenuOpen]=useState(false);
  const [linked,setLinked]=useState(false);
  const questionInput = useRef<HTMLTextAreaElement>(null);
  const nameParts = user.email.split("@")[0].split(/[._+\-]+/).filter(Boolean);
  const initials = (nameParts.length > 1 ? nameParts[0][0] + nameParts[nameParts.length - 1][0] : (nameParts[0] || user.email).slice(0,2)).toUpperCase();
  const busy = useRef(false),
    upload = useRef<HTMLInputElement>(null),
    sheet = useRef<HTMLDialogElement>(null),
    history = useRef<HTMLDivElement>(null);
  const [split, setSplit] = useState(() => {
    const n = Number(localStorage.getItem("chat-split"));
    return n > 0 && n < 100 ? n : 73;
  });
  const [width, setWidth] = useState(window.innerWidth);
  useEffect(() => {
    const resize = () => {
      setWidth(window.innerWidth);
      if (!matchMedia(mobile).matches) sheet.current?.close();
    };
    window.addEventListener("resize", resize);
    return () => window.removeEventListener("resize", resize);
  }, []);
  const low = (360 / width) * 100,
    high = ((width - 294) / width) * 100;
  const clamp = (value: number) => Math.max(low, Math.min(high, value));
  const actual = clamp(split);
  function resize(value: number) {
    const next = clamp(value);
    setSplit(next);
    localStorage.setItem("chat-split", String(next));
  }
  useEffect(() => {
    if (history.current)
      history.current.scrollTop = history.current.scrollHeight;
  }, [turns, pending]);
  async function send() {
    if (busy.current || loadingHistory || !draft.trim()) return;
    busy.current = true;
    setPending(true);
    setError("");
    const question = draft.trim();
    setTurns((prev) => [...prev, { question }]);
    try {
      const run = await ask(
        question,
        docs,
        mode,
        file,
        chatId,
        user,
        lifetime.current.signal,
        file ? undefined : selectedFile || undefined,
      );
      if (lifetime.current.signal.aborted) return;
      sessionStorage.setItem(activeKey, run.conversation_id);
      setChatId(run.conversation_id);
      setTurns((prev) => [...prev.slice(0, -1), { question, run }]);
      select(run);
      setDraft("");
      setFile(undefined);
      setSelectedFile("");
      if (upload.current) upload.current.value = "";
    } catch (e) {
      if (lifetime.current.signal.aborted) return;
      if (e instanceof ApiError && e.status === 401) {
        expired();
        return;
      }
      setTurns((prev) => prev.slice(0, -1));
      setError(
        (e instanceof Error ? e.message : "Request failed") +
          " Your question is ready to resend.",
      );
    } finally {
      busy.current = false;
      setPending(false);
    }
  }
  return (
    <>
      <header>
        <span className="logo" aria-hidden="true">
          <Monogram />
        </span>
        <strong>NeuroRoute</strong>
        <span className="workspace">Workspace</span>
        <div className="account-tools">
          <b className="initials" aria-hidden="true">{initials}</b>
          <button className="account-email" aria-haspopup="dialog" title={user.email} onClick={()=>{setMenuOpen(true);accountMenu.current?.showModal()}}>{user.email}</button>
          <button onClick={() => { sessionStorage.removeItem(activeKey); void logout().catch(report); }}><Icon name="logout" /> Log out</button>
        </div>
      </header>
      <dialog ref={accountMenu} className="history-sheet link-menu" aria-label="Account menu" onClose={()=>setMenuOpen(false)}>
        <div className="flex items-center justify-between"><h2>Account</h2><button onClick={()=>accountMenu.current?.close()}>Close</button></div>
        {menuOpen && <p>{user.email}</p>}
        {linked ? <p role="status">Google is linked to your account.</p> : menuOpen &&
          <GoogleLinkButton user={user} onSuccess={()=>setLinked(true)} />}
      </dialog>
      <main
        style={{
          gridTemplateColumns: `minmax(0,calc(${actual}% - 16px)) 32px minmax(0,1fr)`,
        }}
      >
        <section className="chat">
          <div className="chat-tools">
            <h2><Icon name="chat" /> Conversation</h2>
            <button disabled={pending || loadingHistory} onClick={newChat}>
              <Icon name="plus" /> New chat
            </button>
            <button disabled={pending || loadingHistory} onClick={showHistory}>
              <Icon name="history" /> History
            </button>
          </div>
          <dialog
            ref={historySheet}
            className="history-sheet"
            aria-label="Chat history"
          >
            <div className="flex items-center justify-between">
              <h2>Chat history</h2>
              <button onClick={() => historySheet.current?.close()}>
                Close
              </button>
            </div>
            {summaries.length === 0 && <p>No saved conversations yet.</p>}
            {summaries.map((chat) => (
              <button
                className="history-item"
                key={chat.id}
                disabled={loadingHistory}
                onClick={() => openChat(chat.id)}
              >
                {chat.title}
                <small>{new Date(chat.updated).toLocaleString()}</small>
              </button>
            ))}
          </dialog>
          <div className="history" ref={history}>
            {!turns.length && (
              <div className="welcome"><img src="/reading-robot.png" alt="A friendly robot reading a teal book" /><div className="welcome-copy">
                <h1>Ask <span>NeuroRoute</span></h1>
                <p>
                  Ask a question, search your knowledge files, or attach an
                  image or audio clip.
                </p>
                <button onClick={() => {setDraft("What is 12 * 850?");questionInput.current?.focus()}}>
                  <Icon name="spark" /> What is 12 * 850? <span aria-hidden="true">&rsaquo;</span>
                </button>
              </div></div>
            )}
            {turns.map((t, i) => (
              <div key={i}>
                <p className="question">{t.question}</p>
                {t.run && (
                  <Answer
                    run={t.run}
                    selected={selected?.id === t.run.id}
                    inspect={() => {
                      select(t.run);
                      if (matchMedia(mobile).matches)
                        sheet.current?.showModal();
                    }}
                  />
                )}
              </div>
            ))}
            {pending && <p role="status">Running request…</p>}
          </div>
          <form
            onSubmit={(e) => {
              e.preventDefault();
              void send();
            }}
          >
            <fieldset disabled={pending || loadingHistory}>
              <textarea ref={questionInput}
                aria-label="Question"
                placeholder="Ask a question…"
                maxLength={6000}
                value={draft}
                onChange={(e) => setDraft(e.target.value)}
                onKeyDown={(e) => {
                  if (
                    e.key === "Enter" &&
                    !e.shiftKey &&
                    !e.nativeEvent.isComposing
                  ) {
                    e.preventDefault();
                    void send();
                  }
                }}
              />
              <div className="options">
                <label>
                  Pipeline{" "}
                  <select
                    value={mode}
                    onChange={(e) => setMode(e.target.value as Mode)}
                  >
                    <option value="adaptive">Adaptive</option>
                    <option value="fixed">Fixed</option>
                  </select>
                </label>
                <label>
                  <input
                    type="checkbox"
                    checked={docs}
                    onChange={(e) => setDocs(e.target.checked)}
                  />{" "}
                  Search knowledge files
                </label>
              </div>
              {uploads.length > 0 && <label>Saved file
                <select value={selectedFile} disabled={!!file || pending} onChange={e => setSelectedFile(e.target.value)}>
                  <option value="">Choose from context</option>
                  {uploads.map((f, i) => <option key={f.id} value={f.id}>{i + 1}. {f.name}</option>)}
                </select>
              </label>}
              <label className="upload">
                Image or audio (up to 3 MB)
                <input
                  ref={upload}
                  type="file"
                  accept=".png,.jpg,.jpeg,.wav,.mp3"
                  onChange={(e) => setFile(e.target.files?.[0])}
                />
              </label>
              <button className="send" disabled={!draft.trim() || pending}>
                {pending ? "Sending…" : "Send"} <Icon name="send" />
              </button>
            </fieldset>
            {error && <p role="alert">{error}</p>}
          </form>
        </section>
        <div
          role="separator"
          aria-label="Resize chat panel"
          aria-orientation="vertical"
          aria-valuemin={Math.round(low)}
          aria-valuemax={Math.round(high)}
          aria-valuenow={Math.round(actual)}
          tabIndex={0}
          className="divider"
          onPointerDown={(e) => {
            e.preventDefault();
            e.currentTarget.focus();
            e.currentTarget.setPointerCapture(e.pointerId);
          }}
          onPointerMove={(e) => {
            if (e.currentTarget.hasPointerCapture(e.pointerId))
              resize((e.clientX / width) * 100);
          }}
          onKeyDown={(e) => {
            if (["ArrowLeft", "ArrowRight"].includes(e.key)) {
              e.preventDefault();
              resize(actual + (e.key === "ArrowRight" ? 2 : -2));
            }
          }}
        >
          <span>⋮</span>
        </div>
        <aside>
          <h2><Icon name="metrics" /> Response metrics</h2>
          <Metrics run={selected} />
        </aside>
      </main>
      <dialog ref={sheet} aria-label="Response metrics">
        <div className="flex items-center justify-between">
          <h2><Icon name="metrics" /> Response metrics</h2>
          <button onClick={() => sheet.current?.close()}>Close</button>
        </div>
        <Metrics run={selected} />
      </dialog>
    </>
  );
}
createRoot(document.getElementById("root")!).render(
  <AccountGate workspace={Workspace} />,
);
