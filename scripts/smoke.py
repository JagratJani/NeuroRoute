"""Check the calculator and saved answer through the frontend proxy."""
import http.cookiejar
import json
import secrets
import urllib.request
from uuid import uuid4


def main():
    client = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def call(path, data=None):
        req = urllib.request.Request("http://localhost:8501/api" + path,
                                     data=json.dumps(data).encode() if data is not None else None,
                                     headers={"Content-Type": "application/json", "X-NeuroRoute-CSRF": "1"})
        with client.open(req, timeout=20) as response:
            return json.load(response) if response.status != 204 else None

    credentials = {"email": f"smoke-{uuid4().hex}@example.com", "password": secrets.token_urlsafe(24)}
    call("/auth/register", credentials)
    result = call("/ask", {"text": "What is 12 * 850?", "mode": "adaptive"})
    assert result["answer"] == "10200" and result["model_calls"] == 0
    call("/auth/logout", {})
    call("/auth/login", credentials)
    messages = call("/conversations/" + result["conversation_id"])
    assert messages[-1]["run"] == result
    call("/auth/logout", {})
    print("Authenticated calculator and saved conversation passed")


if __name__ == "__main__":
    main()
