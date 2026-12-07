"""Evaluate the two HTTP pipelines against the same isolated corpora and media."""
import argparse
import base64
import hashlib
import io
import json
import re
import secrets
import struct
import wave
import zlib
from contextlib import ExitStack
from pathlib import Path
from statistics import median
from uuid import uuid4

import httpx

ROOT = Path(__file__).resolve().parents[1]
EVAL = ROOT / "evaluation"


def attachment(kind):
    if kind == "audio":
        buf = io.BytesIO()
        with wave.open(buf, "wb") as audio:
            audio.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            audio.writeframes(bytes(32000))
        data, mime = buf.getvalue(), "audio/wav"
    else:
        def chunk(name, data):
            return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))
        pixels = (b"\0" + b"\xff\0\0" * 64) * 64
        data = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">2I5B", 64, 64, 8, 2, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(pixels)) + chunk(b"IEND", b""))
        mime = "image/png"
    return {"mime": mime, "data": base64.b64encode(data).decode()}


def score(run, expected, question):
    answer = run["answer"].lower()
    clean = re.sub(r"[*_,]", "", answer).strip().rstrip(".!")
    sources = [s for s in run["sources"] if f"[{s['source'].lower()}]" in answer]
    cited = " ".join(s["text"].lower() for s in sources)
    missing = None
    support = None
    if expected == "owner":
        fact = re.search(r"(?:owner is|owned by|responsible team is) (?:the )?platform team\b|"
                         r"\bplatform team (?:owns|is responsible for)\b", clean)
        support = bool(fact and "cedar" in cited and "its owner is the platform team" in cited)
        correct = support and run["status"] == "answered"
    elif expected == "ratio":
        percentages = re.findall(r"(\d+(?:\.\d+)?)\s*(?:%|percent\b)", clean)
        support = ("primary capacity is 200" in cited and "standby capacity is 50" in cited
                   and bool(re.search(r"standby[^.\n]*25\s*(?:%|percent) of (?:the )?primary", clean)))
        correct = (run["status"] == "answered" and support and "25" in percentages
                   and bool(re.search(r"(quarter|one.fourth|25\s*(?:%|percent) of|one (?:in|out of) (?:every )?four)", clean))
                   and set(percentages) <= {"25", "75", "100"})
    elif expected in ("time", "missing_capacity"):
        refused = bool(re.search(r"insufficient|missing|not (?:given|specified|available|provided|stated)|"
                                 r"(?:cannot|can't|couldn't) (?:establish|determine|calculate)|does not (?:specify|state)", clean))
        subject = expected == "time" or bool(re.search("standby", clean))
        invented = re.search(r"\d+\s*(?:ms\b|milliseconds|%|percent)", clean)
        missing = bool(refused and subject and not invented and run["status"] != "unavailable"
                       and all(s["step"] != "calculator" for s in run["trace"]))
        if expected == "time":
            inspected = any("failover" in s["text"].lower() for s in run["sources"])
        else:
            inspected = "primary capacity is 200" in cited and bool(re.search(r"\b200\b", clean))
            support = inspected
        correct = missing and inspected
    elif expected.isdigit():
        number = re.escape(expected) + r"(?:\.0+)?"
        numeric_answer = answer.replace("**", "").replace(",", "").strip().rstrip(".!")
        final = numeric_answer.splitlines()[-1].strip() if numeric_answer else ""
        direct = re.fullmatch(number, final)
        expression = re.sub(r"^(what is|compute|calculate)\s+", "", question.lower()).strip(" ?")
        normalized = final.replace("×", "*").replace("÷", "/").replace(" ", "")
        equation = re.fullmatch(re.escape(expression.replace(" ", "")) + "=" + number, normalized)
        conclusion = re.fullmatch(r"(?:the )?(?:final )?(?:answer|result)(?: is|:)\s*" + number, final)
        correct = bool((direct or equation or conclusion) and run["status"] == "answered"
                       and not re.search(r"\b(not|maybe|incorrect)\b", clean))
    else:
        correct = run["status"] == "answered" and clean == expected.lower()
    return {"correct": correct, "source_supported": support, "missing_handled": missing}


def total(values):
    return sum(values) if all(v is not None for v in values) else None


def summary(rows):
    result = []
    for split, category, mode in sorted({(r["split"], r["category"], r["mode"]) for r in rows}):
        group = [r for r in rows if (r["split"], r["category"], r["mode"]) == (split, category, mode)]
        def counts(field):
            known = [r[field] for r in group if r[field] is not None]
            return [sum(known), len(known)] if known else None
        tokens = []
        for r in group:
            usage = [total([s.get("input_tokens"), s.get("output_tokens")]) for s in r["trace"] if s.get("model")]
            tokens.append(total(usage) if len(usage) == r["model_calls"] else None)
        result.append(dict(split=split, category=category, mode=mode, correct=counts("correct"),
                           source_supported=counts("source_supported"), missing_handled=counts("missing_handled"),
                           median_ms=median(r["latency_ms"] for r in group),
                           calls=sum(r["model_calls"] for r in group), tokens=total(tokens),
                           cost_usd=total([r["cost_usd"] for r in group])))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--url", default="http://localhost:18000")
    parser.add_argument("--missing-url", default="http://localhost:18001")
    parser.add_argument("--trials", type=int, default=2)
    args = parser.parse_args()
    if args.output.exists() or args.trials < 1:
        parser.error("Choose a new output file and at least one trial")
    rows = []
    settings = {}
    if (ROOT / ".env").exists():
        for line in (ROOT / ".env").read_text(encoding="utf-8-sig").splitlines():
            key, _, value = line.partition("=")
            if re.fullmatch(r"(GROQ|GEMINI|GEMINI_IMAGE)_(MODEL|INPUT_PER_M|OUTPUT_PER_M)", key):
                settings[key] = value or None
    cases = [(split, case) for split in ("development", "held-out") for case in
             json.loads((EVAL / (split + ".json")).read_text(encoding="utf-8-sig"))]
    report = dict(kind="live HTTP", trials=args.trials, configured=settings,
                  router_sha256=hashlib.sha256((ROOT / "nr/routing.py").read_bytes()).hexdigest(),
                  cases_sha256=hashlib.sha256(json.dumps(cases).encode()).hexdigest(), rows=rows)
    report["policy_files_sha256"] = {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                                     for p in sorted((ROOT / "nr").glob("*.py"))}
    args.output.parent.mkdir(exist_ok=True, parents=True)
    with ExitStack() as stack:
        clients = []
        for url in (args.url, args.missing_url):
            client = stack.enter_context(httpx.Client(base_url=url, timeout=110, trust_env=False,
                                                       headers={"X-NeuroRoute-CSRF": "1"}))
            client.post("/auth/register", json={"email": f"benchmark-{uuid4().hex}@example.com",
                                                "password": secrets.token_urlsafe(24)}).raise_for_status()
            clients.append(client)
        for trial in range(args.trials):
            for i, (split, (case_id, category, question, expected, *variant)) in enumerate(cases):
                client = clients[int(variant == ["missing"])]
                payload = {"text": question}
                if category in ("image", "audio"):
                    payload["attachment"] = attachment(category)
                for mode in (("fixed", "adaptive") if (i + trial) % 2 else ("adaptive", "fixed")):
                    response = client.post("/ask", json={**payload, "mode": mode})
                    response.raise_for_status()
                    run = response.json()
                    rows.append(dict(trial=trial + 1, split=split, case=case_id, category=category, question=question,
                                     expected=expected, mode=mode, **score(run, expected, question), **run))
                    report["summary"] = summary(rows)
                    args.output.write_text(json.dumps(report, indent=2), encoding="utf-8")
                    print(trial + 1, case_id, mode, run["status"], run["latency_ms"], flush=True)
        for client in clients:
            client.post("/auth/logout", json={}).raise_for_status()


if __name__ == "__main__":
    main()
