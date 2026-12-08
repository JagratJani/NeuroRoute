# NeuroRoute

An adaptive inference demo with a React, Vite, TypeScript and Tailwind CSS frontend and three FastAPI backend services. Docker Compose runs each service in its own process and container. Only the orchestrator owns the SQLite database. Providers communicate with the inference service over HTTPS.

## Project demo

- [Watch the NeuroRoute demonstration on YouTube](https://youtu.be/dJUW4fs27YI)
- [Download the project presentation (PowerPoint)](PPT/NeuroRoute_SNH26.pptx)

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

Choose **Search knowledge files** to force retrieval. Adaptive also recognizes named projects and internal topics from the indexed corpus. Upload a small PNG, JPEG, WAV, or MP3 to use Gemini for media. Running `docker compose down` stops the services and preserves named volumes.

## Deploy a demo on Render Free

Create a **Docker Web Service** from this repository. Leave Root Directory and Docker Command blank. In Advanced, set Docker Build Context Directory to `.`, Dockerfile Path to `./Dockerfile.render`, and Health Check Path to `/api/health`.

Add `GROQ_API_KEY` and `GEMINI_API_KEY` in the service's Environment settings. For media search, add the optional variables described under Internet-assisted audio answers. For Google login, set `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, and `GOOGLE_REDIRECT_URI=https://YOUR-SERVICE.onrender.com/auth/google/callback`. Register that exact callback and the public HTTPS origin with Google. Secure session cookies are enabled in this build.

This demo serves the UI and API in one process. The local embedding model and knowledge-file retrieval are disabled on this build. Calculator, model inference, and configured media lookup tools are available. Render Free can discard its local SQLite database when the service spins down, restarts, or redeploys, so treat accounts, conversations, and saved uploads as temporary.

## Accounts and chat history

Both modes receive up to six turns from the selected chat, in their original order. Recent turns get priority, with room for older turns ranked by topic overlap and corrections. Refresh restores the active conversation in the same browser tab. New chat starts without prior context. Use the Saved file selector to identify an upload explicitly, or refer to it in your question. Answers show the file or saved result they used. Document-grounded questions retrieve current passages.

Open the workspace and select **Sign up**. Enter an email and a password of at least 10 characters. Registration signs you in immediately. Use **New chat** to start another conversation and **History** to reopen one, continue it or inspect a previous answer's saved metrics. Each new question gets its own plan and budget. Logging out clears the workspace and revokes that browser session.

The API stores normalized unique emails, Argon2id password hashes and hashes of random session tokens in SQLite. The host-only HttpOnly cookie uses SameSite=Strict. Sessions last seven days by default. Set `SESSION_TTL_SECONDS` to adjust the lifetime. For deployment behind a same-origin HTTPS reverse proxy, set `COOKIE_SECURE=true` in Compose's environment or project .env and recreate the api container. Local HTTP uses the default false setting. Keep the frontend and /api on the same origin.

API clients register or log in at `POST /auth/register` or `POST /auth/login` with JSON email and password fields. Keep the response cookie in a cookie jar. All POST requests, including authentication and /ask, require the custom `X-NeuroRoute-CSRF: 1` header. The server does not grant cross-origin CORS access. Use `GET /auth/me` to check a session and `POST /auth/logout` to end it. Through Vite or nginx, prefix API paths with /api.

SQLite migrates in place on startup. Existing unowned runs remain in the volume and are inaccessible through account endpoints. Conversation history contains question text, answers, retrieved passages and links to original runs. New uploads are stored as private SQLite blobs in the runs volume, linked to the original chat message. Existing chats migrate in place. Legacy uploads without stored bytes may need reattachment. The HTTP smoke test and benchmark register fresh test accounts in the selected database.

### Continue with Google

Use a Google OAuth **Web application** client. In Google Cloud, add `http://localhost:8501/auth/google/callback` to its authorized redirect URIs. Add `http://localhost` and `http://localhost:8501` to its authorized JavaScript origins for password-account linking. For deployment, use the public HTTPS origin and its exact callback URI.

In the project `.env`, set `VITE_GOOGLE_CLIENT_ID` and the server-side `GOOGLE_CLIENT_SECRET` from that same web client. Set `GOOGLE_REDIRECT_URI` to the registered callback URI (defaults to the localhost URI above). A standalone API reads the client ID from `GOOGLE_CLIENT_ID`. Run `docker compose up --build -d --wait` and open NeuroRoute at the origin you registered. Clicking **Log in with Google** or **Sign up with Google** opens the account chooser in the current tab. [Google OpenID Connect documentation](https://developers.google.com/identity/openid-connect/openid-connect)

Sign up creates a new account. Login requires an existing Google subject link. To add Google to a password account, log in with your password, click your email in the header, confirm your password under **Link Google**, and choose a verified Google identity with the same email. The original account owns the chats and runs. Google requests expire after five minutes and each callback consumes its state once.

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

Docker Compose handles process orchestration, health checks, private networking and volumes. A typed Python planner and execution state machine handle decisions inside each request. The router combines local rules with schema-validated model plans. A request's outcome can trigger a different next step. Policy weights do not train themselves from traffic.

SQLite in WAL mode suits one orchestrator and one machine. It stores timings, decisions, model identifiers, token counts and outcomes. Plan inputs, execution outcomes and supporting quotes are saved with the owner's run. Upload bytes are stored once per uploaded message in the private chat database. The tools service embeds bundled UTF-8 text files in `knowledge/` by paragraph, and ranks normalized vectors by dot product. Add documents there and rebuild the tools image. The corpus is intended for a small demo.

## Decision policy

Adaptive estimates retrieval, numeric inputs, media, answer depth, verification and subtask dependencies. Requests with a known structure compile locally to a Pydantic plan. Ambiguous compositions can spend one Groq call to propose a plan using the same operations. The validator checks earlier dependencies, types, unique IDs and an eight-step limit. A malformed proposal falls back to the bounded local plan. LangGraph advances after each result and can stop early.

| Request | Execution |
| --- | --- |
| Arithmetic expression | The local calculator returns the result with zero model calls. |
| Ordinary text or media | Use Groq for text and Gemini for attachments. A detailed answer can use a larger output cap. Explicit uncertainty can trigger a targeted review. |
| Internal facts | Search the existing MiniLM index. Known project ownership and exact failover-time questions have local evidence checks. For other questions a model selects source sentences. A review can repair unsupported selections. The answer quotes the matched passage. |
| Dependent calculation | Retrieve and bind labelled quantities to source sentences, calculate from those values, then interpret the result. Missing or conflicting inputs stop the calculation and preserve supported facts. |
| Fixed | Use Gemini for answers. Resolving an indirect file reference can require a second call to inspect that file. |

The default Adaptive limits are 4 model attempts, 24,000 tokens and 90 seconds. Set `ADAPTIVE_MAX_CALLS`, `ADAPTIVE_MAX_TOKENS` and `ADAPTIVE_MAX_SECONDS` in the Compose environment to change them. The ledger reserves input and capped output before dispatch. It reconciles the reservation against provider-reported usage and retains it for unmetered attempts. Text admission uses UTF-8 bytes plus framing. Media admission estimates input tokens, so provider-reported usage can differ. The UI displays charged budget separately from actual usage. Leave pricing empty for unknown cost, or set the matching provider/model input and output USD per million tokens. Confidence reports what was checked. A direct model answer has no independent source check.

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

Run the authenticated end-to-end smoke test with `python scripts/smoke.py`. The expanded benchmark uses separate development and held-out manifests, both policies, two trials, real provider quota and isolated synthetic fixtures. It requires Docker Compose 2.24.4 or newer for port overrides. The evaluation UI uses port 8501 if explicitly started. Benchmarking alone needs only the two API services.

```powershell
docker volume create neuroroute_models
docker compose -p neuroroute-eval -f compose.yaml -f evaluation/compose.yaml up --build -d --wait api api-missing
.\.venv\Scripts\python scripts/benchmark.py --output evaluation/results/my-run.json
```

Each run requires a new output path. The regular chat database and knowledge files stay separate from the benchmark fixtures. Results, scoring criteria, limitations and presentation questions are in [the evaluation report](evaluation/report.md).

Use `docker compose logs api tools inference ui` for runtime diagnostics. Run history is addressable at `GET /runs/{id}`. The Compose ports bind to localhost for local access.

### Internet-assisted audio answers

In Adaptive mode, attach a short WAV or MP3 and ask for a transcript, the source of a quotation, a YouTube video, a public social post, or the name of a song. Transcription uses Gemini alone. Source lookup sends the clip to Gemini for audible clues, then sends text to search. Search citations support individual findings. A video with a similar description is only a possible match. Only song identification sends the file to AudD. Reopened chats can inspect saved uploads. Use the Saved file selector to disambiguate similar recordings.

Configure server-side keys in the project .env and rebuild with `docker compose up --build -d --wait`.

- Set `GEMINI_API_KEY` and `GEMINI_MODEL` for audio. Set `GEMINI_SEARCH_MODEL` to a model supporting Google Search grounding in your project. An empty value disables grounding. [Gemini grounding setup](https://ai.google.dev/gemini-api/docs/google-search)
- Optionally enable YouTube Data API v3 in Google Cloud and set `YOUTUBE_API_KEY`. Missing credentials or an empty video search fall back to a YouTube-scoped Google query. [YouTube search](https://developers.google.com/youtube/v3/docs/search/list)
- Optionally set `AUDD_API_TOKEN` for music recognition. Use a short excerpt with clear music. [AudD documentation](https://docs.audd.io/)

The metrics panel records individual provider attempts and fallback decisions. Grounding, video search and music recognition show unavailable cost when the provider has supplied no billing amount.
