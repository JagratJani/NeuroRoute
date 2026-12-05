# NeuroRoute

An adaptive inference demo with a React, Vite, TypeScript and Tailwind CSS frontend and three FastAPI backend services. Each runs in its own process and container. Only the orchestrator owns the SQLite database. Providers communicate with the inference service over HTTPS.

## Run on Windows

Install Docker Desktop with Linux containers and Compose 2.24 or newer. From the project folder run:

```powershell
Copy-Item .env.example .env
docker compose up --build -d --wait
```

Open http://localhost:8501 for the chat workspace or http://localhost:8000/docs for the orchestration API. Try **What is 12 * 850?** immediately. Expect 10200, zero model calls, and zero model API cost.

For text, verification, and media requests, edit the local `.env` and set `GROQ_API_KEY` and `GEMINI_API_KEY`. Select model IDs available to your accounts. The supplied defaults are `openai/gpt-oss-20b` and `gemini-3.5-flash-lite`. Recreate the inference service after editing the file:

```powershell
docker compose up -d --force-recreate inference
```

First-time setup needs internet for packages, images and the MiniLM weights. Warm the retrieval index before presenting by making a request to the running tools service:

```powershell
docker compose exec tools python -c "import httpx; r=httpx.post('http://localhost:8000/retrieve',json={'text':'Who owns Project Cedar?'},timeout=300); r.raise_for_status(); print(r.json()[0])"
```

Choose **Search knowledge files** or mention the guide in a question. Upload a small PNG, JPEG, WAV, or MP3 to use Gemini for media. Running `docker compose down` stops the services and preserves named volumes.

## Frontend development

Start the backend with `docker compose up --build -d --wait api`. From `frontend/`, run `npm ci` and `npm run dev`. Open http://localhost:8501. Vite forwards /api requests to the local orchestrator on port 8000. In Compose, nginx forwards the same requests to the api service.

Use Enter to send and Shift+Enter for a new line. Drag the divider or focus it and press the arrow keys to resize. Choose **View metrics** on an earlier answer to inspect its run. On small screens this opens a sheet over the conversation.

## Service responsibilities

| Service | Responsibility |
| --- | --- |
| ui | Accept text and optional media, choose adaptive or baseline mode, display answer, sources and actual steps. |
| api | Validate inputs with Pydantic, choose a bounded execution plan, check results, persist run metrics. |
| inference | Translate a shared request into Groq or Gemini REST calls using HTTPX, normalize usage, calculate estimated model cost. |
| tools | Evaluate short arithmetic expressions and retrieve relevant paragraphs with a local Sentence Transformers model. |

Docker Compose handles process orchestration, health checks, private networking and volumes. A typed Python planner and execution state machine handle decisions inside each request. This version uses explicit heuristics. A request's outcome can trigger a different next step. Policy weights do not train themselves from traffic.

SQLite in WAL mode suits one orchestrator and one machine. It stores timings, decisions, model identifiers, token counts and outcomes. The service omits prompts, uploads, answers and retrieved passages from persisted traces. The tools service embeds bundled UTF-8 text files in `knowledge/` by paragraph, and ranks normalized vectors by dot product. Add documents there and rebuild the tools image. The corpus is intended for a small demo.

## Decision policy

LangGraph chooses a workflow before the request makes any model calls. For a question such as
“How many services AWS provides and multiply them by 6”, one model resolves the count.
The graph invokes the calculator only if the answer yields an exact integer. You can supply a knowledge
file for a dated count. Without one, the count comes from the model's knowledge.
For “Give me the definition of AWS and explain Docker in detail”, the graph uses a short Groq
call for the definition, then Gemini for the detailed explanation. Requests that fit a single route
use that route directly. The trace shows all model and tool calls in execution order.

| Request | Initial plan | Check and stopping rule |
| --- | --- | --- |
| Arithmetic expression with optional “what is”, “compute”, or “calculate” | Local calculator | Evaluate allowed numeric operations or report invalid input. |
| Short general text | Groq | Return a direct answer at medium confidence. On a provider failure or explicit uncertainty, use the remaining call for fallback or verification. |
| Document question | Retrieve, then answer using the passages | Return a confident draft that cites a retrieved source. Otherwise allow up to eight seconds for verification. |
| Complex text, such as a comparison | Gemini followed by Groq for review | Accept a supported review or report insufficient evidence. |
| Image | Gemini Flash-Lite reads the attachment | Allow 12 seconds for the first attempt. On a timeout or unusable provider response, try the general Gemini model once. Set `GEMINI_IMAGE_MODEL` to override the image model. |
| Audio | Gemini reads the attachment | Show the result of a single call, including uncertainty when Gemini reports it. |
| Fixed baseline | One Gemini call, plus the same retrieval and attachment input where requested | Record the answer and check document citations. |

The initial budgets are zero model attempts for arithmetic, one for audio or the fixed pipeline, and up to two for adaptive text and images. Each request has a 90-second execution deadline. Confidence is a heuristic label. Citation presence and a model verdict can still miss errors. Retrieved paragraphs are visible for inspection. Keyword routing can miss implied difficulty and the calculator recognizes expressions, so enter `12 * 850` for arithmetic word problems.

## Test and evaluate

For a local development environment with Python 3.12:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements/dev.txt
.\.venv\Scripts\python -m pytest -q
.\.venv\Scripts\ruff check .
```

GitHub Actions runs lint, isolated policy tests, provider-adapter tests, and in-process HTTP contract tests on pushes and pull requests. A second job builds all containers, waits for health, tests the calculator through the API, and exercises real MiniLM retrieval. Unit tests and CI do not need provider credentials. CI uses a disposable database. The project includes no automatic deployment target.

With the stack running, run the browser checks from `frontend/` with `npm ci`, `npx playwright install chromium` and `npx playwright test`. They cover run selection, desktop pointer and keyboard resizing, mobile metrics, uploads and retries. The live chat test sends a general text request, which can use provider quota if credentials are configured.

With the stack running, use these commands from the project directory:

```powershell
python scripts/smoke.py
.\.venv\Scripts\python scripts/benchmark.py
```

The benchmark uses live model quota. It sends six labeled requests through both modes, alternating the order, and saves individual answers, routes, cost and latency to `benchmark-results.json`. Its expected-text score is a smoke metric. Review answers manually for factual accuracy, expand the dataset and repeat runs before reporting an improvement. Run after warming the retrieval index. Empty pricing fields yield unknown model cost. Enter input and output USD per million tokens for your actual models to enable estimates. These estimates exclude compute and storage charges.

## Demo sequence

1. Ask “What is 12 * 850?” and inspect the calculator trace.
2. Ask “What is warm standby?” and inspect the direct Groq route.
3. Ask “According to the guide, who owns Project Cedar?” and inspect retrieved evidence and the verifier.
4. Ask “According to the guide, exactly how many milliseconds does failover take?” and inspect the stopping decision.
5. Repeat a question in fixed mode and compare run metrics.

Use `docker compose logs api tools inference ui` for runtime diagnostics. Run history is addressable at `GET /runs/{id}`. The Compose ports bind to localhost for this single-user demonstration.
