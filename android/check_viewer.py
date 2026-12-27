"""Exercise the packaged controller without real invitations, phones or servers."""
import base64
import hashlib
import hmac
import json
from pathlib import Path
import secrets
from urllib.parse import urlsplit
from zipfile import ZipFile

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
ORIGIN = "https://appassets.androidplatform.net"
SIGNAL = "wss://relay.example.invalid:8443"


def packaged():
    with ZipFile(ROOT / "target/WindowLink-debug.apk") as apk:
        assets = {Path(name).name: apk.read(name) for name in apk.namelist() if name.startswith("assets/rtc/")}
    assert set(assets) == {"index.html", "app.js", "manager.js", "icons.js", "rtc.js", "app.css", "manager.css"}
    for name, data in assets.items():
        source = "node_modules/lucide/dist/umd/lucide.min.js" if name == "icons.js" else name
        assert (ROOT / source).read_bytes() == data, f"Stale asset: {name}"
    return assets


def check(page):
    assets = packaged()
    token, room = secrets.token_urlsafe(24), secrets.token_hex(16)
    invitation = dict(url=SIGNAL, room=room, token=token, relay=False)
    fragment = base64.urlsafe_b64encode(json.dumps(invitation).encode()).decode().rstrip("=")
    loaded, errors, calls, messages = set(), [], [], []
    page.on("pageerror", lambda _: errors.append("script"))
    policy = ("default-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'; "
              "script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' blob: data:; connect-src " + SIGNAL)

    def asset(route):
        url = urlsplit(route.request.url)
        name = url.path[1:]
        if ORIGIN != url.scheme + "://" + url.netloc or name not in assets:
            errors.append("external")
            return route.abort()
        loaded.add(name)
        mime = {"html": "text/html", "css": "text/css", "js": "text/javascript"}[name.split(".")[-1]]
        route.fulfill(body=assets[name], content_type=mime, headers={"Content-Security-Policy": policy,
                      "Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff"})

    def signal(ws):
        calls.append(ws.url)

        def receive(data):
            assert token not in data
            msg = json.loads(data)
            if "auth" in msg:
                assert msg["auth"] == hashlib.sha256(("windowlink:" + token).encode()).hexdigest()
                ws.send(json.dumps({"type": "ready", "iceServers": []}))
            elif msg.get("type") == "offer":
                payload = "offer:" + room + ":" + msg["sdp"]
                assert msg["mac"] == hmac.digest(token.encode(), payload.encode(), "sha256").hex()
                ws.send(json.dumps({"type": "answer", "sdp": "bogus", "mac": "0" * 64}))
            messages.append(msg.get("type", "auth"))

        ws.on_message(receive)

    page.route("**/*", asset)
    page.route_web_socket("**/*", signal)
    page.goto(ORIGIN + "/index.html#wlrtc:" + fragment)
    expect(page.locator("#state")).to_have_text("邀请已失效", timeout=15000)
    assert page.url == ORIGIN + "/index.html"
    assert loaded == assets.keys() and messages == ["auth", "offer"]
    assert calls == [SIGNAL + "/v1/" + room + "/viewer"]
    assert page.evaluate("() => fetch('https://external.example.invalid/x').then(() => false, () => true)")
    assert not errors, errors


if __name__ == "__main__":
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", headless=True)
        try:
            check(browser.new_page(viewport={"width": 360, "height": 700}, is_mobile=True, has_touch=True))
            print("APK assets, invitation redaction, signed offer, invalid answer rejection and CSP: OK")
        finally:
            browser.close()
