"""Run with python -m pwa.tests.browser_smoke. No server, tunnel or desktop hardware."""
from fastapi.testclient import TestClient
from playwright.sync_api import expect, sync_playwright
from pathlib import Path
import sys

from gateway.remote_control import OwnerSession, controller_app

ORIGIN = "https://xenox.invalid"


def run():
    muted = []
    events = []
    session = OwnerSession(lambda: bool(muted), lambda: muted.append(True), events.append)

    async def dispatch(key, action, code):
        return session.handle(key, action, code)

    async def answer(question):
        assert question == "Hello XenoX"
        return "Simulated answer"
    app = controller_app(ORIGIN, dispatch, ask=answer)

    def handle(route):
        req = route.request
        if not req.url.startswith(ORIGIN + "/"):
            return route.abort()
        reply = client.request(req.method, req.url, headers=req.headers, content=req.post_data_buffer)
        route.fulfill(status=reply.status_code, headers=dict(reply.headers), body=reply.content)

    with TestClient(app, base_url=ORIGIN) as client, sync_playwright() as p:
        opts = {} if Path(p.chromium.executable_path).exists() else {"channel": "msedge"}
        browser = p.chromium.launch(headless=True, **opts)
        context = browser.new_context(viewport={"width": 360, "height": 740},
                                      is_mobile=True, has_touch=True, service_workers="block")
        context.route("**/*", handle)
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("dialog", lambda dialog: dialog.accept())
        for grant in [False, True]:
            session = OwnerSession(lambda: bool(muted), lambda: muted.append(True), events.append)
            page.goto(ORIGIN + "/pwa/#" + session.code)
            expect(page.locator("#code")).to_have_value(session.code)
            assert session.state == "waiting" and "#" not in page.url
            if grant and "screens" in sys.argv:
                from pwa.tests.visual import capture
                capture(page,"pair")
            page.locator("#pair").click()
            expect(page.locator("#state")).to_have_text("Pending")
            expect(page.locator("#fingerprint")).to_have_text(session.key[:16])
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            page.reload()
            expect(page.locator("#state")).to_have_text("Pending")
            expect(page.locator("#code")).to_have_value("")
            session.approve(grant, grant)
            page.locator("#status").click()
            expect(page.locator("#state")).to_have_text("Paired")
            if grant:
                page.locator("#question").fill("Hello XenoX")
                page.locator("#ask").click()
                expect(page.locator("#answer")).to_have_text("Simulated answer")
                if "screens" in sys.argv:
                    capture(page,"chat")
                page.locator("[data-page=identity]").click()
                page.locator("#mute").click()
                expect(page.locator("#mic")).to_contain_text("microphone muted")
                assert muted == [True]
            expect(page.locator("#mute")).to_be_hidden()
            page.evaluate("window.dispatchEvent(new Event('offline'))")
            expect(page.locator("#state")).to_have_text("Unverified")
            expect(page.locator("#questions")).to_be_hidden()
            page.reload()
            expect(page.locator("#state")).to_have_text("Paired")
            if grant:
                assert muted == [True]
                expect(page.locator("#answer")).to_be_empty()
            page.locator("[data-page=activity]").click()
            expect(page.locator("#activity")).to_be_visible()
            page.locator("[data-page=settings]").click()
            page.locator("#still").set_checked(grant)
            page.locator("#solid").set_checked(grant)
            page.locator("#revoke").click()
            expect(page.locator("#message")).to_contain_text("Access revoked")
            assert session.state == "revoked"
            page.reload()
            expect(page.locator("#message")).to_contain_text("Connect to your own computer")
            page.goto("about:blank")
        assert not errors, errors
        browser.close()
    print("Controller and FastAPI integration passed at 360px, with mocked assistant.")


if __name__ == "__main__":
    run()


