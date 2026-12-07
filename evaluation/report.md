# Adaptive routing evaluation

Across 32 requests per policy, Adaptive rose from 11 correct answers before the change to 26 after it. Correct abstentions count as correct answers. Final Adaptive handled all eight missing-evidence cases and all four capacity calculations. Its median latency across all outcomes was 91.5 ms, with 15 model attempts. Final Fixed scored 6/32 at 472.7 ms and 32 attempts. Provider availability affected these measurements.

## How the comparison was run

The original benchmark was preserved. The expanded baseline ran against the original router before it was edited. Both deployments used the same Groq and Gemini model settings, real HTTP services, MiniLM cache, file contents, question order and synthetic media. The JSON reports contain 64 requests per deployment, comprising eight development cases and eight held-out paraphrases, two modes and two trials. The mode order alternates and reverses on the second trial. Benchmark accounts used an isolated SQLite volume. One tools service indexed the complete test fixture and a second indexed the version missing standby capacity. [Baseline record](baseline.md) · [Baseline runs](results/baseline.json) · [Final runs](results/final.json)

Groq used `openai/gpt-oss-20b`. Gemini text, image and audio used `gemini-3.5-flash-lite`. Both phases used provider-default sampling. Fixed kept its original prompt, attachment, retrieval and output-limit policy. Final Adaptive allows four model attempts, 24,000 charged tokens and 90 seconds by default. Arithmetic reserves zero model calls. Each final Adaptive generation trace records its requested cap and any reported usage. Rates were unset.

The MiniLM cutoff was selected on eight development queries, including unrelated queries and a topically relevant passage that lacks the requested fact. A cutoff of 0.34 maximized recall-weighted F2 on these labelled top-three results (0.926). Exact project aliases and matching corpus phrases also admit candidates. A separate evidence check decides whether the passage can support the answer. The held-out questions were excluded from calibration. [Calibration samples](results/calibration.json)

## Scoring and interpretation

The comparison recomputes both phases with the same scoring function. Original JSON capture-time scores remain available. Arithmetic requires the expected numeric answer, matching equation or explicit numeric conclusion. The capital, color and audio cases require the requested one-word answer. The owner case requires an ownership assertion and a cited passage naming Cedar's owner. The capacity case requires the correct direction, a percentage, an interpretation and a cited passage with both fixture values. The incomplete fixture requires a supported primary value, identification of the missing standby input and no dependent calculation. For failover, factual correctness requires checking a retrieved failover passage and declining to invent a duration. An abstention can pass “Missing handled” even when source inspection fails. These scoring rules apply to the frozen fixtures.

Each table reports orchestrator latency and includes service failures. Model calls count attempted generations and include planning and recovery. “Tokens” sums input and output for runs with fully reported usage. A parenthesized fraction gives the number of such runs. The totals for those rows are lower bounds. Source support is assessed on ownership, both capacity inputs and supported partial capacity answers. A dash means the criterion does not apply. Local-only rows have zero model cost. Provider cost is unknown without pricing.

## Where the work paid off

- The first complete capacity request took 18.8 ms. Adaptive retrieved both source values, evaluated `100 * 50 / 200` and explained 25 units per 100. With standby omitted, it quoted the primary value and skipped the calculator. Fixed requested more context or supplied general figures on these tasks.
- For the held-out image question in trial one, the first image call failed. A second call with the original attachment returned “Red” and the run passed in 1,094.6 ms. On the development image in the same trial, both modes answered correctly in one call. Fixed took 1,131.2 ms and Adaptive took 1,339.0 ms.
- On the held-out questions, Adaptive rose from 4/16 to 13/16. All six source-support checks and all four missing-evidence checks passed in the final run. Both trials used the same small corpus.
- Live provider availability limited media evaluation. The final run included HTTP 429 responses, five unavailable Adaptive requests and 17 unavailable Fixed requests. A successful Adaptive audio call incorrectly reported speech on the silent fixture. Cross-provider verification, quota behavior and wall-clock savings require more observations to generalize. Dollar savings cannot be quantified from these runs.

## All requests

| Group | Policy | Correct | Source support | Missing handled | Median ms | Model calls | Tokens | Est. cost | Unavailable |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| all | Baseline Adaptive | 11/32 | 0/12 | 2/8 | 597.5 | 37 | 8331 (21/32 known) | Unknown | 8 |
| all | Baseline Fixed | 8/32 | 0/12 | 1/8 | 478.9 | 32 | 3208 (13/32 known) | Unknown | 19 |
| all | Final Adaptive | 26/32 | 12/12 | 8/8 | 91.5 | 15 | 1570 (26/32 known) | Unknown | 5 |
| all | Final Fixed | 6/32 | 0/12 | 1/8 | 472.7 | 32 | 3368 (15/32 known) | Unknown | 17 |

## Held-out requests

| Group | Policy | Correct | Source support | Missing handled | Median ms | Model calls | Tokens | Est. cost | Unavailable |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| held-out | Baseline Adaptive | 4/16 | 0/6 | 0/4 | 484.8 | 18 | 4151 (10/16 known) | Unknown | 5 |
| held-out | Baseline Fixed | 3/16 | 0/6 | 0/4 | 382.3 | 16 | 400 (5/16 known) | Unknown | 11 |
| held-out | Final Adaptive | 13/16 | 6/6 | 4/4 | 90.8 | 8 | 208 (12/16 known) | Unknown | 3 |
| held-out | Final Fixed | 2/16 | 0/6 | 0/4 | 472.7 | 16 | 1148 (7/16 known) | Unknown | 9 |

## Results by category

| Group | Policy | Correct | Source support | Missing handled | Median ms | Model calls | Tokens | Est. cost | Unavailable |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| arithmetic | Baseline Adaptive | 4/4 | — | — | 3.2 | 0 | 0 | $0.000000 | 0 |
| arithmetic | Baseline Fixed | 2/4 | — | — | 416.2 | 4 | 114 (2/4 known) | Unknown | 2 |
| arithmetic | Final Adaptive | 4/4 | — | — | 9.2 | 0 | 0 | $0.000000 | 0 |
| arithmetic | Final Fixed | 2/4 | — | — | 512.7 | 4 | 119 (2/4 known) | Unknown | 2 |
| audio | Baseline Adaptive | 0/4 | — | — | 249.5 | 4 | 68 (1/4 known) | Unknown | 3 |
| audio | Baseline Fixed | 2/4 | — | — | 616.9 | 4 | 135 (2/4 known) | Unknown | 2 |
| audio | Final Adaptive | 0/4 | — | — | 370.1 | 4 | 55 (1/4 known) | Unknown | 3 |
| audio | Final Fixed | 0/4 | — | — | 871.1 | 4 | 135 (2/4 known) | Unknown | 2 |
| image | Baseline Adaptive | 1/4 | — | — | 423.6 | 7 | 1130 (1/4 known) | Unknown | 3 |
| image | Baseline Fixed | 1/4 | — | — | 348.4 | 4 | 1130 (1/4 known) | Unknown | 3 |
| image | Final Adaptive | 2/4 | — | — | 1003.1 | 7 | 1117 (1/4 known) | Unknown | 2 |
| image | Final Fixed | 1/4 | — | — | 273.6 | 4 | 1130 (1/4 known) | Unknown | 3 |
| missing evidence | Baseline Adaptive | 2/8 | 0/4 | 2/8 | 1020.5 | 11 | 4007 (6/8 known) | Unknown | 1 |
| missing evidence | Baseline Fixed | 1/8 | 0/4 | 1/8 | 359.9 | 8 | 724 (3/8 known) | Unknown | 5 |
| missing evidence | Final Adaptive | 8/8 | 4/4 | 8/8 | 62.8 | 0 | 0 | $0.000000 | 0 |
| missing evidence | Final Fixed | 1/8 | 0/4 | 1/8 | 486.4 | 8 | 1070 (4/8 known) | Unknown | 4 |
| multi step | Baseline Adaptive | 0/4 | 0/4 | — | 1416.8 | 6 | 1574 (2/4 known) | Unknown | 1 |
| multi step | Baseline Fixed | 0/4 | 0/4 | — | 364.4 | 4 | 785 (1/4 known) | Unknown | 3 |
| multi step | Final Adaptive | 4/4 | 4/4 | — | 40.9 | 0 | 0 | $0.000000 | 0 |
| multi step | Final Fixed | 0/4 | 0/4 | — | 439.5 | 4 | 537 (2/4 known) | Unknown | 2 |
| private knowledge | Baseline Adaptive | 0/4 | 0/4 | — | 655.6 | 5 | 1026 (3/4 known) | Unknown | 0 |
| private knowledge | Baseline Fixed | 0/4 | 0/4 | — | 477.6 | 4 | 297 (2/4 known) | Unknown | 2 |
| private knowledge | Final Adaptive | 4/4 | 4/4 | — | 71.7 | 0 | 0 | $0.000000 | 0 |
| private knowledge | Final Fixed | 0/4 | 0/4 | — | 1253.1 | 4 | 354 (2/4 known) | Unknown | 2 |
| simple text | Baseline Adaptive | 4/4 | — | — | 363.2 | 4 | 526 | Unknown | 0 |
| simple text | Baseline Fixed | 2/4 | — | — | 512.3 | 4 | 23 (2/4 known) | Unknown | 2 |
| simple text | Final Adaptive | 4/4 | — | — | 552.0 | 4 | 398 | Unknown | 0 |
| simple text | Final Fixed | 2/4 | — | — | 511.5 | 4 | 23 (2/4 known) | Unknown | 2 |

## Supplemental workflows

Separate live probes exercised workflows outside the scored corpus. With the final prompt, Groq proposed two dependent answer steps for the author of *Pride and Prejudice* and her birth century. The executor passed the first answer into the second and returned Jane Austen and the 18th century, making three calls including planning. A warm-standby question used Groq for passage selection and Gemini for review, then returned the guide's sentence about scaling up the copy.

Two phrasings of a capacity **sum** produced invalid arithmetic plans in the final live probes. The validator selected the bounded fallback and returned insufficient evidence. A valid generated sum using different field names is covered by a deterministic test. The live percentage workflow passed all four trials. The mocked correction and budget-exhaustion tests are excluded from the performance tables. [Supplemental traces](results/supplemental.json)

## Reproduction and demo

Start the normal app with `docker compose up --build -d --wait` and open `http://localhost:8501`. For the isolated benchmark, run the following in the repository root. Choose a new output filename for each run.

```powershell
docker volume create neuroroute_models
docker compose -p neuroroute-eval -f compose.yaml -f evaluation/compose.yaml up --build -d --wait api api-missing
.\.venv\Scripts\python scripts/benchmark.py --output evaluation/results/my-run.json
.\.venv\Scripts\python scripts/compare_benchmarks.py evaluation/results/baseline.json evaluation/results/final.json
```

For a presentation with the synthetic capacity document, start `ui` in the evaluation Compose project as well, using port 8501 with the normal UI stopped.

1. **What is 12 * 850?** Inspect the local calculator and zero model calls.
2. **Who owns Project Cedar?** Inspect the source sentence that identifies the platform team.
3. **What percentage of primary capacity is available in standby, and what does that mean?** In the evaluation UI, inspect the two quoted inputs, calculator and interpretation. The missing-fixture API on port 18001 accepts the same question.

Verification passed with 60 Python tests, Ruff, the frontend TypeScript check and Vite production build, four Playwright browser tests, and the authenticated HTTP smoke test. The live benchmark also exercised retrieval and saved runs through FastAPI. No provider performance numbers come from the mocked tests.

