"""Run inside the complete tools container after warmup. Development labels only."""
import json

import httpx

CASES = [
    ("Who owns Project Cedar?", "recovery-guide"),
    ("Describe the warm standby setup.", "recovery-guide"),
    ("According to the guide, what is the exact failover time in milliseconds?", "recovery-guide"),
    ("What percentage of primary capacity is available in standby?", "capacity-test"),
    ("How much capacity is on the primary?", "capacity-test"),
    ("Name the capital of France.", None),
    ("What causes a solar eclipse?", None),
    ("How do I bake rye bread?", None),
]


def main():
    samples = []
    with httpx.Client(timeout=120) as client:
        for question, relevant in CASES:
            response = client.post("http://localhost:8000/retrieve", json={"text": question})
            response.raise_for_status()
            for hit in response.json():
                samples.append(dict(question=question, source=hit["source"], score=hit["score"],
                                    relevant=relevant == hit["source"] and
                                    (relevant != "recovery-guide" or
                                     ("Cedar" if "Cedar" in question else "Warm standby") in hit["text"])))
    def f2(threshold):
        tp = sum(s["relevant"] and s["score"] >= threshold for s in samples)
        predicted = sum(s["score"] >= threshold for s in samples)
        return 5 * tp / (predicted + 4 * sum(s["relevant"] for s in samples))
    threshold = max((i / 100 for i in range(10, 81)), key=lambda t: (f2(t), t))
    print(json.dumps(dict(threshold=threshold, development_f2=f2(threshold), samples=samples), indent=2))


if __name__ == "__main__":
    main()
