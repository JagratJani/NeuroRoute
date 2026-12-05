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
    return <p className="empty">Select a response to see its metrics.</p>;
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
        <ol className="steps">
          {run.trace.map((s, i) => (
            <li key={i} className={s.ok ? "succeeded" : "failed"}>
              <strong>
                {i + 1}. {s.step}
              </strong>
              <span>{time(s.ms)}</span>
              <p>
                {s.ok ? "Succeeded" : "Failed"} {s.error} {s.http_status}
              </p>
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
