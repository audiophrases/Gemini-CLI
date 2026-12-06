"""Exercise the unpacked extension against a local, non-Gemini single-page chat."""

import os
import shutil
import subprocess
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from win_gemini_cli.autopilot import ChatAutopilot
from win_gemini_cli.bridge import BRIDGE_PORT_COUNT, BrowserBridge

SELECTORS = {"reply": ".answer", "send": "#post", "user": ".my-message"}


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


def _chromium() -> str:
    chromium = os.environ.get("WEB_AI_TEST_CHROMIUM") or shutil.which("chromium")
    if not chromium:
        cache = Path(os.environ.get("LOCALAPPDATA", "")) / "ms-playwright"
        chromium = next(cache.glob("chromium-*/chrome-win64/chrome.exe"), None)
    if not chromium:
        pytest.skip("Set WEB_AI_TEST_CHROMIUM to a Chromium build supporting unpacked extensions.")
    return str(chromium)


@contextmanager
def _browser_with_extension(tmp_path: Path, first_port: int):
    """A disposable Chromium profile whose extension looks for terminals from ``first_port``, and a chat page."""
    chromium = _chromium()
    extension = tmp_path / "extension"
    shutil.copytree(Path(__file__).resolve().parents[1] / "chrome-extension", extension)
    shared = extension / "src/shared.js"
    shared.write_text(shared.read_text(encoding="utf-8").replace("DEFAULT_PORT = 17337", f"DEFAULT_PORT = {first_port}"), encoding="utf-8")
    with ThreadingHTTPServer(("127.0.0.1", 0), ChatPage) as page:
        threading.Thread(target=page.serve_forever, daemon=True).start()
        browser = subprocess.Popen(
            [chromium, "--headless", "--no-first-run", "--disable-background-networking",
             f"--user-data-dir={tmp_path / 'profile'}", f"--disable-extensions-except={extension}",
             f"--load-extension={extension}", "about:blank"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        try:
            yield f"http://127.0.0.1:{page.server_port}"
        finally:
            browser.terminate()
            browser.wait(timeout=10)
            page.shutdown()


def _wait_until(condition, seconds: float) -> None:
    deadline = time.monotonic() + seconds
    while not condition() and time.monotonic() < deadline:
        time.sleep(.1)


def _chat_replies(bridge: BrowserBridge) -> list[dict]:
    return [{**event.data, "provider": "web"} for event in bridge.poll_events() if event.kind == "chat_reply"]


def test_extension_routes_two_turns_after_chat_url_changes(tmp_path):
    bridge = BrowserBridge(port=0, chat_provider="web")
    bridge.start()
    try:
        with _browser_with_extension(tmp_path, bridge.port) as url:
            ap = ChatAutopilot(bridge, provider="web", chat_url=url + "/start", selectors=SELECTORS)
            _wait_until(lambda: ap.available, 15)
            assert ap.active
            for new_chat, prompt in [(True, "first message"), (False, "tool result")]:
                ap.send(prompt, new_chat=new_chat)
                replies: list[dict] = []
                _wait_until(lambda: replies.extend(_chat_replies(bridge)) or replies, 12)
                (reply,) = replies
                assert ap.accepts_reply(reply)
                assert reply["text"] == "Reply to " + prompt and reply["chat_path"] == url + "/thread/one"
                ap.note_reply(reply)
    finally:
        bridge.stop()


def test_one_extension_serves_two_terminals_each_with_its_own_chat(tmp_path):
    # Two terminals, as two web-ai-cli processes would start them: the second takes the next free port.
    first = BrowserBridge(port=0, chat_provider="web", folder="D:/first", session="first-0001")
    first.start()
    second = BrowserBridge(port=first.port, port_count=BRIDGE_PORT_COUNT, chat_provider="web",
                           folder="D:/second", session="second-0002")
    second.start()
    try:
        assert second.port != first.port
        with _browser_with_extension(tmp_path, first.port) as url:
            pilots = {
                bridge.session: (bridge, ChatAutopilot(bridge, provider="web", chat_url=f"{url}/{bridge.session}",
                                                       selectors=SELECTORS))
                for bridge in (first, second)
            }
            _wait_until(lambda: all(ap.available for _, ap in pilots.values()), 20)
            assert all(ap.active for _, ap in pilots.values())

            for name, (_, ap) in pilots.items():
                ap.send(f"task for {name}", new_chat=True)
            assert pilots["first-0001"][1].tab_id != pilots["second-0002"][1].tab_id

            received: dict[str, list[dict]] = {name: [] for name in pilots}
            _wait_until(lambda: [received[name].extend(_chat_replies(bridge)) for name, (bridge, _) in pilots.items()]
                        and all(received.values()), 12)
            time.sleep(1)  # nothing else arrives late
            for name, (bridge, ap) in pilots.items():
                received[name].extend(_chat_replies(bridge))
                (reply,) = received[name]
                assert reply["text"] == f"Reply to task for {name}" and ap.accepts_reply(reply)
    finally:
        second.stop()
        first.stop()
