import base64
import json
import os
from contextlib import asynccontextmanager, closing
from datetime import datetime, timezone
from uuid import uuid4

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import Field

from nr.accounts import current, db, migrate, router
from nr.contracts import Question
from nr.context import recent_turns
from nr.routing import execute
from nr.memory import Memory


@asynccontextmanager
async def lifespan(app, *, transport=None):
    migrate()
    async with httpx.AsyncClient(timeout=65, transport=transport) as client:
        app.state.client = client
        yield


app = FastAPI(title="NeuroRoute orchestrator", lifespan=lifespan)
app.include_router(router)


@app.middleware("http")
async def protect_requests(request: Request, call_next):
    # Cross-origin browser scripts cannot send this header without a successful CORS preflight.
    if request.method == "POST" and request.headers.get("X-NeuroRoute-CSRF") != "1":
        return JSONResponse({"detail": "Missing request verification header."}, status_code=403)
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    return response


async def invoke(service, path, payload):
    url = os.environ.get(service.upper() + "_URL", "http://localhost:" + {"tools": "8002", "inference": "8001"}[service])
    response = await app.state.client.post(url + path, json=payload)
    response.raise_for_status()
    return response.json()


class ChatQuestion(Question):
    attachment_id: str | None = Field(default=None, max_length=64)
    filename: str | None = Field(default=None, max_length=255)
    conversation_id: str | None = Field(default=None, min_length=1, max_length=64)


def owned_chat(conn, chat_id, owner):
    if not conn.execute("SELECT 1 FROM conversations WHERE id=? AND owner=?", (chat_id, owner)).fetchone():
        raise HTTPException(404, "Conversation not found.")


@app.post("/ask")
async def ask(q: ChatQuestion, request: Request, user=Depends(current)):
    owner = user["id"]
    history = ()
    memory = None
    if q.attachment_id and (not q.conversation_id or q.attachment):
        raise HTTPException(422, 'Select a saved file in this conversation or upload a new one.')
    if q.conversation_id:
        with closing(db()) as conn:
            owned_chat(conn, q.conversation_id, owner)
            history = recent_turns(conn, owner, q.conversation_id, q.text)
            if not q.attachment:
                memory = Memory.load(conn, owner, q.conversation_id, q.attachment_id)
                memory.bind(q.text)
                if q.attachment_id and not memory.files:
                    raise HTTPException(404, "Attachment not found.")
    result = await execute(q, invoke, history=history, memory=memory)
    if q.attachment:
        upload = dict(id=uuid4().hex, name=q.filename or ("Upload." + q.attachment.mime.split("/")[1]), mime=q.attachment.mime)
        result["uploaded_file"] = result["attachment_used"] = upload
        result["input_media"] = q.attachment.mime.split("/")[0]
    elif memory:
        if result["status"] == "answered":
            memory.credit_recognition(result["answer"])
        if memory.used:
            result["attachment_used"] = memory.used
    result["id"] = uuid4().hex
    now = datetime.now(timezone.utc).isoformat()
    chat_id = q.conversation_id or uuid4().hex
    metrics = {k: v for k, v in result.items() if k not in ("answer", "sources")}
    with closing(db()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        current(request)  # A sign-out during inference must prevent a late write.
        if q.conversation_id:
            owned_chat(conn, chat_id, owner)
            conn.execute("UPDATE conversations SET updated=? WHERE id=?", (now, chat_id))
        else:
            conn.execute("INSERT INTO conversations VALUES (?,?,?,?)", (chat_id, owner, q.text[:100], now))
        conn.execute("INSERT INTO runs (id,created,metrics) VALUES (?,?,?)", (result["id"], now, json.dumps(metrics)))
        message = conn.execute("INSERT INTO messages(conversation_id,role,text) VALUES (?,'user',?)", (chat_id, q.text))
        if q.attachment:
            conn.execute("INSERT INTO uploads VALUES(?,?,?,?,?)", (upload["id"], message.lastrowid, upload["name"],
                         upload["mime"], base64.b64decode(q.attachment.data)))
        conn.execute("INSERT INTO messages(conversation_id,role,text,sources,run_id) VALUES (?,'assistant',?,?,?)",
                     (chat_id, result["answer"], json.dumps(result["sources"]), result["id"]))
    return {**result, "conversation_id": chat_id}


@app.get("/conversations")
def conversations(user=Depends(current)):
    with closing(db()) as conn:
        return [dict(row) for row in conn.execute(
            "SELECT id,title,updated FROM conversations WHERE owner=? ORDER BY updated DESC,id", (user["id"],))]


@app.get("/conversations/{chat_id}")
def conversation(chat_id: str, user=Depends(current)):
    with closing(db()) as conn:
        owned_chat(conn, chat_id, user["id"])
        rows = conn.execute("""SELECT m.role,m.text,m.sources,r.metrics FROM messages m
            LEFT JOIN runs r ON r.id=m.run_id WHERE m.conversation_id=? ORDER BY m.id""", (chat_id,))
        return [{"role": "assistant", "run": {**json.loads(r["metrics"]), "answer": r["text"],
                 "sources": json.loads(r["sources"]), "conversation_id": chat_id}}
                if r["role"] == "assistant" else {"role": "user", "text": r["text"]} for r in rows]


@app.get("/runs/{run_id}")
def run(run_id: str, user=Depends(current)):
    with closing(db()) as conn:
        row = conn.execute("""SELECT r.metrics FROM runs r JOIN messages m ON m.run_id=r.id
            JOIN conversations c ON c.id=m.conversation_id WHERE r.id=? AND c.owner=?""",
                           (run_id, user["id"])).fetchone()
    if not row:
        raise HTTPException(404, "Unknown run")
    return json.loads(row[0])


@app.get("/health")
def health():
    return {"status": "ok"}
