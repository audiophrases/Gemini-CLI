"""Tests for filesystem tools."""

from pathlib import Path

from win_gemini_cli.models import ExecutionContext
from win_gemini_cli.tools.filesystem import (
    handle_fs_edit,
    handle_fs_find,
    handle_fs_list,
    handle_fs_manage,
    handle_fs_read,
    handle_fs_search,
    handle_fs_write,
)


def _ctx(tmp_path: Path) -> ExecutionContext:
    return ExecutionContext(
        cwd=tmp_path,
        captures_dir=tmp_path / ".relay_captures",
        session_dir=tmp_path / ".relay_logs",
    )


def test_filesystem_crud_search_and_find(tmp_path: Path):
    ctx = _ctx(tmp_path)

    w = handle_fs_write({"path": "sub/hello.py", "content": "def greet():\n    return 'hello'\n"}, ctx)
    assert w.ok

    r = handle_fs_read({"path": "sub/hello.py", "start_line": 1, "end_line": 5}, ctx)
    assert r.ok
    assert "1: def greet():" in r.output

    e = handle_fs_edit({"path": "sub/hello.py", "old_text": "'hello'", "new_text": "'neon'"}, ctx)
    assert e.ok
    assert "-    return 'hello'" in e.output
    assert "+    return 'neon'" in e.output

    s = handle_fs_search({"path": ".", "query": "neon"}, ctx)
    assert s.ok
    assert "sub/hello.py:2:" in s.output

    f = handle_fs_find({"path": ".", "pattern": "*.py", "kind": "file"}, ctx)
    assert f.ok
    assert "sub/hello.py" in f.output

    ls = handle_fs_list({"path": "sub"}, ctx)
    assert ls.ok
    assert "hello.py" in ls.output


def test_fs_edit_requires_unique_match_unless_replace_all(tmp_path: Path):
    ctx = _ctx(tmp_path)
    (tmp_path / "dup.txt").write_text("foo\nfoo\n", encoding="utf-8")

    err = handle_fs_edit({"path": "dup.txt", "old_text": "foo", "new_text": "bar"}, ctx)
    assert not err.ok
    assert "matched 2 occurrences" in err.output

    ok = handle_fs_edit({"path": "dup.txt", "old_text": "foo", "new_text": "bar", "replace_all": True}, ctx)
    assert ok.ok
    assert (tmp_path / "dup.txt").read_text(encoding="utf-8") == "bar\nbar\n"


def test_fs_manage_copy_move_delete_and_control_char_guard(tmp_path: Path):
    ctx = _ctx(tmp_path)
    (tmp_path / "a.txt").write_text("data", encoding="utf-8")

    mk = handle_fs_manage({"action": "mkdir", "source": "folder"}, ctx)
    assert mk.ok
    assert (tmp_path / "folder").is_dir()

    cp = handle_fs_manage({"action": "copy", "source": "a.txt", "destination": "folder/b.txt"}, ctx)
    assert cp.ok
    assert (tmp_path / "folder" / "b.txt").exists()

    mv = handle_fs_manage({"action": "move", "source": "folder/b.txt", "destination": "folder/c.txt"}, ctx)
    assert mv.ok
    assert (tmp_path / "folder" / "c.txt").exists()

    rm = handle_fs_manage({"action": "delete", "source": "folder/c.txt", "permanent": True}, ctx)
    assert rm.ok
    assert not (tmp_path / "folder" / "c.txt").exists()

    bad = handle_fs_read({"path": "C:\new_folder\file.txt"}, ctx)
    assert not bad.ok
    assert "control character" in bad.output.lower()


def test_binary_file_rejected_by_fs_read(tmp_path: Path):
    ctx = _ctx(tmp_path)
    (tmp_path / "bin.dat").write_bytes(b"\x00\x01\x02\x03")
    res = handle_fs_read({"path": "bin.dat"}, ctx)
    assert not res.ok
    assert "binary" in res.output.lower()
