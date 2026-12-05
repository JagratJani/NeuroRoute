import React, { useState, useEffect, useRef } from "react";
import { createRoot } from "react-dom/client";
import Markdown from "react-markdown";
import gfm from "remark-gfm";
import { ask, type Run, type Mode } from "./api";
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
  for (const s of run.sources)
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
        <Markdown
          remarkPlugins={[gfm]}
          skipHtml
          components={{ img: ({ alt }) => <span>{alt}</span> }}
        >
          {run.answer}
        </Markdown>
      </div>
      <p className="note">
        {run.status} · {run.confidence} confidence · {run.reason}
      </p>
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
function App() {
  const [turns, setTurns] = useState<{ question: string; run?: Run }[]>([]);
  const [selected, select] = useState<Run>();
  const [draft, setDraft] = useState(""),
    [mode, setMode] = useState<Mode>("adaptive"),
    [docs, setDocs] = useState(false);
  const [file, setFile] = useState<File>(),
    [pending, setPending] = useState(false),
    [error, setError] = useState("");
  const busy = useRef(false),
    upload = useRef<HTMLInputElement>(null),
    sheet = useRef<HTMLDialogElement>(null),
    history = useRef<HTMLDivElement>(null);
  const [split, setSplit] = useState(() => {
    const n = Number(localStorage.getItem("chat-split"));
    return n > 0 && n < 100 ? n : 66;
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
    high = ((width - 330) / width) * 100;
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
    if (busy.current || !draft.trim()) return;
    busy.current = true;
    setPending(true);
    setError("");
    const question = draft.trim();
    setTurns((prev) => [...prev, { question }]);
    try {
      const run = await ask(question, docs, mode, file);
      setTurns((prev) => [...prev.slice(0, -1), { question, run }]);
      select(run);
      setDraft("");
      setFile(undefined);
      if (upload.current) upload.current.value = "";
    } catch (e) {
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
        <svg
          className="circuit"
          viewBox="0 0 300 48"
          fill="none"
          aria-hidden="true"
        >
          <path
            d="M0 31h164q5 0 9-5t9-5h118 M111 15h62q5 0 9-5t9-5h109 M225 32h75"
            stroke="currentColor"
          />
          <g fill="currentColor">
            <circle cx="111" cy="15" r="2.5" />
            <circle cx="225" cy="32" r="2.5" />
          </g>
        </svg>
      </header>
      <main
        style={{
          gridTemplateColumns: `minmax(0,calc(${actual}% - 16px)) 32px minmax(0,1fr)`,
        }}
      >
        <section className="chat">
          <h2>Conversation</h2>
          <div className="history" ref={history}>
            {!turns.length && (
              <div className="intro">
                <h1>Ask NeuroRoute</h1>
                <p>
                  Ask a question, search your knowledge files, or attach an
                  image or audio clip.
                </p>
                <button onClick={() => setDraft("What is 12 * 850?")}>
                  What is 12 * 850?
                </button>
              </div>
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
            <fieldset disabled={pending}>
              <textarea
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
          <h2>Response metrics</h2>
          <Metrics run={selected} />
        </aside>
      </main>
      <dialog ref={sheet} aria-label="Response metrics">
        <div className="flex items-center justify-between">
          <h2>Response metrics</h2>
          <button onClick={() => sheet.current?.close()}>Close</button>
        </div>
        <Metrics run={selected} />
      </dialog>
    </>
  );
}
createRoot(document.getElementById("root")!).render(<App />);
