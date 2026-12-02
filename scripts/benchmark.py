"""Compare the same requests against both policies using the running API."""
import json
from pathlib import Path
from statistics import median

import httpx

CASES = [
    ("Calculate 12 * 850", ["10200"]),
    ("What is (120 - 20) / 4?", ["25"]),
    ("What is 7 * 9?", ["63"]),
    ("Name the capital of France", ["paris"]),
    ("According to the guide, who owns Project Cedar?", ["platform"]),
    ("From the guide, what is the exact failover time in milliseconds?", ["insufficient"]),
]


def main():
    rows = []
    with httpx.Client(base_url="http://localhost:8000", timeout=100) as client:
        for i, (text, expected) in enumerate(CASES):
            for mode in (("adaptive", "fixed") if i % 2 == 0 else ("fixed", "adaptive")):
                response = client.post("/ask", json={"text": text, "mode": mode})
                response.raise_for_status()
                r = response.json()
                rows.append(dict(question=text, mode=mode, match=r["status"] in ("answered", "unresolved")
                                 and all(k in r["answer"].lower().replace(",", "") for k in expected), **r))
    Path("benchmark-results.json").write_text(json.dumps(rows, indent=2), encoding="utf-8")
    for mode in ("adaptive", "fixed"):
        group = [r for r in rows if r["mode"] == mode]
        print(mode, "expected-text matches", sum(r["match"] for r in group), "/", len(group),
              "median ms", median(r["latency_ms"] for r in group),
              "model calls", sum(r["model_calls"] for r in group),
              "unavailable", sum(r["status"] == "unavailable" for r in group))


if __name__ == "__main__":
    main()
