import React from "react";
import { Icon } from "./Icons";
import type { Run } from "./api";
const missing = "Unavailable";
const time = (n: number | null | undefined) =>
  n == null ? missing : n + " ms";
const cost = (n: number | null | undefined) =>
  n == null ? missing : "$" + n.toFixed(6);
export function Metrics({ run }: { run?: Run }) {
  if (!run)
    return <div className="empty"><p>Select a response to see its metrics.</p><img src="/metrics-overview.svg" alt="" /></div>;
  const models = [
    ...new Set(run.trace.flatMap((s) => (s.model ? [s.model] : []))),
  ];
  function tokens(key: "input_tokens" | "output_tokens") {
    const counts = run!.trace.flatMap((s) => (s[key] == null ? [] : [s[key]!]));
    return counts.length === run!.model_calls
      ? counts.reduce((a, b) => a + b, 0)
      : missing;
  }
  return (
    <>
      <dl className="stats">
        {(
          [
            ["Total latency", time(run.latency_ms), "latency"],
            ["Model calls", run.model_calls + " / " + run.call_budget, "calls"],
            ["Estimated cost", cost(run.cost_usd), "cost"],
            [
              "Models",
              models.join(", ") || (run.model_calls ? missing : "None"),
              "model",
            ],
            ["Input tokens", tokens("input_tokens"), "input"],
            ["Output tokens", tokens("output_tokens"), "output"],
          ] as const
        ).map(([label, value, icon]) => (
          <div key={label}>
            <span className="tile-icon">
              <Icon name={icon} />
            </span>
            <dt>{label}</dt>
            <dd>{value}</dd>
          </div>
        ))}
      </dl>
      <h3>Execution trace</h3>
      <section className="trace">
        <b>
          <Icon name="route" /> {run.route}
        </b>
        <p>{run.routing_reason}</p>
        {run.planned_steps && <details open>
          <summary>Workflow plan</summary>
          <ol>{run.planned_steps.map(s => {
            const outcome = run.executed_steps?.find(e => e.id === s.id);
            return <li key={s.id}><strong>{s.id}</strong> · {s.op}
              {s.depends_on.length > 0 && <> · after {s.depends_on.join(", ")}</>}
              <p>{outcome ? outcome.outcome + " · " + time(outcome.ms) : "Skipped"}</p>
            </li>;
          })}</ol>
        </details>}
        <p><strong>Confidence</strong> · {run.confidence}. {run.reason}</p>
        {run.budget && <p><strong>Budget consumed</strong> · {run.budget.charged_tokens} / {run.budget.token_limit} tokens
          {" · "}{time(run.budget.elapsed_ms)} / {time(run.budget.time_limit_ms)} · {run.tool_calls} tool calls</p>}
        {run.decisions?.map((decision, i) => <p key={i}>{decision}</p>)}
        {run.stop_reason && <p><strong>Stopped</strong> · {run.stop_reason.replaceAll("_", " ")}</p>}
        <ol className="steps">
          {run.trace.map((s, i) => (
            <li key={i} className={s.ok ? "succeeded" : "failed"}>
              <strong>
                {i + 1}. {s.step}
              </strong>
              <span>{time(s.ms)}</span>
              <p>
                {s.provider_status === "completed" && s.plan_status
                  ? `Provider completed · Plan ${s.plan_status}`
                  : s.ok ? "Succeeded" : "Failed"} {s.error} {s.http_status}
              </p>
              {s.plan_status === "rejected" && <p>{s.reason}</p>}
              {['YouTube Data API search', 'AudD recognition'].includes(s.step) && <p>Cost: {cost(s.cost_usd)}</p>}
              {s.model && (
                <p>
                  {s.model} · {s.input_tokens ?? missing} input ·{" "}
                  {s.output_tokens ?? missing} output · {cost(s.cost_usd)}
                </p>
              )}
            </li>
          ))}
        </ol>
        <small>Run {run.id}</small>
      </section>
    </>
  );
}
