"""Re-score frozen HTTP responses with a common rubric and print the comparison tables."""
import argparse
import json
from pathlib import Path
from statistics import median

from benchmark import score


def load(path):
    report = json.loads(path.read_text(encoding="utf-8"))
    for r in report["rows"]:
        r.update(score(r, r["expected"], r["question"]))
    return report


def group_stats(rows):
    def rate(key):
        flags = [r[key] for r in rows if r[key] is not None]
        return f"{sum(flags)}/{len(flags)}" if flags else "—"
    tokens = []
    for r in rows:
        model_steps = [s for s in r["trace"] if s.get("model") or s.get("provider")]
        if len(model_steps) == r["model_calls"] and all(s.get("input_tokens") is not None and
                                                       s.get("output_tokens") is not None for s in model_steps):
            tokens.append(sum(s["input_tokens"] + s["output_tokens"] for s in model_steps))
    usage = str(sum(tokens)) if len(tokens) == len(rows) else f"{sum(tokens)} ({len(tokens)}/{len(rows)} known)"
    cost = (f"\u0024{sum(r['cost_usd'] for r in rows):.6f}" if all(r["cost_usd"] is not None for r in rows)
            else "Unknown")
    return [rate("correct"), rate("source_supported"), rate("missing_handled"),
            f"{median(r['latency_ms'] for r in rows):.1f}", sum(r["model_calls"] for r in rows), usage,
            cost, sum(r["status"] == "unavailable" for r in rows)]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("final", type=Path)
    args = parser.parse_args()
    before, after = load(args.baseline), load(args.final)
    def keys(report):
        return [(r["split"], r["case"], r["mode"], r["trial"], r["expected"], r["question"]) for r in report["rows"]]
    rows = before["rows"]
    cases = {(r["split"], r["case"]) for r in rows}
    expected = {(split, case, mode, trial) for split, case in cases for mode in ("adaptive", "fixed")
                for trial in range(1, before["trials"] + 1)}
    if (len(rows) != len(expected) or {k[:4] for k in keys(before)} != expected
            or before["trials"] != after["trials"] or before["cases_sha256"] != after["cases_sha256"]
            or before["configured"] != after["configured"] or keys(before) != keys(after)):
        parser.error("The inputs, provider configuration and trial order must match")
    def row(values):
        print("| " + " | ".join(map(str, values)) + " |")
    for heading, categories in [("All requests", ["all"]), ("Held-out requests", ["held-out"]),
                                ("Results by category", sorted({r["category"] for r in before["rows"]}))]:
        print(f"\n## {heading}\n")
        row(["Group", "Policy", "Correct", "Source support", "Missing handled", "Median ms",
             "Model calls", "Tokens", "Est. cost", "Unavailable"])
        row(["---"] * 10)
        for category in categories:
            for name, report in (("Baseline", before), ("Final", after)):
                for mode in ("adaptive", "fixed"):
                    rows = [r for r in report["rows"] if r["mode"] == mode and category in
                            ("all", r["split"], r["category"])]
                    row([category.replace("_", " "), f"{name} {mode.title()}", *group_stats(rows)])


if __name__ == "__main__":
    main()

