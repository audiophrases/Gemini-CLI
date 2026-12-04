"""List ZIP contents and read individual members without extracting paths to disk."""

from __future__ import annotations

from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any
from zipfile import BadZipFile, ZipFile

from ..models import ExecutionContext, RiskLevel, ToolExecutionOutput, ToolSpec
from .common import fail, get_int, get_str, resolve_windows_path

MAX_MEMBER_BYTES = 32 * 1024 * 1024


def read_member(archive: ZipFile, name: str) -> bytes:
    try:
        info = archive.getinfo(name)
    except KeyError:
        raise ValueError(f"No ZIP member named {name!r}. Use zip_list for exact names.") from None
    if info.is_dir():
        raise ValueError(f"ZIP member {name!r} is a directory.")
    if info.flag_bits & 1:
        raise ValueError(f"ZIP member {name!r} is encrypted.")
    if info.file_size > MAX_MEMBER_BYTES:
        raise ValueError(f"ZIP member {name!r} exceeds the 32 MiB read limit.")
    with archive.open(info) as stream:
        data = stream.read(MAX_MEMBER_BYTES + 1)
    if len(data) > MAX_MEMBER_BYTES:
        raise ValueError(f"ZIP member {name!r} exceeds the 32 MiB read limit.")
    return data


def read_zip_member(path: Path, member: str) -> bytes:
    with ZipFile(path) as archive:
        return read_member(archive, member)


def handle_zip_list(args: dict[str, Any], ctx: ExecutionContext) -> ToolExecutionOutput:
    try:
        path = resolve_windows_path(get_str(args, "path", required=True), ctx.cwd)
        pattern = get_str(args, "glob", "*")
        offset = get_int(args, "offset", 0, minimum=0)
        limit = get_int(args, "limit", 60, minimum=1, maximum=200)
        with ZipFile(path) as archive:
            matches = [i for i in archive.infolist() if fnmatchcase(i.filename, pattern or "*")]
            entries = matches[offset : offset + limit]
            header = f"{path.name}: {len(matches)} matching members."
            if offset + len(entries) < len(matches):
                header += f" Next offset: {offset + len(entries)}."
            rows = [f"{i.file_size:>10} B  {i.filename}" for i in entries]
            return ToolExecutionOutput(True, "\n".join([header, *rows]))
    except (ValueError, OSError, BadZipFile) as exc:
        return fail(str(exc))


ZIP_LIST = ToolSpec(
    name="zip_list",
    risk=RiskLevel.READ,
    description="List ZIP or PPTX members with their uncompressed sizes.",
    parameters={
        "path": "archive path",
        "glob": "member name filter (default *)",
        "offset": "0-based match offset",
        "limit": "maximum entries (default 60)",
    },
    handler=handle_zip_list,
)
