"""Git worktree operations used by the local source-control UI."""

from __future__ import annotations

import hashlib
import ntpath
import re
from pathlib import Path, PureWindowsPath

from .tools.git_tools import _run_git

PREVIEW_BYTES = 192 * 1024
UPLOAD_BYTES = 16 * 1024 * 1024


def git(root: Path, *args: str, timeout: int = 30, output_limit: int | None = None) -> str:
    code, output, error = _run_git(["--literal-pathspecs", *args], root, timeout, output_limit=output_limit)
    if code:
        raise ValueError((error or output).strip() or f"Git exited with code {code}.")
    return output


class Workspace:
    def __init__(self, cwd: Path):
        self.root = Path(git(cwd, "rev-parse", "--show-toplevel").rstrip("\n")).resolve()

    def status(self) -> dict:
        records = git(self.root, "status", "--porcelain=v2", "-z", "--branch",
                      "--no-renames", "--untracked-files=all").split("\0")
        headers, files = {}, []
        staged_entries = []
        for record in records:
            if record.startswith("# "):
                key, value = record[2:].split(" ", 1)
                headers[key] = value
            elif record.startswith("? "):
                files.append({"path": record[2:], "index": ".", "work": "?"})
            elif record.startswith(("1 ", "u ")):
                fields = record.split(" ", 8 if record.startswith("1 ") else 10)
                index, work = fields[1]
                if fields[0] == "u":
                    index, work = ".", "U"
                elif index != ".":
                    # Index mode and blob ID identify the content the user will commit.
                    staged_entries.append((fields[-1], index, fields[4], fields[7]))
                files.append({"path": fields[-1], "index": index, "work": work})
        ahead, behind = headers.get("branch.ab", "+0 -0").split()
        branch = headers["branch.head"]
        remotes = git(self.root, "remote").splitlines()
        remote, ref = "", ""
        if branch != "(detached)":
            tracking = git(self.root, "for-each-ref", "--format=%(upstream:remotename)%00%(upstream:remoteref)",
                           "refs/heads/" + branch).rstrip("\n")
            if "\0" in tracking:
                remote, ref = tracking.split("\0", 1)
            if not remote:
                remote = "origin" if "origin" in remotes else remotes[0] if len(remotes) == 1 else ""
                ref = "refs/heads/" + branch
        target = None
        if remote in remotes and ref.startswith("refs/heads/"):
            target = {"remote": remote, "branch": ref.removeprefix("refs/heads/")}
        return {"name": self.root.name, "root": str(self.root), "branch": branch,
                "head": headers["branch.oid"], "upstream": headers.get("branch.upstream", ""),
                "ahead": int(ahead), "behind": abs(int(behind)), "target": target, "files": files,
                "indexVersion": hashlib.sha256(repr((branch, headers["branch.oid"], staged_entries)).encode()).hexdigest()}

    def history(self, status: dict) -> list[dict]:
        if status["head"] == "(initial)":
            return []
        values = git(self.root, "log", "-30", "-z", "--format=%H%x00%h%x00%an%x00%aI%x00%s").removesuffix("\0").split("\0")
        keys = ("id", "short", "author", "date", "subject")
        return [dict(zip(keys, values[i:i + len(keys)], strict=True))
                for i in range(0, len(values), len(keys))]

    def branches(self) -> list[str]:
        refs = git(self.root, "for-each-ref", "--sort=-committerdate", "--count=200", "--format=%(refname)", "refs/heads/")
        return [ref.removeprefix("refs/heads/") for ref in refs.splitlines()]

    def _entry(self, path: str) -> dict:
        for entry in self.status()["files"]:
            if entry["path"] == path:
                return entry
        raise ValueError("This change is no longer present. Refresh the workspace.")

    def diff(self, scope: str, path: str) -> dict:
        options = ["--no-ext-diff", "--no-textconv", "--no-color", "--no-renames"]
        truncated = False
        if scope == "history":
            if not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", path):
                raise ValueError("Invalid commit ID.")
            text = git(self.root, "show", "--format=", "--first-parent", *options, path + "^{commit}", "--", output_limit=PREVIEW_BYTES)
        elif scope in ("staged", "working"):
            entry = self._entry(path)
            if scope == "working" and entry["work"] == "?":
                source = self.root / path
                if source.is_symlink() or source.resolve() != source or not source.is_file():
                    return {"text": "No regular file preview available.", "truncated": False}
                with source.open("rb") as stream:
                    data = stream.read(PREVIEW_BYTES + 1)
                if b"\0" in data:
                    return {"text": "Binary file. No text diff available.", "truncated": False}
                truncated = len(data) > PREVIEW_BYTES
                lines = data[:PREVIEW_BYTES].decode("utf-8", "replace").splitlines()
                text = "\n".join([f"@@ -0,0 +1,{len(lines)} @@", *("+" + line for line in lines)]) if lines else "Empty file."
            else:
                mode = ["--cached"] if scope == "staged" else []
                text = git(self.root, "diff", *options, *mode, "--", path, output_limit=PREVIEW_BYTES)
        else:
            raise ValueError("Unknown diff view.")
        rows = text[:PREVIEW_BYTES].splitlines()
        return {"text": "\n".join(rows[:2500]), "truncated": truncated or len(text) > PREVIEW_BYTES or len(rows) > 2500}

    def change(self, action: str, data: dict) -> str:
        if action in ("stage", "unstage"):
            path = data.get("path")
            entry = self._entry(path)
            if action == "stage" and entry["work"] != ".":
                git(self.root, "add", "-A", "--", path)
            elif action == "unstage" and entry["index"] != ".":
                if self.status()["head"] == "(initial)":
                    git(self.root, "rm", "--cached", "-f", "--", path)
                else:
                    git(self.root, "restore", "--staged", "--", path)
            else:
                raise ValueError("This change has already moved. Refresh the workspace.")
            return "File staged." if action == "stage" else "File unstaged."
        if action in ("stage_all", "unstage_all"):
            state = self.status()
            if any(f["work"] == "U" for f in state["files"]):
                raise ValueError("Resolve each conflict and stage the resolved files one at a time.")
            if action == "stage_all":
                if not any(f["work"] != "." for f in state["files"]):
                    raise ValueError("There are no unstaged changes.")
                git(self.root, "add", "-A", "--", ".")
                return "All changes staged."
            if not any(f["index"] != "." for f in state["files"]):
                raise ValueError("Nothing is staged.")
            if state["head"] == "(initial)":
                git(self.root, "rm", "--cached", "-r", "-f", "-q", "--", ".")
            else:
                git(self.root, "restore", "--staged", "--", ".")
            return "All changes unstaged."
        if action == "discard":
            path = data.get("path")
            entry = self._entry(path)
            if entry["work"] == "U":
                raise ValueError("Resolve the conflict in your editor instead of discarding it.")
            if entry["work"] == "." or entry["work"] != data.get("status"):
                raise ValueError("This change has moved since you reviewed it. Refresh the workspace.")
            if entry["work"] == "?":
                git(self.root, "clean", "-f", "-q", "--", path)
                return f"Deleted {path}."
            git(self.root, "restore", "--worktree", "--", path)
            return f"Discarded changes to {path}."
        if action == "fetch":
            target = self.status()["target"]
            if not git(self.root, "remote").strip():
                raise ValueError("This repository has no remote to fetch from.")
            git(self.root, "fetch", "--prune", *(["--", target["remote"]] if target else ["--all"]), timeout=90)
            return f"Fetched {target['remote']}." if target else "Fetched all remotes."
        if action == "pull":
            state = self.status()
            if state["branch"] != data.get("branch"):
                raise ValueError("The branch changed. Refresh before pulling.")
            if not state["upstream"]:
                raise ValueError("This branch has no upstream yet. Push it once to set one.")
            if any(f["work"] == "U" for f in state["files"]):
                raise ValueError("Resolve the current conflicts before pulling.")
            if state["target"]:
                git(self.root, "fetch", "--prune", "--", state["target"]["remote"], timeout=90)
            ahead, behind = map(int, git(self.root, "rev-list", "--left-right", "--count",
                                         "HEAD...@{upstream}", "--").split())
            if not behind:
                return f"Already up to date with {state['upstream']}."
            if ahead:
                raise ValueError(f"This branch and {state['upstream']} have both changed ({ahead} local, {behind} "
                                 "remote commits). Merge or rebase them in a terminal, then refresh.")
            git(self.root, "merge", "--ff-only", "@{upstream}", timeout=90)
            return f"Pulled {behind} commit{'s' if behind != 1 else ''} from {state['upstream']}."
        if action == "switch":
            name = data.get("branch")
            if not isinstance(name, str) or not name:
                raise ValueError("Choose a branch.")
            try:
                git(self.root, "rev-parse", "--verify", "--quiet", "refs/heads/" + name)
            except ValueError:
                raise ValueError(f"There is no local branch named {name}.") from None
            if name == self.status()["branch"]:
                raise ValueError(f"Already on {name}.")
            git(self.root, "switch", "--", name)
            return f"Switched to {name}."
        if action == "create_branch":
            name = data.get("branch")
            name = name.strip() if isinstance(name, str) else ""
            try:
                # --branch also expands @{-1} and similar; only accept a name that is already in its final form.
                valid = git(self.root, "check-ref-format", "--branch", name).strip() == name
            except ValueError:
                valid = False
            if not name or not valid:
                raise ValueError("Enter a valid branch name, such as feature/login-form.")
            git(self.root, "switch", "-c", name)
            return f"Created and switched to {name}."
        if action == "commit":
            message = data.get("message")
            if not isinstance(message, str) or not message.strip():
                raise ValueError("Enter a commit message.")
            if data.get("indexVersion") != self.status()["indexVersion"]:
                raise ValueError("Staged changes have moved since your review. Check the refreshed diff before committing.")
            return git(self.root, "commit", "-m", message.strip()).strip()
        if action == "push":
            state = self.status()
            target = state["target"]
            if not target or target != data.get("target") or state["head"] != data.get("head") or state["branch"] != data.get("branch"):
                raise ValueError("The branch or push destination changed. Refresh before pushing.")
            track = [] if state["upstream"] else ["--set-upstream"]
            git(self.root, "push", *track, "--", target["remote"], f"HEAD:refs/heads/{target['branch']}", timeout=90)
            return f"Pushed to {target['remote']}/{target['branch']}."
        raise ValueError("Unknown workspace action.")

    def upload(self, name: str, content: bytes) -> str:
        # The picker accepts plain filenames. Never interpret a browser-supplied path.
        if (not name or name in (".", "..") or "/" in name or "\\" in name
                or name.rstrip(". ") != name or name.casefold() == ".git"
                or PureWindowsPath(name).drive or ntpath.isreserved(name)
                or re.search(r'[<>:"|?*\x00-\x1f]', name)):
            raise ValueError("Choose a valid filename without a directory.")
        if len(content) > UPLOAD_BYTES:
            raise ValueError("Each upload must be 16 MiB or smaller.")
        target = self.root / name
        try:
            stream = target.open("xb")
        except FileExistsError:
            raise ValueError(f"{name} already exists. Rename the upload to keep both files.") from None
        try:
            with stream:
                stream.write(content)
        except OSError:
            target.unlink(missing_ok=True)
            raise
        return f"Added {name} to the repository folder."
