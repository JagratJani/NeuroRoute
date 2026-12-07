import base64
import hashlib
import time
from contextlib import closing
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from google.auth import crypt, jwt

from nr import api
from nr.accounts import digest, migrate

PASSWORD = "test-private-history"
HEADERS = {"X-NeuroRoute-CSRF": "1"}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("TRACE_DB", str(tmp_path / "old.sqlite3"))
    with closing(api.db()) as conn, conn:
        conn.execute("CREATE TABLE runs(id TEXT PRIMARY KEY, created TEXT, metrics TEXT)")
        conn.execute("INSERT INTO runs VALUES('legacy','yesterday','{}')")
    with TestClient(api.app, headers=HEADERS) as client:
        yield client


def register(client, email):
    return client.post("/auth/register", json={"email": email, "password": PASSWORD})


def test_account_lifecycle(client):
    assert client.get("/auth/me").status_code == 401
    assert register(client, "not-an-email").status_code == 422
    response = register(client, " First@Example.COM ")
    assert response.status_code == 201
    assert response.json()["email"] == "first@example.com"
    assert "httponly" in response.headers["set-cookie"].lower()
    assert "samesite=strict" in response.headers["set-cookie"].lower()
    assert register(client, "first@example.com").status_code == 409
    token = client.cookies["nr_session"]
    with closing(api.db()) as conn:
        assert conn.execute("SELECT digest FROM sessions").fetchone()[0] == digest(token)
        assert conn.execute("SELECT password_hash FROM users").fetchone()[0].startswith("$argon2id$")
    assert client.get("/auth/me").json() == response.json()
    assert client.post("/auth/logout", headers={"X-NeuroRoute-CSRF":""}).status_code == 403
    assert client.post("/auth/logout").status_code == 204
    assert client.get("/auth/me", headers={"Cookie": f"nr_session={token}"}).status_code == 401
    credentials = {"email":"FIRST@example.com", "password":PASSWORD}
    assert client.post("/auth/login", json={**credentials,"password":"wrong"}).status_code == 401
    assert client.post("/auth/login", json=credentials).status_code == 200
    with closing(api.db()) as conn, conn:
        conn.execute("UPDATE sessions SET expires=0")
    assert client.get("/auth/me").status_code == 401


def test_private_history_and_legacy_runs(client, monkeypatch):
    calls = []

    async def calculator(service, path, payload):
        assert path == "/calculate"
        calls.append(path)
        return {"result": 10200}

    monkeypatch.setattr(api, "invoke", calculator)
    payload = {"text":"What is 12 * 850?"}
    assert client.post("/ask", json=payload).status_code == 401
    assert not calls
    migrate()
    migrate()
    with closing(api.db()) as conn:
        assert conn.execute("SELECT metrics FROM runs WHERE id='legacy'").fetchone()[0] == "{}"
    assert register(client, "owner@example.com").status_code == 201
    run = client.post("/ask", json=payload).json()
    assert (run["answer"],run["model_calls"]) == ("10200",0)
    chat = run["conversation_id"]
    assert client.get("/conversations").json()[0]["id"] == chat
    assert client.get("/conversations/"+chat).json()[-1]["run"] == run
    assert client.get("/runs/legacy").status_code == 404
    assert client.post("/auth/logout").status_code == 204
    assert register(client, "other@example.com").status_code == 201
    assert client.get("/conversations").json() == []
    assert client.get("/conversations/"+chat).status_code == 404
    assert client.get("/runs/"+run["id"]).status_code == 404
    assert client.post("/ask", json={**payload, "conversation_id":chat}).status_code == 404
    assert calls == ["/calculate"]


def test_logout_during_inference_prevents_commit(client, monkeypatch):
    assert register(client, "inflight@example.com").status_code == 201

    async def slow_tool(service, path, payload):
        # Simulate a second request revoking the session while the tool is running.
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api.app), base_url="http://testserver",
                                     cookies=client.cookies, headers=HEADERS) as other_request:
            assert (await other_request.post("/auth/logout")).status_code == 204
        return {"result": 10200}

    monkeypatch.setattr(api, "invoke", slow_tool)
    assert client.post("/ask", json={"text":"12 * 850"}).status_code == 401
    with closing(api.db()) as conn:
        assert conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM conversations").fetchone()[0] == 0


def test_https_cookie_and_validation(client, monkeypatch):
    monkeypatch.setenv("COOKIE_SECURE", "true")
    assert client.post("/auth/register", json={"email":"test@example.com","password":"tiny"}).status_code == 422
    response = register(client, "secure@example.com")
    assert response.status_code == 201
    assert "; secure" in response.headers["set-cookie"].lower()


@pytest.fixture
def google(monkeypatch):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "test-client")
    claims = {"sub": "subject-1", "email": "Person@example.com", "email_verified": True}

    def verify(credential, transport, audience, *, clock_skew_in_seconds=0):
        assert audience == "test-client"
        if credential == "invalid":
            raise ValueError("Invalid credential")
        return {"nonce": credential, **claims}

    monkeypatch.setattr("nr.accounts.id_token.verify_oauth2_token", verify)
    return claims


def begin(client, intent):
    body = {"intent": intent}
    if intent == "link":
        body["password"] = PASSWORD
    response = client.post("/auth/google/start", json=body)
    assert response.status_code == 200
    state = response.json()["state"]
    return {"state": state, "intent": intent, "credential": state}


def finish(client, intent):
    return client.post("/auth/google", json=begin(client, intent))


def test_google_intents(client, google):
    result = finish(client, "login")
    assert result.json()["detail"] == "No NeuroRoute account found. Please sign up first."
    assert client.get("/auth/me").status_code == 401
    with closing(api.db()) as conn:
        for table in ("users", "sessions", "google_identities"):
            assert conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
    user = finish(client, "register").json()
    assert client.get("/auth/me").json() == user
    client.post("/auth/logout")
    assert finish(client, "register").status_code == 409
    google["email"] = "changed@example.com"
    migrate()
    assert finish(client, "login").json() == user


def test_password_link_preserves_account_and_history(client, google, monkeypatch):
    user = register(client, google["email"]).json()

    async def calculator(*args):
        return {"result": 10200}

    monkeypatch.setattr(api, "invoke", calculator)
    run = client.post("/ask", json={"text":"12 * 850"}).json()
    client.post("/auth/logout")
    for intent in ("login", "register"):
        assert finish(client, intent).json()["detail"] == "Sign in with your password, then link Google from your account."
    client.post("/auth/login", json={"email":user["email"],"password":PASSWORD})
    assert client.post("/auth/google/start", json={"intent":"link","password":"incorrect"}).status_code == 403
    google["email"] = "wrong@example.com"
    assert finish(client, "link").status_code == 403
    google["email"] = user["email"]
    assert finish(client, "link").json() == user
    client.post("/auth/logout")
    assert finish(client, "login").json() == user
    assert client.get("/conversations/"+run["conversation_id"]).json()[-1]["run"] == run
    assert client.get("/runs/"+run["id"]).json()["id"] == run["id"]
    client.post("/auth/logout")
    google["email"] = "other@example.com"
    register(client, google["email"])
    assert finish(client, "link").status_code == 409


def test_google_state(client, google):
    data = begin(client, "register")
    assert client.post("/auth/google", json={"credential":"anything","intent":"register"}).status_code == 422
    assert client.post("/auth/google", json={**data,"intent":"login"}).status_code == 400
    with closing(api.db()) as conn, conn:
        conn.execute("UPDATE google_states SET expires=0")
    assert client.post("/auth/google", json=data).status_code == 400
    for credential, expected in [("wrong-nonce",400),("invalid",401)]:
        data = begin(client,"register")
        assert client.post("/auth/google", json={**data,"credential":credential}).status_code == expected
        assert client.post("/auth/google", json=data).status_code == 400
    data = begin(client,"register")
    assert client.post("/auth/google", json=data).status_code == 200
    assert client.post("/auth/google", json=data).status_code == 400


def test_link_state_invalid_after_session_change(client, google):
    register(client, google["email"])
    data = begin(client, "link")
    client.post("/auth/logout")
    register(client, "another@example.com")
    assert client.post("/auth/google", json=data).status_code == 400
    with closing(api.db()) as conn:
        assert not conn.execute("SELECT 1 FROM google_identities").fetchone()


def test_concurrent_google_registration(client, google):
    from concurrent.futures import ThreadPoolExecutor

    with TestClient(api.app, headers=HEADERS) as second:
        first_request = begin(client, "register")
        other_request = begin(second, "register")
        assert second.post("/auth/google", json=first_request).status_code == 400
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(client.post, "/auth/google", json=first_request)
            other = pool.submit(second.post, "/auth/google", json=other_request)
            assert sorted([first.result().status_code, other.result().status_code]) == [200,409]
    with closing(api.db()) as conn:
        assert conn.execute("SELECT count(*) FROM users").fetchone()[0] == 1
        assert conn.execute("SELECT count(*) FROM google_identities").fetchone()[0] == 1
        assert conn.execute("SELECT count(*) FROM sessions").fetchone()[0] == 1


def test_unverified_google_email_cannot_register(client, google):
    google["email_verified"] = False
    assert finish(client, "register").status_code == 401
    assert client.get("/auth/me").status_code == 401


@pytest.fixture
def google_redirect(google, monkeypatch):
    callback_uri = "https://app.example/auth/google/callback"
    monkeypatch.setenv("GOOGLE_REDIRECT_URI", callback_uri)
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "test-server-secret")
    exchanges = []

    def begin_redirect(client, intent):
        result = client.post("/auth/google/start", json={"intent": intent, "redirect": True})
        assert result.status_code == 200
        url = urlsplit(result.json()["authorization_url"])
        assert (url.scheme, url.netloc, url.path) == ("https", "accounts.google.com", "/o/oauth2/v2/auth")
        params = parse_qs(url.query)
        assert params["prompt"] == ["select_account"] and "login_hint" not in params
        assert params["response_type"] == ["code"] and params["redirect_uri"] == [callback_uri]
        assert params["client_id"] == ["test-client"] and params["scope"] == ["openid email"]
        assert "client_secret" not in params and "code_verifier" not in params
        assert params["nonce"] == params["state"] and params["code_challenge_method"] == ["S256"]
        state = params["state"][0]

        def exchange(url, *, data, timeout):
            assert url == "https://oauth2.googleapis.com/token"
            challenge = hashlib.sha256(data["code_verifier"].encode()).digest()
            assert params["code_challenge"] == [base64.urlsafe_b64encode(challenge).decode().rstrip("=")]
            assert data["redirect_uri"] == callback_uri and data["code"] == "issued-code"
            assert data["client_secret"] == "test-server-secret" and data["grant_type"] == "authorization_code"
            exchanges.append(state)
            return httpx.Response(200, request=httpx.Request("POST", url), json={"id_token": state})

        monkeypatch.setattr("nr.accounts.httpx.post", exchange)
        return {"intent": intent, "state": state, "code": "issued-code"}

    return begin_redirect, exchanges


def test_google_redirect_account_lifecycle(client, google_redirect):
    begin_redirect, exchanges = google_redirect
    callback = "/auth/google/callback"
    def finish_redirect(intent):
        return client.post(callback, json=begin_redirect(client, intent))

    unknown = finish_redirect("login")
    assert unknown.status_code == 404 and "Please sign up first" in unknown.json()["detail"]
    with closing(api.db()) as conn:
        assert conn.execute("SELECT count(*) FROM users").fetchone()[0] == 0
    signup = finish_redirect("register")
    assert signup.status_code == 200 and client.get("/auth/me").json() == signup.json()
    client.post("/auth/logout")
    assert finish_redirect("register").status_code == 409
    assert finish_redirect("login").json() == signup.json()
    assert client.get("/auth/me").json() == signup.json()
    assert len(set(exchanges)) == 4


@pytest.mark.parametrize(("issued_in", "expires_in", "audience", "status"), [
    (4, 3600, "test-client", 200),
    (120, 3600, "test-client", 401),
    (-3600, -120, "test-client", 401),
    (0, 3600, "another-client", 401),
])
def test_google_callback_validates_signed_token(client, monkeypatch, issued_in, expires_in, audience, status):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "test-client")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "test-secret")
    start = client.post("/auth/google/start", json={"intent": "register", "redirect": True})
    state = parse_qs(urlsplit(start.json()["authorization_url"]).query)["state"][0]
    # Exercise Google's verifier offline with a test signing key and a fresh redirect state.
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pub = key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    monkeypatch.setattr("google.oauth2.id_token._fetch_certs", lambda *_: {"test-key": pub})
    now = int(time.time())
    token = jwt.encode(crypt.RSASigner(key, "test-key"), {
        "iat": now + issued_in, "exp": now + expires_in, "iss": "https://accounts.google.com",
        "aud": audience, "nonce": state, "email_verified": True, "email": "test@example.org", "sub": "test-user",
    }).decode()
    monkeypatch.setattr("nr.accounts.httpx.post", lambda url, **_: httpx.Response(
        200, request=httpx.Request("POST", url), json={"id_token": token}))
    response = client.post("/auth/google/callback", json={"intent": "register", "state": state, "code": "test-code"})
    assert response.status_code == status, response.json()
    assert client.get("/auth/me").status_code == status


def test_google_redirect_rejection_and_retry(client, google_redirect, monkeypatch):
    begin_redirect, exchanges = google_redirect
    callback = "/auth/google/callback"
    data = begin_redirect(client, "login")
    assert client.post(callback, json={**data, "intent": "register"}).status_code == 400
    assert client.post("/auth/google", json={**data, "credential": data["state"]}).status_code == 400
    with TestClient(api.app, headers=HEADERS) as other:
        assert other.post(callback, json=data).status_code == 400
    cancelled = client.post(callback, json={**data, "error": "access_denied"})
    assert cancelled.status_code == 400 and "cancelled" in cancelled.json()["detail"]
    assert client.post(callback, json=data).status_code == 400
    assert not exchanges

    data = begin_redirect(client, "register")
    def fail_exchange(*args, **kwargs):
        raise httpx.ConnectError("token service unavailable")
    monkeypatch.setattr("nr.accounts.httpx.post", fail_exchange)
    assert client.post(callback, json=data).status_code == 401
    assert client.get("/auth/me").status_code == 401
    assert client.post(callback, json=begin_redirect(client, "register")).status_code == 200
