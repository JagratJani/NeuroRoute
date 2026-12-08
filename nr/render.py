"""Single-process deployment for Render's free web service."""
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from nr import api, inference, tools

DIST = Path(__file__).resolve().parents[1] / "frontend" / "dist"

internal = FastAPI()
internal.mount("/inference", inference.app)

render_tools = FastAPI()
# Reuse the calculator and provider-backed media routes without starting
# the embedding model. This app is reachable only through ASGITransport.
render_tools.add_api_route("/calculate", tools.calculate, methods=["POST"])
render_tools.include_router(tools.media_router)


@render_tools.post("/retrieve")
def retrieval_unavailable():
    return []


internal.mount("/tools", render_tools)


@asynccontextmanager
async def lifespan(app):
    async with api.lifespan(api.app, transport=httpx.ASGITransport(app=internal)):
        yield


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/api", api.app)


@app.get("/", include_in_schema=False)
@app.get("/auth/google/callback", include_in_schema=False)
def frontend():
    return FileResponse(DIST / "index.html")


app.mount("/", StaticFiles(directory=DIST, check_dir=False))
