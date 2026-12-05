from pathlib import Path
import subprocess
from threading import Thread

import httpx
import pytest

from win_gemini_cli import cli
from win_gemini_cli.web_ui import WorkspaceServer
from win_gemini_cli.workspace import Workspace


def git(cwd, *args):
    return subprocess.check_output(["git", *args], cwd=cwd, text=True).strip()


@pytest.fixture
def repo(tmp_path):
    git(tmp_path, "init", "-b", "main")
    git(tmp_path, "config", "user.name", "Workspace Test")
    git(tmp_path, "config", "user.email", "test@example.com")
    return tmp_path


def test_index_diff_commit_history_and_push(repo, tmp_path_factory):
    workspace = Workspace(repo)
    file = "file [1].txt"
    workspace.upload(file, b"one\n")
    workspace.upload("leave.txt", b"unstaged\n")
    assert workspace.history(workspace.status()) == []
    assert "+one" in workspace.diff("working", file)["text"]
    workspace.change("stage", {"path": file})
    workspace.change("unstage", {"path": file})
    assert (repo / file).read_bytes() == b"one\n"
    workspace.change("stage", {"path": file})
    (repo / file).write_text("two\n")
    assert "+two" in workspace.diff("working", file)["text"]
    assert "+one" in workspace.diff("staged", file)["text"]
    with pytest.raises(ValueError, match="since your review"):
        workspace.change("commit", {"message": "Outdated review", "indexVersion": "old"})
    workspace.change("commit", {"message": "First change\n\nDetails", "indexVersion": workspace.status()["indexVersion"]})
    assert git(repo, "show", "HEAD:" + file) == "one"
    assert git(repo, "ls-tree", "--name-only", "HEAD") == file
    workspace.change("stage", {"path": file})
    workspace.change("unstage", {"path": file})
    assert git(repo, "diff", "--cached") == ""
    state = workspace.status()
    first, = workspace.history(state)
    assert first["subject"] == "First change" and "+one" in workspace.diff("history", first["id"])["text"]
    remote = tmp_path_factory.mktemp("remote")
    git(remote, "init", "--bare")
    git(repo, "remote", "add", "origin", str(remote))
    state = workspace.status()
    with pytest.raises(ValueError):
        workspace.change("push", {**state, "head": "old"})
    workspace.change("push", state)
    assert git(remote, "rev-parse", "refs/heads/main") == first["id"]
    assert workspace.status()["upstream"] == "origin/main"


def test_workspace_upload_and_http_boundaries(repo: Path):
    with WorkspaceServer(repo) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with httpx.Client(base_url=server.url, trust_env=False) as client:
                assert client.get("/").status_code == 200
                assert client.get("/api/state").json()["name"] == repo.name
                assert client.get("/api/state", headers={"Host": "other.test"}).status_code == 403
                headers = {"Origin": server.url, "X-Workspace-Request": "1"}
                endpoint = "/api/upload"
                assert client.post(endpoint, headers={**headers, "Origin": "https://other.test"}).status_code == 403
                assert client.post(endpoint, headers={"Origin": server.url}).status_code == 403
                for invalid in ("", "../outside", ".git/config", "C:outside", "aux.txt"):
                    assert client.post(endpoint, params={"name": invalid}, headers=headers).status_code == 400
                for expected in [200, 400]:
                    response = client.post(endpoint, params={"name": "photo.bin"}, headers=headers, content=b"\0\1")
                    assert response.status_code == expected
                result = client.get("/api/diff", params={"scope":"working", "path":"photo.bin"}).json()
                assert "Binary file" in result["text"]
        finally:
            server.shutdown()
            thread.join()


def test_relay_shortcut_reuses_workspace_and_stops_on_exit(repo, monkeypatch):
    urls = []
    def open_browser(url):
        assert httpx.get(url + "/api/state", trust_env=False).json()["root"] == str(repo)
        urls.append(url)
        return True

    commands = iter(["w", "w", "q"])
    monkeypatch.setattr(cli.webbrowser, "open", open_browser)
    monkeypatch.setattr("builtins.input", lambda _: next(commands))
    monkeypatch.setenv("WIN_GEMINI_DATA_DIR", str(repo.parent / "appdata"))
    assert cli.main(["--manual", "--no-bridge", "--no-clipboard-init", "--cwd", str(repo)]) == 0
    assert len(urls) == 2 and urls[0] == urls[1]
    with pytest.raises((httpx.ConnectError, httpx.ConnectTimeout)):
        httpx.get(urls[0], trust_env=False, timeout=1)
