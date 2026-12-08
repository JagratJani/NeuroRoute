import asyncio
import json

import httpx
import pytest
from fastapi import HTTPException

from nr import media_tools
from nr.contracts import Attachment, Question, Search
from nr.routing import execute

AUDIO = {"mime": "audio/wav", "data": "AAAA"}
LINK = "https://example.org/article"
META = {"groundingChunks": [{"web": {"uri": LINK, "title": "Example"}}],
        "groundingSupports": [{"segment": {"text": "An article mentions the phrase."}, "groundingChunkIndices": [0]}],
        "searchEntryPoint": {"renderedContent": "<div>Suggestions</div>"}}


def run(question, *, song=None, videos=None, clues="distinctive phrase", fail=False):
    calls = []
    async def invoke(service, path, body):
        calls.append(path)
        if path == "/music":
            assert body == AUDIO
            if fail:
                raise httpx.ReadTimeout("timeout")
            return song or {}
        if path == "/videos":
            assert body == {"text": clues}
            return {"sources": videos or []}
        if body.get("grounded"):
            assert not body.get("attachment") and clues in body["prompt"]
            return {"text": "Grounded.", "grounding": META}
        assert body["attachment"] == AUDIO
        return {"text": json.dumps({"heard": "A phrase, possibly unclear.", "query": clues, "video": False})}
    result = asyncio.run(execute(Question(text=question, attachment=AUDIO), invoke))
    return result, calls


def test_speech_and_transcription():
    result, calls = run("Where is this quote from?")
    assert calls == ["/generate", "/generate"] and result["sources"][0]["url"] == LINK
    assert "Heard in the clip" in result["answer"] and "Possible match" in result["answer"]
    assert "Confirmed match" not in result["answer"] and result["search_suggestions"]
    assert run("Transcribe this clip")[1] == ["/generate"]


def test_optional_providers_and_empty_matches():
    result, calls = run("Find this on YouTube", videos=[{"source":"Talk", "text":"Talk — Channel", "url":LINK}])
    assert calls == ["/generate", "/videos"] and "Channel" in result["answer"]
    result, calls = run("What is this song?", song={"title":"Title", "artist":"Artist"})
    assert calls == ["/music"] and "Confirmed match" in result["answer"] and "Artist" in result["answer"]
    result, calls = run("Identify this song", clues="")
    assert calls == ["/music", "/generate"] and result["status"] == "unresolved"
    result, calls = run("Identify this song", fail=True)
    assert calls == ["/music", "/generate", "/generate"] and not result["trace"][0]["ok"]
    result, _ = run("Find this on Instagram")
    assert not result["sources"] and "No reliable match" in result["answer"]


def test_unconfigured_providers(monkeypatch):
    monkeypatch.delenv("YOUTUBE_API_KEY", raising=False)
    monkeypatch.delenv("AUDD_API_TOKEN", raising=False)
    for call in [media_tools.videos(Search(text="test")), media_tools.music(Attachment(**AUDIO))]:
        with pytest.raises(HTTPException) as exc:
            asyncio.run(call)
        assert exc.value.status_code == 503

def test_recognized_song_link_followup_uses_only_text():
    from nr.context import Turn

    history = [Turn("What song is this?", "Confirmed match (AudD recording recognition): Title — Artist",
                    True, False, "audio")]
    async def search(service, path, body):
        assert body["grounded"] and body["attachment"] is None and "Title" in body["prompt"]
        return {"text": "Found it.", "grounding": META}
    result = asyncio.run(execute(Question(text="Give me the links"), search, history=history))
    assert result["model_calls"] == 1 and result["sources"][0]["url"] == LINK


def test_media_provider_requests(monkeypatch):
    monkeypatch.setenv("YOUTUBE_API_KEY", "test-video")
    monkeypatch.setenv("AUDD_API_TOKEN", "test-music")
    async def provider(method, url, **options):
        if method == "GET":
            assert options["params"]["q"] == "a phrase" and "file" not in options
            return {"items": [{"id": {"videoId": "abcdefghijk"}, "snippet": {"title": "Talk", "channelTitle": "ABC"}}]}
        assert url == "https://api.audd.io/" and options["files"]["file"][2] == "audio/wav"
        return {"status": "success", "result": {"title": "A", "artist": "B"}}
    monkeypatch.setattr(media_tools, "fetch", provider)
    video = asyncio.run(media_tools.videos(Search(text="a phrase")))["sources"][0]
    assert video == {"source": "Talk", "text": "Talk — ABC", "url": "https://www.youtube.com/watch?v=abcdefghijk"}
    assert asyncio.run(media_tools.music(Attachment(**AUDIO))) == {"title": "A", "artist": "B"}
