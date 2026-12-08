"""Isolated UI test host. Only inference, recognition and calculator transport are replaced."""

import json
import os
import tempfile
from pathlib import Path

import uvicorn
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from nr import api
from nr.contracts import Expression
from nr.tools import calculate


async def provider(service, path, payload):
    if path == "/calculate":
        return calculate(Expression(**payload))
    if path == "/music":
        assert payload["data"] == "Y2xpcC0x"
        return {"title": "Paper Boat", "artist": "Sample Artist"}
    if payload.get("attachment"):
        answer = "A short musical recording."
    elif payload.get("file_context") and payload["prompt"] != "Explain Docker":
        catalog = json.loads(
            payload["file_context"][payload["file_context"].index('[{"id":') :]
        )
        answer = "[MUSIC " + catalog[0]["id"] + "]"
    else:
        answer = "A text-only answer."
    return dict(
        text=answer, model="mock", input_tokens=20, output_tokens=8, cost_usd=None
    )


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        os.environ["TRACE_DB"] = str(Path(directory) / "browser.sqlite3")
        api.invoke = provider
        host = FastAPI(lifespan=api.lifespan)
        host.mount("/api", api.app)
        host.mount("/", StaticFiles(directory="frontend/dist", html=True))
        uvicorn.run(host, host="127.0.0.1", port=4178)
