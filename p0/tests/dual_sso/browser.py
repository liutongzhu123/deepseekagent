"""Real Chromium, P0 and patched WeKnora handlers, disposable accounts only.
F1 one login must cover both origins without sharing app cookies.
F2 a different subject with the same email must fail on both apps.
F3 local logout must revoke only the intended application's session.
F4 fail on absent handlers, skipped checks or an unexpected callback.
F5 the real compiled page must consume the callback and survive reload.
F6 identical P0 roles must not confer identical KB administration rights.
F7 logout must remove browser credentials and block a new protected navigation.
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
from urllib.parse import parse_qs, urlencode, urlsplit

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
    # F8 the workbench also loads standards and report history on login.
    os.environ.update(P0_STANDARD_DIR=str(tmp/"standards"), P0_QUOTE_DIR=str(tmp/"quotes"),
                      P0_REPORT_DIR=str(tmp/"reports"))
    os.environ.update(P0_ENV="test", P0_STORE="json", P0_DATA_DIR=str(tmp), P0_COOKIE_SECURE="1",
                      P0_AUTH_DISABLED="0", P0_OIDC_ISSUER=issuer, P0_OIDC_CLIENT_ID="desk",
                      P0_OIDC_REDIRECT_URI=callbacks["desk"], P0_WEKNORA_ADMIN_URL=entry)
    import test_oidc as fixture
    from app import auth, main
    for store in (auth.USERS_PATH, main.standard_store.DATA_DIR, main.QUOTE_DIR, main.report_store.REPORT_DIR):
        assert store.is_relative_to(tmp)
    auth.create_user("staff", "A1!" + secrets.token_urlsafe(20), role="admin", projects=[])
    auth.bind_oidc_identity("staff", issuer, "bound")
    auth.create_user("reader", "A1!" + secrets.token_urlsafe(20), role="admin", projects=[])
    auth.bind_oidc_identity("reader", issuer, "viewer")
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
                                 preferred_username="reader" if sub == "viewer" else "staff",
                                 email="reader@example.test" if sub == "viewer" else "staff@example.test",
                                 email_verified=True)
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
        for index, subject in ((1, "bound"), (2, "viewer"), (4, "other")):
            context = browser.new_context(ignore_https_errors=True, locale="zh-CN")
            # Suppress the tour. Valid identities must come from the provider.
            context.add_init_script("""if (location.hostname === 'kb.test') {
                localStorage.setItem('locale','zh-CN');
                localStorage.setItem('weknora:new-user-guide-done:v1','1');
            }""")
            context.route("**/*", lambda route: route.continue_() if route.request.url.startswith(
                (issuer + "/", p0 + "/", kb + "/")) else route.abort())
            context.set_default_timeout(8000)
            desk, console = context.new_page(), context.new_page()
            print("CNZ browser: starting", subject, flush=True)
            console.on("response", lambda r: print("KB", urlsplit(r.url).path, r.status, flush=True)
                       if urlsplit(r.url).path in {"/api/v1/auth/me", "/api/v1/auth/logout",
                                                   "/api/v1/knowledge-bases", "/api/v1/auth/oidc/callback"} else None)
            # F9 an unbound callback must never mount the protected knowledge list.
            errors, listing_requests = [], []
            def page_error(exc):
                errors.append(True)
                print("KB page error", exc.name if exc.name in {"Error", "TypeError", "ReferenceError"} else "other", flush=True)
            console.on("pageerror", page_error)
            console.on("response", lambda r: print("Fixture missing", urlsplit(r.url).path, flush=True)
                       if r.status == 404 and r.url.startswith(kb + "/api/") and
                       all(c in "abcdefghijklmnopqrstuvwxyz-/" for c in urlsplit(r.url).path[8:]) else None)
            console.on("request", lambda r: listing_requests.append(True)
                       if urlsplit(r.url).path == "/api/v1/knowledge-bases" else None)
            def signed_out():
                console.locator(".login-layout").wait_for()
                assert urlsplit(console.url).path == "/login" and not urlsplit(console.url).fragment
                assert console.evaluate("""() => ['weknora_token','weknora_refresh_token','weknora_user','weknora_tenant']
                    .every(k => !localStorage.getItem(k))""")
            desk.goto(p0 + "/login")
            desk.locator("#ssoBtn").click()
            desk.wait_for_load_state()
            def status():
                return desk.evaluate("async () => (await fetch('/api/v1/auth/me')).status")
            if subject == "other":
                assert "sso_error=account" in desk.url and status() == 401
                with console.expect_response(lambda r: urlsplit(r.url).path == api + "oidc/callback") as denied:
                    console.goto(entry)
                assert denied.value.status == 302
                error = parse_qs(urlsplit(denied.value.headers["location"]).fragment)
                assert error["oidc_error"] == ["login_failed"]
                assert "identity is not bound" in error["oidc_error_description"][0]
                signed_out()
                # F11: empty and look-alike parameters must not bypass the normal login guard.
                for suffix in ("#oidc_result=", "#not_oidc_error=invalid"):
                    console.goto(kb + "/platform/knowledge-bases" + suffix)
                    signed_out()
                console.goto(kb + "/login/session-kept")
                signed_out()
                assert len(sessions) == index and not listing_requests and not errors
                context.close()
                continue
            assert status() == 200
            account = "reader" if subject == "viewer" else "staff"
            assert desk.evaluate("async () => (await (await fetch('/api/v1/auth/me')).json()).user.username") == account
            link = desk.evaluate("async () => (await (await fetch('/api/v1/system/status')).json()).weknora.admin_console_url")
            assert link == entry
            # F14: stale storage must not trigger an old-session refresh over a valid callback.
            stale = []
            if subject == "viewer":
                console.add_init_script("""if (location.hash.startsWith('#oidc_result=')) {
                    sessionStorage.staleFixture = 'yes';
                    // F15: Lite history must not persist a callback fragment.
                    localStorage.weknora_lite_mode = 'true';
                    const save = Storage.prototype.setItem;
                    Storage.prototype.setItem = function(key, value) {
                        if (key === 'weknora_lite_last_path' && value.includes('oidc_result='))
                            sessionStorage.callbackSaved = 'yes';
                        return save.call(this, key, value)
                    };
                    localStorage.weknora_token = 'expired';
                    localStorage.weknora_refresh_token = 'expired';
                    localStorage.weknora_user = JSON.stringify({id:'old', username:'old'});
                    localStorage.weknora_current_kb = JSON.stringify({id:'old'});
                }""")
                console.on("request", lambda r: stale.append(True)
                           if r.headers.get("authorization") == "Bearer expired" else None)
            console.goto(link)
            listing = kb + "/platform/knowledge-bases"
            def check_page():
                console.locator(".kb-list-container").first.wait_for()
                assert console.url == listing and len(sessions) == index
                assert console.evaluate("() => JSON.parse(localStorage.weknora_user).username") == account
                assert console.evaluate("() => !!(localStorage.weknora_token && localStorage.weknora_refresh_token)")
                assert console.locator('[data-guide="nav-agents"],[data-guide="assistant-entry"]').count() == 0
                console.locator('[data-guide="user-menu"]:visible').first.click()
                menu = console.locator(".user-dropdown:visible").first
                menu.locator(".menu-item.danger").wait_for()
                labels = [text.strip() for text in menu.locator(".menu-item").all_inner_texts()]
                for label in ("成员管理", "模型管理", "系统管理"):
                    assert (label in labels) == (subject == "bound"), label
                assert "空间信息" not in labels
                return menu
            check_page()
            assert not any(c["name"] == auth.COOKIE_NAME for c in context.cookies(kb))
            print("CNZ browser: two callbacks, one IdP session", flush=True)
            saved = next(c for c in context.cookies(p0) if c["name"] == auth.COOKIE_NAME)
            assert saved["secure"] and saved["httpOnly"]
            assert desk.evaluate("async () => (await fetch('/api/v1/auth/logout',{method:'POST'})).ok")
            assert status() == 401
            context.add_cookies([saved])
            assert status() == 401
            # P0 logout must not revoke the separate KB session.
            with console.expect_response(lambda r: r.url == kb + api + "me") as current:
                console.reload()
            assert current.value.status == 200
            menu = check_page()
            if subject == "viewer":
                assert console.evaluate("() => sessionStorage.staleFixture === 'yes'")
                assert console.evaluate("() => !sessionStorage.callbackSaved")
                assert not stale and console.evaluate("() => !localStorage.weknora_current_kb?.includes('old')")
            print("KB reload and menu passed", subject, flush=True)
            if subject == "viewer":
                # F10/F12: retain the original tab while an unbound identity tries to sign in.
                console.evaluate("() => { window.beforeSwitch = localStorage.weknora_refresh_token }")
                context.clear_cookies(name="idp")
                subject = "other"
                switch = context.new_page()
                switch.on("pageerror", page_error)
                leaked = []
                switch.on("request", lambda r: leaked.append(True)
                          if urlsplit(r.url).path == "/api/v1/knowledge-bases" else None)
                with switch.expect_response(lambda r: urlsplit(r.url).path == api + "oidc/callback") as callback:
                    switch.goto(entry)
                failure = parse_qs(urlsplit(callback.value.headers["location"]).fragment)
                assert "identity is not bound" in failure["oidc_error_description"][0]
                for refresh in (False, True):
                    if refresh:
                        switch.reload()
                    switch.get_by_role("heading", name="本次登录未完成").wait_for()
                    assert switch.url == kb + "/login/session-kept"
                    assert not leaked and not switch.locator(".kb-list-container").count()
                # F13: even a well-formed result with invalid credentials must leave the old tab alone.
                fake = switch.evaluate("""() => btoa(JSON.stringify({
                    success: true, token: 'invalid', refresh_token: 'invalid'
                }))""")
                with switch.expect_response(lambda r: r.url == kb + api + "me" and r.status == 401):
                    switch.goto(kb + "/#oidc_result=" + fake)
                switch.get_by_role("heading", name="本次登录未完成").wait_for()
                assert switch.url == kb + "/login/session-kept" and not leaked
                switch.close()
                assert len(sessions) == 3 and not errors
                assert console.evaluate("""async () => {
                    const res = await fetch('/api/v1/auth/me', {
                        headers: {Authorization: 'Bearer ' + localStorage.weknora_token}
                    })
                    return res.ok && (await res.json()).data.user.username === 'reader'
                        && window.beforeSwitch === localStorage.weknora_refresh_token
                }""")
                print("KB rejected switch, old tab intact", flush=True)
            with console.expect_response(lambda r: r.url == kb + api + "logout") as logout:
                menu.locator(".menu-item.danger").click()
            assert logout.value.ok
            signed_out()
            console.goto(listing)
            signed_out()
            assert listing_requests and not errors
            context.close()
        assert len(challenges) == 7 and not codes and len(access) == 7
        browser.close()
    server.should_exit = True


def run():
    if not __debug__:
        raise RuntimeError("assertions required")
    assert len(sys.argv) == 3 and (Path(sys.argv[2]) / "index.html").is_file()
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
                                env=dict(CNZ_DIST=str(Path(sys.argv[2]).resolve()),
                                         SSL_CERT_FILE=str(tmp/"tls.crt"), CNZ_TEST_IDP=issuer, JWT_SECRET=secrets.token_urlsafe(48)),
                                cwd=tmp, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            exercise(tmp, sock, proc, issuer)
            (tmp/"done").touch()
            assert proc.wait(timeout=10) == 0 and (tmp/"revoked").exists()
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
    print("CNZ_BROWSER_OK callbacks=7 sessions=4 bound=4 unbound_denied=3 local_logouts=4 menus=4 reloads=2")


if __name__ == "__main__":
    try:
        run()
    except Exception as exc:
        import traceback
        lines = [f.lineno for f in traceback.extract_tb(exc.__traceback__) if f.filename == __file__]
        sys.exit(f"CNZ browser failed: {type(exc).__name__}, lines {lines}")
