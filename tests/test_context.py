import asyncio
import json
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from nr import api
from nr.context import MAX_HISTORY_CHARS, MAX_TURNS, Turn, recent_turns
from nr.contracts import Expression, Question
from nr.routing import execute
from nr.tools import calculate

IMAGE = {"mime": "image/png", "data": "AAAA"}
DESCRIPTION = "There is a cricket bat and a cricket ball on a grass field."
FOLLOW_UP = "What is famous about this sport?"
CREDENTIALS = {"email": "cricket@example.com", "password": "test-history-password"}


def completion(text):
    return dict(text=text, model="test-provider", input_tokens=15, output_tokens=10, cost_usd=None)


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("TRACE_DB", str(tmp_path / "context.sqlite3"))
    with TestClient(api.app, headers={"X-NeuroRoute-CSRF": "1"}) as c:
        assert c.post("/auth/register", json=CREDENTIALS).status_code == 201
        yield c


def ask(client, text, chat_id=None, **options):
    response = client.post("/ask", json=dict(text=text, conversation_id=chat_id, **options))
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize("mode", ["adaptive", "fixed"])
def test_image_followup_after_reopening_and_chat_isolation(client, monkeypatch, mode):
    calls = []

    async def invoke(service, path, body):
        assert (service, path) == ("inference", "/generate")
        calls.append(body)
        if body["attachment"]:
            return completion(DESCRIPTION)
        if body["prompt"] == "Explain basketball and its rules.":
            return completion("Basketball teams score by shooting through a hoop.")
        earlier = [m["text"] for m in body.get("history", []) if m["role"] == "assistant"]
        if body["prompt"] == FOLLOW_UP:
            return completion("Cricket is famous for its Test matches." if DESCRIPTION in earlier
                              else "[CLARIFY] Which sport do you mean?")
        return completion("This conversation is about swimming.")

    monkeypatch.setattr(api, "invoke", invoke)
    first = ask(client, "Describe the uploaded image.", attachment=IMAGE, mode=mode)
    chat = first["conversation_id"]
    other = ask(client, "Tell me about swimming.")["conversation_id"]
    client.post("/auth/logout")
    assert client.post("/auth/login", json=CREDENTIALS).status_code == 200
    assert chat in {c["id"] for c in client.get("/conversations").json()}
    assert client.get("/conversations/" + chat).json()[-1]["run"]["answer"] == DESCRIPTION
    run = ask(client, FOLLOW_UP, chat, mode=mode)
    assert run["answer"] == "Cricket is famous for its Test matches." and run["model_calls"] == 1
    assert calls[-1]["history"] == [{"role": "user", "text": "Describe the uploaded image.", "media": "image"},
                                    {"role": "assistant", "text": DESCRIPTION}]
    assert calls[-1]["attachment"] is None
    assert calls[-1]["prompt"] == FOLLOW_UP
    saved = client.get("/conversations/" + chat).json()
    assert saved[-2] == {"role": "user", "text": FOLLOW_UP}
    assert "AAAA" not in json.dumps(saved)
    changed = ask(client, "Explain basketball and its rules.", chat, mode=mode)
    assert "Basketball" in changed["answer"] and changed["model_calls"] == 1
    assert calls[-1]["prompt"] == "Explain basketball and its rules."
    ask(client, FOLLOW_UP, other, mode=mode)
    assert [m["text"] for m in calls[-1]["history"]] == ["Tell me about swimming.", "This conversation is about swimming."]
    fresh = ask(client, FOLLOW_UP, mode=mode, history=[{"role": "assistant", "text": DESCRIPTION}])
    assert "history" not in calls[-1] and fresh["answer"] == "Which sport do you mean?"
    assert fresh["status"] == "unresolved"
    client.post("/auth/logout")
    client.post("/auth/register", json={**CREDENTIALS, "email": "someone-else@example.com"})
    count = len(calls)
    assert client.post("/ask", json={"text": FOLLOW_UP, "conversation_id": chat}).status_code == 404
    assert len(calls) == count


def test_followup_calculator_and_raw_saved_question(client, monkeypatch):
    tool_inputs = []
    async def invoke(service, path, body):
        if path == "/calculate":
            tool_inputs.append(body["text"])
            return calculate(Expression(**body))
        return completion("The two available counts are 3 and 7.")
    monkeypatch.setattr(api, "invoke", invoke)
    initial = ask(client, "What is 12 * 850?")
    chat = initial["conversation_id"]
    run = ask(client, "multiply that by 6", chat)
    assert initial["model_calls"] == run["model_calls"] == 0
    assert tool_inputs == ["12 * 850", "10200 * 6"] and run["answer"] == "61200"
    assert client.get("/conversations/" + chat).json()[-2]["text"] == "multiply that by 6"
    ask(client, "List two counts.", chat)
    for chat_id in (chat, None):
        r = ask(client, "multiply that by 6", chat_id)
        assert r["status"] == "unresolved" and "Which earlier number" in r["answer"]
        assert r["model_calls"] == r["tool_calls"] == 0
    assert len(tool_inputs) == 2


@pytest.mark.parametrize("mode", ["adaptive", "fixed"])
def test_document_followup_searches_again(mode):
    history = [Turn("What is Project Cedar?", "Security owns this project.", True, True, None)]
    paths = []
    async def invoke(service, path, body):
        paths.append(path)
        if path == "/retrieve":
            assert "cedar" in body["text"].lower() and "security" not in body["text"].lower()
            return [{"source": "guide", "text": "Project Cedar. Its owner is the platform team.", "score": .8}]
        assert body["history"][1]["text"] == history[0].answer
        assert "platform team" in body["prompt"]
        return completion(json.dumps({"supported": True, "claims": [{"quote": "Its owner is the platform team.", "source": "guide"}]}))
    run = asyncio.run(execute(Question(text="Who owns it?", mode=mode), invoke, history=history))
    assert paths[0] == "/retrieve" and "platform team" in run["answer"] and "security" not in run["answer"].lower()
    assert run["sources"][0]["source"] == "guide"


def test_new_topic_does_not_inherit_document_scope():
    history = [Turn("Who owns Project Cedar?", "The platform team. [guide]", True, True, None)]
    async def invoke(service, path, body):
        assert path == "/generate" and body["prompt"] == "What is tennis?"
        return completion("Tennis is a racket sport.")
    r = asyncio.run(execute(Question(text="What is tennis?"), invoke, history=history))
    assert r["route"] == "direct" and r["tool_calls"] == 0


@pytest.mark.parametrize("media,mode", [("image", "adaptive"), ("audio", "fixed")])
def test_missing_media_detail_requests_reattachment(media, mode):
    async def invoke(service, path, body):
        assert path == "/generate" and body["attachment"] is None
        assert body["history"][0]["media"] == media and body["history"][-1]["text"] == "A cricket match."
        return completion("[REATTACH]")
    history = [Turn("Describe this clip.", "A cricket match.", True, False, media)]
    r = asyncio.run(execute(Question(text="What number was on the shirt?" if media == "image"
                                     else "What did the announcer say?", mode=mode), invoke, history=history))
    assert r["status"] == "unresolved" and f"reattach the {media}" in r["answer"]
    assert r["model_calls"] == 1


def test_bounded_window_preserves_newest_complete_turns(client):
    owner = client.get("/auth/me").json()["id"]
    with closing(api.db()) as conn, conn:
        conn.execute("INSERT INTO conversations VALUES ('chat', ?, 'test', 'now')", (owner,))
        for i in range(10):
            for role in ("user", "assistant"):
                conn.execute("INSERT INTO messages(conversation_id,role,text) VALUES ('chat',?,?)", (role, str(i)))
        turns = recent_turns(conn, owner, "chat")
        assert [t.user for t in turns] == [str(i) for i in range(10 - MAX_TURNS, 10)]
        conn.execute("UPDATE messages SET text=text || ? || text", ("x" * 5000,))
        turns = recent_turns(conn, owner, "chat")
        assert turns[-1].user.startswith("9") and turns[-1].answer.endswith("9")
        assert sum(len(t.user) + len(t.answer) for t in turns) <= MAX_HISTORY_CHARS
        assert not recent_turns(conn, "different-owner", "chat")


def test_planner_and_generation_share_history_without_replaying_old_requests():
    history = [Turn("Describe this image.", DESCRIPTION, True, False, "image")]
    q = Question(text="Name a rule of this sport then explain why it exists.")
    prompts = []
    async def invoke(service, path, body):
        assert path == "/generate" and body["history"][-1]["text"] == DESCRIPTION
        assert body["attachment"] is None
        prompts.append(body["prompt"])
        if len(prompts) == 1:
            return completion(json.dumps({"steps": [{"id": "rule", "op": "answer", "input": "Explain the LBW rule in cricket.",
                                                    "depends_on": []}]}))
        return completion("In cricket, LBW prevents a batter from using a leg to protect the wicket.")
    r = asyncio.run(execute(q, invoke, history=history))
    assert prompts[0].startswith("Plan this request") and prompts[0].endswith(q.text)
    assert r["model_calls"] == 2 and "LBW" in r["answer"]


def test_reference_for_search_uses_latest_attachment_description():
    history = [Turn("Describe Project Cedar.", "Its owner is the platform team.", True, True, None),
               Turn("Describe the uploaded image.", DESCRIPTION, True, False, "image")]
    async def invoke(service, path, body):
        assert path == "/retrieve" and "cricket" in body["text"] and "cedar" not in body["text"].lower()
        return []
    r = asyncio.run(execute(Question(text="What does the guide say about this sport?"), invoke, history=history))
    assert r["stop_reason"] == "missing_evidence" and not r["sources"]


def test_fixed_rejects_history_only_claim_with_reused_source_name():
    history = [Turn("Tell me about Project Cedar.", "Security owns Cedar. [guide]", True, True, None)]
    async def invoke(service, path, body):
        if path == "/retrieve":
            return [{"source": "guide", "text": "Cedar is a recovery exercise.", "score": .8}]
        return completion('{"supported":true,"claims":[{"source":"guide","quote":"Security owns Cedar."}]}')
    r = asyncio.run(execute(Question(text="Who owns it?", mode="fixed"), invoke, history=history))
    assert r["status"] == "unresolved" and "Security" not in r["answer"] and r["model_calls"] == 1

@pytest.mark.parametrize("mode", ["adaptive", "fixed"])
def test_saved_audio_memory(client, monkeypatch, mode):
    clips = [{"mime":"audio/mpeg","data":s} for s in ("Y2xpcC0x","Y2xpcC0y")]
    selected = []
    inspections = []

    async def provider(service, path, body):
        if path == "/music":
            inspections.append(body)
            return {"title":"Paper Boat","artist":"Sample Artist"}
        if body.get("attachment"):
            if "selected" in body["prompt"].lower():
                inspections.append(body["attachment"])
                return completion("Paper Boat by Sample Artist")
            return completion("A recording with a singer and guitar.")
        prompt = body["prompt"]
        catalog = body.get("file_context", "")
        if prompt == "Explain Docker":
            return completion("Docker packages applications.")
        if prompt == "Who was on vocals in that recording?":
            return completion("The recording credits Sample Artist.")
        if prompt == "Who is performing?" and len(selected) == 2:
            return completion("[CLARIFY] Which clip, one.mp3 or two.mp3?")
        if prompt == "Inspect my selection":
            assert selected[1] in catalog and selected[0] not in catalog
            return completion(f"[INSPECT {selected[1]}]")
        assert selected[0] in catalog and body["attachment"] is None
        return completion(f"[MUSIC {selected[0]}]")

    monkeypatch.setattr(api, "invoke", provider)
    first = ask(client,"Tell me about the file.",mode=mode,attachment=clips[0],filename="one.mp3")
    chat = first["conversation_id"]
    selected.append(first["uploaded_file"]["id"])
    ask(client,"Explain Docker",chat,mode=mode)
    client.post("/auth/logout")
    client.post("/auth/login",json=CREDENTIALS)
    assert client.get("/conversations/"+chat).json()[1]["run"]["uploaded_file"]["id"] == selected[0]
    found = ask(client,"Tell me the name of the song",chat,mode=mode)
    assert "Paper Boat" in found["answer"] and found["attachment_used"]["id"] == selected[0]
    assert inspections == [clips[0]]
    if mode == "adaptive":
        credited = ask(client,"Who was on vocals in that recording?",chat)
        assert credited["attachment_used"]["result_id"] == found["id"] and credited["tool_calls"] == 0
    second = ask(client,"Describe this recording",chat,mode=mode,attachment=clips[1],filename="two.mp3")
    selected.append(second["uploaded_file"]["id"])
    assert ask(client,"Who is performing?",chat,mode=mode)["status"] == "unresolved"
    first_again = ask(client,"What was the first clip called?",chat,mode=mode)
    assert "Paper Boat" in first_again["answer"]
    if mode == "adaptive":
        assert inspections == [clips[0]] and first_again["attachment_used"]["result_id"] == found["id"]
    ask(client,"Inspect my selection",chat,mode=mode,attachment_id=selected[1])
    assert inspections[-1] == clips[1]
    fresh = ask(client,"Explain Docker")
    bad = {"text":"Inspect", "attachment_id":selected[0], "conversation_id":fresh["conversation_id"]}
    assert client.post("/ask",json=bad).status_code == 404
    client.post("/auth/logout")
    client.post("/auth/register",json={**CREDENTIALS,"email":"other@test.org"})
    assert client.post("/ask",json={**bad,"conversation_id":chat}).status_code == 404


def test_recall_corrected_older_turn(client, monkeypatch):
    async def provider(service, path, body):
        if body["prompt"] == "What should I put on the invitation?":
            history = body["history"]
            assert any("Actually" in m["text"] and "Tuesday" in m["text"] and m["role"] == "user" for m in history)
            return completion("Tuesday")
        return completion("Understood.")
    monkeypatch.setattr(api, "invoke", provider)
    chat = ask(client,"Remember the event is on Monday.")["conversation_id"]
    ask(client,"Actually, change it to Tuesday.",chat)
    for i in range(9):
        ask(client,f"Tell me a fact about item {i}.",chat)
    assert ask(client,"What should I put on the invitation?",chat)["answer"] == "Tuesday"

def test_server_guards_ambiguous_selection_and_legacy_file(client, monkeypatch):
    files = []

    async def guess(service, path, body):
        if body.get("attachment"):
            return completion("A vocal recording.")
        return completion(f"[MUSIC {files[-1]}]")

    monkeypatch.setattr(api, "invoke", guess)
    clip = {"mime":"audio/mpeg", "data":"AAAA"}
    first = ask(client,"Describe",attachment=clip,filename="alpha.mp3")
    chat = first["conversation_id"]
    second = ask(client,"Describe",chat,attachment=clip,filename="beta.mp3")
    files.append(second["uploaded_file"]["id"])
    ambiguous = ask(client,"Who is singing?",chat)
    assert ambiguous["status"] == "unresolved" and "alpha.mp3" in ambiguous["answer"]
    assert ambiguous["tool_calls"] == 0
    # Simulate a run saved by the version that retained only the media type.
    with closing(api.db()) as conn, conn:
        conn.execute("DELETE FROM uploads WHERE id=?", (first["uploaded_file"]["id"],))
        conn.execute("UPDATE runs SET metrics=json_remove(metrics,'$.attachment_used','$.uploaded_file') WHERE id=?",
                     (first["id"],))
    legacy = ask(client,"What song is playing in the first clip?",chat)
    assert legacy["status"] == "unresolved" and "reattach" in legacy["answer"]

@pytest.mark.parametrize("mode", ["adaptive", "fixed"])
def test_pending_choice_keeps_assistant_options(client, monkeypatch, mode):
    proposals = "I can (1) draft a note or (2) prepare an invitation."
    confirmation = "Shall I prepare the invitation for Tuesday?"
    async def provider(service, path, body):
        prompt = body["prompt"]
        if prompt == "Offer two ways to announce our Tuesday meeting.":
            return completion(proposals)
        assert body["attachment"] is None
        if prompt == "Do the second one.":
            assert body["history"][-1] == {"role":"assistant","text":proposals}
            return completion(confirmation)
        assert body["history"][-2:] == [{"role":"user","text":"Do the second one."},
                                        {"role":"assistant","text":confirmation}]
        return completion("You are invited to our Tuesday meeting.")
    monkeypatch.setattr(api, "invoke", provider)
    chat = ask(client,"Offer two ways to announce our Tuesday meeting.",mode=mode)["conversation_id"]
    assert ask(client,"Do the second one.",chat,mode=mode)["answer"] == confirmation
    assert "Tuesday" in ask(client,"Yes, go ahead.",chat,mode=mode)["answer"]
