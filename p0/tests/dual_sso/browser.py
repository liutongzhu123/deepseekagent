"""Real Chromium, P0 and patched WeKnora handlers, disposable accounts only.
F1 one login must cover both origins without sharing app cookies.
F2 a different subject with the same email must fail on both apps.
F3 local logout must revoke only the intended application's session.
F4 fail on absent handlers, skipped checks or an unexpected callback.
"""
import logging
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import urlencode, urlsplit

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]


def exercise(tmp, sock, proc, issuer):
    for _ in range(200):
        if (tmp / "ready").exists() or proc.poll() is not None:
            break
        time.sleep(.05)
    kb = (tmp / "ready").read_text()
    assert kb.startswith("https://kb.test:") and kb[16:].isdigit()
    p0 = issuer.replace("127.0.0.1", "desk.test")
    api = "/api/v1/auth/"
    entry = kb + api + "oidc/start"
    callbacks = {name: origin + api + "oidc/callback" for name, origin in (("desk", p0), ("kb", kb))}
    os.environ.update(P0_ENV="test", P0_STORE="json", P0_DATA_DIR=str(tmp), P0_COOKIE_SECURE="1",
                      P0_AUTH_DISABLED="0", P0_OIDC_ISSUER=issuer, P0_OIDC_CLIENT_ID="desk",
                      P0_OIDC_REDIRECT_URI=callbacks["desk"], P0_WEKNORA_ADMIN_URL=entry)
    import test_oidc as fixture
    from app import auth, main
    assert auth.USERS_PATH.is_relative_to(tmp)
    auth.create_user("staff", "A1!" + secrets.token_urlsafe(20), role="admin", projects=[])
    auth.bind_oidc_identity("staff", issuer, "bound")
    key = fixture.rsa_key.__wrapped__()
    idp = FastAPI()
    codes, sessions, access = {}, {}, {}
    challenges = set()

    @idp.get("/.well-known/openid-configuration")
    def discovery():
        return dict(issuer=issuer, authorization_endpoint=issuer+"/authorize", token_endpoint=issuer+"/token",
                    jwks_uri=issuer+"/jwks", userinfo_endpoint=issuer+"/userinfo")

    @idp.get("/jwks")
    def jwks():
        return fixture.jwks.__wrapped__(key)

    @idp.get("/authorize")
    def authorize(request: Request):
        q = request.query_params
        assert callbacks[q["client_id"]] == q["redirect_uri"] and q["state"] and q["nonce"]
        assert q["code_challenge_method"] == "S256" and q["code_challenge"] not in challenges
        assert "p0_session" not in request.cookies
        challenges.add(q["code_challenge"])
        session = request.cookies.get("idp")
        if session not in sessions:
            session = secrets.token_urlsafe()
            sessions[session] = subject
        code = secrets.token_urlsafe()
        codes[code] = q, sessions[session]
        result = RedirectResponse(q["redirect_uri"] + "?" + urlencode(dict(code=code, state=q["state"])))
        result.set_cookie("idp", session, secure=True, httponly=True, samesite="lax")
        return result

    @idp.post("/token")
    async def token(request: Request):
        form = await request.form()
        q, sub = codes.pop(form["code"])
        assert form["grant_type"] == "authorization_code"
        assert all(form[k] == q[k] for k in ("client_id", "redirect_uri"))
        assert fixture._pkce_s256(form["code_verifier"]) == q["code_challenge"]
        claims = fixture._claims(iss=issuer, sub=sub, aud=q["client_id"], nonce=q["nonce"],
                                 preferred_username="staff", email="staff@example.test", email_verified=True)
        bearer = secrets.token_urlsafe()
        access["Bearer " + bearer] = claims
        return dict(access_token=bearer, token_type="Bearer", id_token=fixture._token(key, claims))

    @idp.get("/userinfo")
    def info(request: Request):
        return access[request.headers["authorization"]]

    async def dispatch(scope, receive, send):
        host = dict(scope["headers"])[b"host"].decode()
        app = {urlsplit(issuer).netloc: idp, urlsplit(p0).netloc: main.app}[host]
        await app(scope, receive, send)

    config = uvicorn.Config(dispatch, ssl_keyfile=str(tmp/"tls.key"), ssl_certfile=str(tmp/"tls.crt"),
                            lifespan="off", access_log=False, log_config=None, interface="asgi3")
    server = uvicorn.Server(config)
    threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True).start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(.05)
    assert server.started
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", args=["--no-proxy-server",
            "--host-resolver-rules=MAP desk.test 127.0.0.1, MAP kb.test 127.0.0.1, EXCLUDE 127.0.0.1, MAP * ~NOTFOUND"])
        for subject in ("bound", "other"):
            context = browser.new_context(ignore_https_errors=True)
            context.route("**/*", lambda route: route.continue_() if route.request.url.startswith(
                (issuer + "/", p0 + "/", kb + "/")) else route.abort())
            context.set_default_timeout(8000)
            desk, console = context.new_page(), context.new_page()
            print("CNZ browser: starting", subject, flush=True)
            desk.goto(p0 + "/login")
            desk.locator("#ssoBtn").click()
            desk.wait_for_load_state()
            def status():
                return desk.evaluate("async () => (await fetch('/api/v1/auth/me')).status")
            if subject == "other":
                assert "sso_error=account" in desk.url and status() == 401
                console.goto(entry)
                assert console.url.startswith(kb + "/#oidc_error=login_failed")
                assert len(sessions) == 2
                continue
            assert status() == 200
            assert desk.evaluate("async () => (await (await fetch('/api/v1/auth/me')).json()).user.username") == "staff"
            link = desk.evaluate("async () => (await (await fetch('/api/v1/system/status')).json()).weknora.admin_console_url")
            assert link == entry
            console.goto(link)
            assert console.url.startswith(kb + "/#oidc_result=") and len(sessions) == 1
            assert not any(c["name"] == auth.COOKIE_NAME for c in context.cookies(kb))
            print("CNZ browser: two callbacks, one IdP session", flush=True)
            saved = next(c for c in context.cookies(p0) if c["name"] == auth.COOKIE_NAME)
            assert saved["secure"] and saved["httpOnly"]
            assert desk.evaluate("async () => (await fetch('/api/v1/auth/logout',{method:'POST'})).ok")
            assert status() == 401
            context.add_cookies([saved])
            assert status() == 401
            assert console.evaluate("""async () => {
                const data = new URLSearchParams(location.hash.slice(1)).get('oidc_result');
                const payload = JSON.parse(atob(data.replace(/-/g, '+').replace(/_/g, '/')));
                history.replaceState(null, '', '/');
                if (!payload.success || !payload.token || !payload.refresh_token) return false;
                const res = await fetch('/api/v1/auth/logout', {method:'POST',
                    headers:{Authorization:'Bearer ' + payload.token}});
                return res.ok && (await res.json()).success;
            }""")
            context.close()
        assert len(challenges) == 4 and not codes and len(access) == 4
        browser.close()
    server.should_exit = True


def run():
    if not __debug__:
        raise RuntimeError("assertions required")
    logging.disable(logging.CRITICAL)
    for k in list(os.environ):
        if k.startswith("P0_") or k.lower() in {"http_proxy", "https_proxy", "all_proxy"}:
            del os.environ[k]
    with tempfile.TemporaryDirectory() as directory, socket.socket() as sock:
        tmp = Path(directory)
        sock.bind(("127.0.0.1", 0))
        issuer = "https://127.0.0.1:" + str(sock.getsockname()[1])
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", "/CN=localhost", "-addext", "subjectAltName=IP:127.0.0.1,DNS:desk.test",
                        "-keyout", "tls.key", "-out", "tls.crt"], cwd=tmp, check=True, stderr=subprocess.DEVNULL)
        os.environ.update(SSL_CERT_FILE=str(tmp/"tls.crt"), NO_PROXY="127.0.0.1,desk.test,kb.test")
        proc = subprocess.Popen([sys.argv[1], "-test.run=^TestCNZSharedBrowser$", "-test.timeout=90s"],
                                env=dict(SSL_CERT_FILE=str(tmp/"tls.crt"), CNZ_TEST_IDP=issuer, JWT_SECRET=secrets.token_urlsafe(48)),
                                cwd=tmp, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            exercise(tmp, sock, proc, issuer)
            (tmp/"done").touch()
            assert proc.wait(timeout=10) == 0 and (tmp/"revoked").exists()
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
    print("CNZ_BROWSER_OK callbacks=4 sessions=2 bound=2 unbound_denied=2 local_logouts=2")


if __name__ == "__main__":
    try:
        run()
    except Exception as exc:
        import traceback
        lines = [f.lineno for f in traceback.extract_tb(exc.__traceback__) if f.filename == __file__]
        sys.exit(f"CNZ browser failed: {type(exc).__name__}, lines {lines}")
