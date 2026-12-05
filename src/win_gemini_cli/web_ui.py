"""Loopback HTTP interface to one user-selected Git worktree."""

from __future__ import annotations

import json
import mimetypes
import subprocess
import threading
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .workspace import UPLOAD_BYTES, Workspace

ASSETS = Path(__file__).with_name("ui_assets")
STATIC_FILES = {"/": "index.html", "/app.js": "app.js", "/style.css": "style.css", "/icons.svg": "icons.svg"}


class WorkspaceServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, cwd: Path, port: int = 0):
        self.workspace = Workspace(cwd)
        self.lock = threading.Lock()
        super().__init__(("127.0.0.1", port), WorkspaceRequest)
        self.authority = f"127.0.0.1:{self.server_port}"
        self.url = "http://" + self.authority


class WorkspaceRequest(BaseHTTPRequestHandler):
    server: WorkspaceServer

    def log_message(self, fmt, *args):
        pass

    def respond(self, code, body, content_type="application/json"):
        if content_type == "application/json":
            body = json.dumps(body, ensure_ascii=True).encode()
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(body)

    def serve(self, write: bool):
        if self.headers.get("Host") != self.server.authority:
            return self.respond(403, {"error": "Use the local workspace URL."})
        if write and (self.headers.get("Origin") != self.server.url or self.headers.get("X-Workspace-Request") != "1"):
            return self.respond(403, {"error": "Open the local workspace to make changes."})
        url = urlsplit(self.path)
        query = parse_qs(url.query)
        workspace = self.server.workspace
        try:
            if not write and url.path in STATIC_FILES:
                asset = ASSETS / STATIC_FILES[url.path]
                content_type = "text/javascript" if asset.suffix == ".js" else mimetypes.guess_type(asset.name)[0]
                return self.respond(200, asset.read_bytes(), content_type or "application/octet-stream")
            with self.server.lock:
                if not write and url.path == "/api/state":
                    state = workspace.status()
                    result = {**state, "history": workspace.history(state)}
                elif not write and url.path == "/api/diff":
                    result = workspace.diff(query.get("scope", [""])[0], query.get("path", [""])[0])
                elif write and url.path in ("/api/action", "/api/upload"):
                    upload = url.path == "/api/upload"
                    size = int(self.headers.get("Content-Length", "-1"))
                    if size < 0 or size > (UPLOAD_BYTES if upload else 64 * 1024):
                        return self.respond(413, {"error": "Request exceeds the size limit."})
                    self.connection.settimeout(30)
                    body = self.rfile.read(size)
                    if len(body) != size:
                        raise ValueError("Incomplete request.")
                    if upload:
                        message = workspace.upload(query.get("name", [""])[0], body)
                    else:
                        data = json.loads(body)
                        if not isinstance(data, dict):
                            raise ValueError("Expected an action object.")
                        message = workspace.change(data.get("action"), data)
                    result = {"message": message}
                else:
                    return self.respond(404, {"error": "Unknown route."})
            self.respond(200, result)
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            self.respond(HTTPStatus.BAD_REQUEST, {"error": str(exc)})

    def do_GET(self):
        self.serve(False)

    def do_POST(self):
        self.serve(True)


def run_workspace(cwd: Path, port: int = 0, open_browser: bool = True) -> int:
    try:
        with WorkspaceServer(cwd, port) as server:
            print(f"Source control for {server.workspace.root}\n{server.url}\nPress Ctrl+C to close.", flush=True)
            if open_browser:
                webbrowser.open(server.url)
            server.serve_forever()
    except KeyboardInterrupt:
        pass
    except (OSError, ValueError, OverflowError, subprocess.SubprocessError) as exc:
        print(f"Could not open source control: {exc}")
        return 2
    return 0
