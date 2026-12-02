import json
import os
import sqlite3
from contextlib import asynccontextmanager, closing
from datetime import datetime, timezone
from uuid import uuid4

import httpx
from fastapi import FastAPI, HTTPException

from nr.contracts import Question
from nr.routing import execute


def db():
    return sqlite3.connect(os.getenv("TRACE_DB", "runs.sqlite3"), timeout=5)


@asynccontextmanager
async def lifespan(app):
    with closing(db()) as conn, conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE IF NOT EXISTS runs (id TEXT PRIMARY KEY, created TEXT, metrics TEXT)")
    async with httpx.AsyncClient(timeout=65) as client:
        app.state.client = client
        yield


app = FastAPI(title="NeuroRoute orchestrator", lifespan=lifespan)


async def invoke(service, path, payload):
    url = os.environ.get(service.upper() + "_URL", "http://localhost:" + {"tools": "8002", "inference": "8001"}[service])
    response = await app.state.client.post(url + path, json=payload)
    response.raise_for_status()
    return response.json()


@app.post("/ask")
async def ask(q: Question):
    result = await execute(q, invoke)
    result["id"] = uuid4().hex
    metrics = {k: v for k, v in result.items() if k not in ("answer", "sources")}
    with closing(db()) as conn, conn:
        conn.execute("INSERT INTO runs VALUES (?, ?, ?)", (result["id"], datetime.now(timezone.utc).isoformat(), json.dumps(metrics)))
    return result


@app.get("/runs/{run_id}")
def run(run_id: str):
    with closing(db()) as conn:
        row = conn.execute("SELECT metrics FROM runs WHERE id=?", (run_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Unknown run")
    return json.loads(row[0])


@app.get("/health")
def health():
    return {"status": "ok"}
