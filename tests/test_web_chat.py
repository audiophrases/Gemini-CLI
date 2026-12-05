"""Exercise the unpacked extension against a local, non-Gemini single-page chat."""

import os
import shutil
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from win_gemini_cli.autopilot import ChatAutopilot
from win_gemini_cli.bridge import BrowserBridge


class ChatPage(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(b"""<!doctype html><article class="answer">History</article>
            <form><textarea id="editor"></textarea><button type="button" id="post">Go</button></form>
            <script>post.onclick = () => {
                const user = document.createElement('p'); user.className = 'my-message';
                user.textContent = editor.value; editor.value = ''; document.body.append(user);
                history.replaceState(null, '', '/thread/one');
                const reply = document.createElement('article'); reply.className = 'answer';
                reply.textContent = 'Reply to ' + user.textContent; document.body.append(reply);
            };</script>""")

    def log_message(self, fmt, *args):
        pass


def test_extension_routes_two_turns_after_chat_url_changes(tmp_path):
    chromium = os.environ.get("WEB_AI_TEST_CHROMIUM") or shutil.which("chromium")
    if not chromium:
        cache = Path(os.environ.get("LOCALAPPDATA", "")) / "ms-playwright"
        chromium = next(cache.glob("chromium-*/chrome-win64/chrome.exe"), None)
    if not chromium:
        pytest.skip("Set WEB_AI_TEST_CHROMIUM to a Chromium build supporting unpacked extensions.")
    bridge = BrowserBridge(port=0, chat_provider="web")
    bridge.start()
    try:
        # Point this disposable browser profile at its own relay before the worker starts.
        extension = tmp_path / "extension"
        shutil.copytree(Path(__file__).resolve().parents[1] / "chrome-extension", extension)
        shared = extension / "src/shared.js"
        shared.write_text(shared.read_text(encoding="utf-8").replace("DEFAULT_PORT = 17337", f"DEFAULT_PORT = {bridge.port}"), encoding="utf-8")
        with ThreadingHTTPServer(("127.0.0.1", 0), ChatPage) as page:
            threading.Thread(target=page.serve_forever, daemon=True).start()
            url = f"http://127.0.0.1:{page.server_port}"
            browser = subprocess.Popen(
                [str(chromium), "--headless", "--no-first-run", "--disable-background-networking",
                 f"--user-data-dir={tmp_path / 'profile'}", f"--disable-extensions-except={extension}",
                 f"--load-extension={extension}", "about:blank"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            try:
                ap = ChatAutopilot(bridge, provider="web", chat_url=url + "/start",
                                   selectors={"reply": ".answer", "send": "#post", "user": ".my-message"})
                deadline = time.monotonic() + 15
                while not ap.available and time.monotonic() < deadline:
                    time.sleep(.1)
                assert ap.active
                for new_chat, prompt in [(True, "first message"), (False, "tool result")]:
                    ap.send(prompt, new_chat=new_chat)
                    reply = None
                    deadline = time.monotonic() + 12
                    while reply is None and time.monotonic() < deadline:
                        for event in bridge.poll_events():
                            if event.kind == "chat_reply":
                                reply = {**event.data, "provider": "web"}
                        time.sleep(.1)
                    assert reply and ap.accepts_reply(reply)
                    assert reply["text"] == "Reply to " + prompt and reply["chat_path"] == url + "/thread/one"
                    ap.note_reply(reply)
            finally:
                browser.terminate()
                browser.wait(timeout=10)
                page.shutdown()
    finally:
        bridge.stop()
