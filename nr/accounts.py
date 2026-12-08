import base64
import hashlib
import logging
import os
import secrets
import sqlite3
import time
from contextlib import closing
from uuid import uuid4
from typing import Literal
from urllib.parse import urlencode

import httpx
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from argon2.low_level import Type
from google.auth import exceptions as google_errors
from google.auth.transport.requests import Request as GoogleRequest
from google.oauth2 import id_token
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, EmailStr, Field

router = APIRouter(prefix="/auth")
hasher = PasswordHasher(type=Type.ID)
dummy_hash = hasher.hash(secrets.token_urlsafe(32))
cookie = "nr_session"


def db():
    conn = sqlite3.connect(os.getenv("TRACE_DB", "runs.sqlite3"), timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def migrate():
    with closing(db()) as conn, conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript("""
            BEGIN IMMEDIATE;
            CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY, created TEXT, metrics TEXT);
            CREATE TABLE IF NOT EXISTS users(
                id TEXT PRIMARY KEY, email TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS google_identities(
                subject TEXT PRIMARY KEY, user_id TEXT NOT NULL UNIQUE REFERENCES users(id));
            CREATE TABLE IF NOT EXISTS sessions(
                digest TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id), expires INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS google_states(
                digest TEXT PRIMARY KEY, browser TEXT NOT NULL, intent TEXT NOT NULL, expires INTEGER NOT NULL,
                user_id TEXT REFERENCES users(id), session_digest TEXT REFERENCES sessions(digest) ON DELETE CASCADE);
            CREATE INDEX IF NOT EXISTS google_state_expiry ON google_states(expires);
            CREATE INDEX IF NOT EXISTS sessions_expiry ON sessions(expires);
            CREATE TABLE IF NOT EXISTS conversations(
                id TEXT PRIMARY KEY, owner TEXT NOT NULL REFERENCES users(id), title TEXT NOT NULL, updated TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS chat_history ON conversations(owner,updated DESC);
            CREATE TABLE IF NOT EXISTS messages(
                id INTEGER PRIMARY KEY, conversation_id TEXT NOT NULL REFERENCES conversations(id),
                role TEXT CHECK(role IN ('user','assistant')) NOT NULL, text TEXT NOT NULL,
                sources TEXT, run_id TEXT UNIQUE REFERENCES runs(id));
            CREATE TABLE IF NOT EXISTS uploads(
                id TEXT PRIMARY KEY, message_id INTEGER UNIQUE NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
                name TEXT NOT NULL, mime TEXT NOT NULL, data BLOB NOT NULL);
            CREATE INDEX IF NOT EXISTS chat_order ON messages(conversation_id,id);
            COMMIT;
        """)


class Credentials(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=256)


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def current(request: Request):
    with closing(db()) as conn:
        row = conn.execute("""SELECT u.id,u.email FROM sessions s JOIN users u ON u.id=s.user_id
            WHERE s.digest=? AND s.expires>?""",
            (digest(request.cookies.get(cookie, "")), int(time.time()))).fetchone()
    if not row or request.headers.get("X-NeuroRoute-User", row["id"]) != row["id"]:
        raise HTTPException(401, "Your session has ended. Log in again.")
    return dict(row)


def start_session(conn, request, response, user):
    token = secrets.token_urlsafe(32)
    ttl = int(os.getenv("SESSION_TTL_SECONDS", "604800"))
    if ttl < 1:
        raise ValueError("SESSION_TTL_SECONDS must be positive")
    now = int(time.time())
    conn.execute("DELETE FROM sessions WHERE expires<=? OR digest=?", (now, digest(request.cookies.get(cookie, ""))))
    conn.execute("INSERT INTO sessions VALUES (?,?,?)", (digest(token), user["id"], now + ttl))
    response.set_cookie(cookie, token, httponly=True, secure=os.getenv("COOKIE_SECURE", "false").lower() == "true",
                        samesite="strict", max_age=ttl, path="/")
    return {"id": user["id"], "email": user["email"]}


@router.post("/register", status_code=201)
def register(data: Credentials, request: Request, response: Response):
    if len(data.password) < 10:
        raise HTTPException(422, "Use a password of at least 10 characters.")
    user = {"id": uuid4().hex, "email": data.email.strip().casefold()}
    encoded = hasher.hash(data.password)
    with closing(db()) as conn, conn:
        try:
            conn.execute("INSERT INTO users VALUES (?,?,?)", (user["id"], user["email"], encoded))
        except sqlite3.IntegrityError:
            raise HTTPException(409, "An account already uses this email.")
        return start_session(conn, request, response, user)


@router.post("/login")
def login(data: Credentials, request: Request, response: Response):
    with closing(db()) as conn, conn:
        user = conn.execute("SELECT * FROM users WHERE email=?", (data.email.strip().casefold(),)).fetchone()
        try:
            hasher.verify((user["password_hash"] or dummy_hash) if user else dummy_hash, data.password)
        except VerifyMismatchError:
            raise HTTPException(401, "Incorrect email or password.")
        return start_session(conn, request, response, user)


@router.get("/me")
def me(user=Depends(current)):
    return user


@router.post("/logout", status_code=204)
def logout(request: Request, response: Response, user=Depends(current)):
    with closing(db()) as conn, conn:
        conn.execute("DELETE FROM sessions WHERE digest=?", (digest(request.cookies.get(cookie, "")),))
    response.delete_cookie(cookie, path="/", httponly=True, samesite="strict",
                           secure=os.getenv("COOKIE_SECURE", "false").lower() == "true")

GoogleIntent = Literal["login", "register", "link"]
state_cookie = "nr_google_flow"
GOOGLE_CLOCK_SKEW_SECONDS = 10
link_instruction = "Sign in with your password, then link Google from your account."


class GoogleStart(BaseModel):
    intent: GoogleIntent
    password: str | None = Field(default=None, max_length=256)
    redirect: bool = False


class GoogleCredential(BaseModel):
    intent: GoogleIntent
    state: str = Field(min_length=1, max_length=128)
    credential: str = Field(min_length=1, max_length=16384)


class GoogleCallback(BaseModel):
    intent: Literal["login", "register"]
    state: str = Field(min_length=1, max_length=128)
    code: str | None = Field(default=None, max_length=4096)
    error: str | None = Field(default=None, max_length=256)


def redirect_uri():
    return os.getenv("GOOGLE_REDIRECT_URI", "http://localhost:8501/auth/google/callback")


def code_verifier(browser, state):
    # Derive a per-request PKCE verifier from the random HttpOnly browser cookie.
    return digest("google-pkce:" + browser + ":" + state)


@router.get("/google/config")
def google_config():
    return {"client_id": os.getenv("GOOGLE_CLIENT_ID", "").strip()}


@router.post("/google/start")
def google_start(data: GoogleStart, request: Request, response: Response):
    client_id = google_config()["client_id"]
    if not client_id:
        raise HTTPException(503, "Google sign-in is not configured.")
    if data.redirect and data.intent == "link":
        raise HTTPException(422, link_instruction)
    if data.redirect and not os.getenv("GOOGLE_CLIENT_SECRET"):
        raise HTTPException(503, "Google sign-in needs the web client secret on the server.")
    state, browser = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    now = int(time.time())
    owner = session = None
    with closing(db()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        if data.intent == "link":
            owner = current(request)["id"]
            session = digest(request.cookies[cookie])
            password_hash = conn.execute("SELECT password_hash FROM users WHERE id=?", (owner,)).fetchone()[0]
            if not password_hash:
                raise HTTPException(409, "This account already uses Google.")
            try:
                hasher.verify(password_hash, data.password or "")
            except VerifyMismatchError:
                raise HTTPException(403, "Confirm your NeuroRoute password to link Google.")
        elif request.cookies.get(cookie):
            # An expired cookie may still be on the browser until its next refresh.
            if conn.execute("SELECT 1 FROM sessions WHERE digest=? AND expires>?",
                            (digest(request.cookies[cookie]), now)).fetchone():
                raise HTTPException(409, "Log out before starting another sign-in.")
        conn.execute("DELETE FROM google_states WHERE expires<=?", (now,))
        conn.execute("INSERT INTO google_states VALUES(?,?,?,?,?,?)",
                     (digest(("redirect:" if data.redirect else "") + state), digest(browser), data.intent, now+300, owner, session))
    response.set_cookie(state_cookie, browser, httponly=True, samesite="strict", max_age=300,
                        secure=os.getenv("COOKIE_SECURE", "false").lower() == "true")
    if data.redirect:
        challenge = hashlib.sha256(code_verifier(browser, state).encode()).digest()
        params = dict(client_id=client_id, redirect_uri=redirect_uri(), response_type="code",
                      scope="openid email", prompt="select_account", state=state, nonce=state,
                      code_challenge=base64.urlsafe_b64encode(challenge).decode().rstrip("="), code_challenge_method="S256")
        return {"authorization_url": "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode(params)}
    return {"state": state}


def consume_google_state(request, state, intent, *, redirect=False):
    with closing(db()) as conn, conn:
        flow = conn.execute("""DELETE FROM google_states WHERE digest=? AND browser=? AND intent=?
                            AND expires>? RETURNING *""", (digest(("redirect:" if redirect else "") + state),
                            digest(request.cookies.get(state_cookie, "")), intent, int(time.time()))).fetchone()
    if flow is None:
        raise HTTPException(400, "This Google request is invalid or expired. Start again.")
    return flow


@router.post("/google/callback")
def google_callback(data: GoogleCallback, request: Request, response: Response):
    flow = consume_google_state(request, data.state, data.intent, redirect=True)
    if data.error == "access_denied":
        raise HTTPException(400, "Google sign-in was cancelled. You can try again.")
    if data.error or not data.code:
        raise HTTPException(400, "Google sign-in could not be completed. Please try again.")
    try:
        token = httpx.post("https://oauth2.googleapis.com/token", timeout=10, data={
            "client_id": google_config()["client_id"], "client_secret": os.getenv("GOOGLE_CLIENT_SECRET"),
            "code": data.code, "code_verifier": code_verifier(request.cookies[state_cookie], data.state),
            "grant_type": "authorization_code", "redirect_uri": redirect_uri(),
        })
        token.raise_for_status()
        credential = token.json()["id_token"]
        if not isinstance(credential, str) or not credential:
            raise ValueError("Missing ID token")
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        raise HTTPException(401, "Google could not complete this sign-in. Please try again.") from None
    return complete_google(flow, credential, data.state, request, response)


@router.post("/google")
def google_finish(data: GoogleCredential, request: Request, response: Response):
    flow = consume_google_state(request, data.state, data.intent)
    return complete_google(flow, data.credential, data.state, request, response)


def complete_google(flow, credential, state, request, response):
    audience = google_config()["client_id"]
    if not audience:
        raise HTTPException(503, "Google sign-in is not configured.")
    try:
        claims = id_token.verify_oauth2_token(credential, GoogleRequest(), audience,
                                              clock_skew_in_seconds=GOOGLE_CLOCK_SKEW_SECONDS)
    except google_errors.TransportError:
        raise HTTPException(503, "Could not reach Google. Please try again.")
    except (ValueError, google_errors.GoogleAuthError) as exc:
        # Google's exceptions can include token data. Only emit a known category.
        reason, detail = "invalid_token", "Google's identity token could not be verified. Please try again."
        if str(exc).startswith("Token used too early"):
            reason, detail = "issued_in_future", "The server clock is behind Google. Sync the server clock and try again."
        elif str(exc).startswith("Token expired"):
            reason, detail = "expired", "Google sign-in expired. Please start sign-in again."
        elif str(exc).startswith("Token has wrong audience"):
            reason, detail = "wrong_audience", "Google returned a token for a different OAuth client. Check NeuroRoute's Google client ID."
        logging.getLogger(__name__).warning("Google identity verification failed (%s)", reason)
        raise HTTPException(401, detail) from None
    if claims.get("nonce") != state:
        raise HTTPException(400, "This Google credential belongs to a different request.")
    subject, email = claims.get("sub"), claims.get("email")
    if not subject or not isinstance(email, str) or not email or claims.get("email_verified") is not True:
        raise HTTPException(401, "Sign in with a verified Google email address.")
    email = email.strip().casefold()
    with closing(db()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        if flow["expires"] <= int(time.time()):
            raise HTTPException(400, "Google request expired. Start again.")
        linked = conn.execute("""SELECT u.id,u.email FROM google_identities g JOIN users u ON u.id=g.user_id
                              WHERE g.subject=?""", (subject,)).fetchone()
        if flow["intent"] == "link":
            user = current(request)
            if user["id"] != flow["user_id"] or digest(request.cookies[cookie]) != flow["session_digest"]:
                raise HTTPException(403, "Confirm your password again in this session.")
            if linked or conn.execute("SELECT 1 FROM google_identities WHERE user_id=?", (user["id"],)).fetchone():
                raise HTTPException(409, "A Google identity is already linked.")
            if user["email"] != email:
                raise HTTPException(403, "Choose the Google identity matching your NeuroRoute email.")
            conn.execute("INSERT INTO google_identities VALUES(?,?)", (subject,user["id"]))
            return user
        if linked:
            if flow["intent"] == "register":
                raise HTTPException(409, "This Google account is already registered. Please log in.")
            return start_session(conn, request, response, linked)
        existing = conn.execute("SELECT password_hash FROM users WHERE email=?", (email,)).fetchone()
        if existing:
            raise HTTPException(409, link_instruction if existing["password_hash"] else
                                "Use the Google identity originally linked to this account.")
        if flow["intent"] == "login":
            raise HTTPException(404, "No NeuroRoute account found. Please sign up first.")
        user = {"id": uuid4().hex, "email": email}
        conn.execute("INSERT INTO users(id,email,password_hash) VALUES (?,?,'')", (user["id"], email))
        conn.execute("INSERT INTO google_identities VALUES(?,?)", (subject, user["id"]))
        return start_session(conn, request, response, user)
