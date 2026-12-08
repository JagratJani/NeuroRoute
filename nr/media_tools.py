"""Optional media discovery providers."""
import base64
import os
import re

import httpx
from fastapi import APIRouter, HTTPException

from nr.contracts import Attachment, Search

router = APIRouter()


async def fetch(method, url, **kwargs):
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.request(method, url, **kwargs)
        response.raise_for_status()
        return response.json()
    except httpx.TimeoutException:
        raise HTTPException(504, "Provider timed out.") from None
    except httpx.HTTPStatusError as exc:
        raise HTTPException(429 if exc.response.status_code in (403, 429) else 502, "Provider declined request.") from None
    except (httpx.HTTPError, ValueError):
        raise HTTPException(502, "Provider unavailable.") from None


@router.post("/videos")
async def videos(query: Search):
    key = os.getenv("YOUTUBE_API_KEY")
    if not key:
        raise HTTPException(503, "YouTube search is unconfigured.")
    data = await fetch("GET", "https://www.googleapis.com/youtube/v3/search", headers={"X-Goog-Api-Key": key},
                       params=dict(part="snippet", type="video", q=query.text, maxResults=4))
    sources = []
    for item in data.get("items", []):
        vid = item.get("id", {}).get("videoId", "")
        snippet = item.get("snippet", {})
        if re.fullmatch(r"[A-Za-z0-9_-]{11}", vid) and snippet.get("title"):
            title = snippet["title"]
            sources.append(dict(source=title, text=title + " — " + snippet.get("channelTitle", ""),
                                url="https://www.youtube.com/watch?v=" + vid))
    return {"sources": sources}


@router.post("/music")
async def music(audio: Attachment):
    token = os.getenv("AUDD_API_TOKEN")
    if not token:
        raise HTTPException(503, "AudD is unconfigured.")
    if not audio.mime.startswith("audio/"):
        raise HTTPException(422, "Audio required.")
    data = await fetch("POST", "https://api.audd.io/", data={"api_token": token},
                       files={"file": ("recording", base64.b64decode(audio.data), audio.mime)})
    if data.get("status") != "success":
        if (data.get("error") or {}).get("error_code") in (900, "900"):
            raise HTTPException(403, "AudD rejected the configured API token.")
        raise HTTPException(502, "Recognition unavailable.")
    result = data.get("result") or {}
    return {"title": result.get("title"), "artist": result.get("artist")}
