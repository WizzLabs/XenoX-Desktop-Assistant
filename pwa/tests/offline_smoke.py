"""Exercise the actual browser worker against public shell files on loopback only."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

from playwright.sync_api import sync_playwright, expect
from gateway.remote_control import ASSETS, ROOT


class Shell(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        name = self.path.removeprefix("/pwa/") or "index.html"
        if not self.path.startswith("/pwa/") or name not in ASSETS:
            return self.send_error(404)
        data = (ROOT / name).read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", {".js": "text/javascript", ".css": "text/css",
                         ".png": "image/png", ".webmanifest": "application/manifest+json",
                         ".html": "text/html"}[Path(name).suffix])
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def run():
    with ThreadingHTTPServer(("127.0.0.1", 0), Shell) as server, sync_playwright() as p:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            opts = {} if Path(p.chromium.executable_path).exists() else {"channel": "msedge"}
            browser = p.chromium.launch(headless=True, **opts)
            context = browser.new_context(viewport={"width":360, "height":740}, is_mobile=True)
            page = context.new_page()
            url = f"http://127.0.0.1:{server.server_port}/pwa/"
            page.goto(url)
            page.wait_for_function("!!navigator.serviceWorker.controller", timeout=10000)
            page.reload()
            assert page.evaluate("!!navigator.serviceWorker.controller")
            cached = page.evaluate("""async () => (await Promise.all((await caches.keys()).map(
                async name => (await (await caches.open(name)).keys()).map(r => r.url)))).flat()""")
            assert len(cached) == 7 and all(path.startswith(url) and "#" not in path for path in cached)
            # Kill the origin itself. Browser offline emulation can exempt localhost.
            server.shutdown()
            server.server_close()
            page.reload()
            expect(page.locator("h1")).to_have_text("Desktop assistant")
            page.evaluate("window.dispatchEvent(new Event('offline'))")
            expect(page.locator("#message")).to_contain_text("Offline")
            expect(page.locator("#questions")).to_be_hidden()
            expect(page.locator("#mute")).to_be_hidden()
            assert offline_post_failed(page)
            browser.close()
        finally:
            server.shutdown()
            thread.join(2)
    print("Offline PWA shell, scope and control-cache isolation passed.")


def offline_post_failed(page):
    return page.evaluate("""async () => {
        try { await fetch('/control/challenge', {method: 'POST'}); return false; }
        catch { return true; }
    }""")


if __name__ == "__main__":
    run()

