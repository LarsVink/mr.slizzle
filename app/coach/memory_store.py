"""Storage for Claude's memory tool (memory_20250818), kept in the memory_notes table.

Claude sends commands (view, create, str_replace, insert, delete, rename) on paths under
/memories. Each "file" is one row. Directories are implied by path prefixes.
"""

from __future__ import annotations

import posixpath

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import tenant
from app.models import MemoryNote
from app.timeutil import utcnow

ROOT = "/memories"
MAX_FILE_CHARS = 20_000


class MemoryError_(Exception):
    pass


def normalize(path: str) -> str:
    if not path:
        raise MemoryError_("A path is required.")
    path = path.strip().replace("\\", "/")
    if not path.startswith("/"):
        path = ROOT + "/" + path
    norm = posixpath.normpath(path)
    if norm != ROOT and not norm.startswith(ROOT + "/"):
        raise MemoryError_(f"Paths must be inside {ROOT}.")
    return norm


async def _get(db: AsyncSession, path: str) -> MemoryNote | None:
    return await db.get(MemoryNote, (tenant.current(), path))


async def _children(db: AsyncSession, prefix: str) -> list[MemoryNote]:
    prefix = prefix.rstrip("/") + "/"
    result = await db.execute(select(MemoryNote).where(MemoryNote.path.startswith(prefix)).order_by(MemoryNote.path))
    return list(result.scalars().all())


async def view(db: AsyncSession, path: str, view_range: list[int] | None = None) -> str:
    path = normalize(path)
    note = await _get(db, path)
    if note is not None:
        lines = note.content.split("\n")
        start, end = 1, len(lines)
        if view_range and len(view_range) == 2:
            start = max(1, view_range[0])
            end = len(lines) if view_range[1] == -1 else min(len(lines), view_range[1])
        numbered = [f"{i:6d}\t{lines[i - 1]}" for i in range(start, end + 1)]
        return f"Contents of {path}:\n" + "\n".join(numbered)
    children = await _children(db, path)
    if children or path == ROOT:
        listing = [f"- {c.path} ({len(c.content)} chars)" for c in children]
        return f"Directory {path}:\n" + ("\n".join(listing) if listing else "(empty)")
    raise MemoryError_(f"{path} does not exist.")


async def create(db: AsyncSession, path: str, file_text: str) -> str:
    path = normalize(path)
    if path == ROOT:
        raise MemoryError_("Cannot write to the root directory.")
    if len(file_text) > MAX_FILE_CHARS:
        raise MemoryError_(f"File too long ({len(file_text)} chars). Keep notes under {MAX_FILE_CHARS} chars; split or condense.")
    note = await _get(db, path)
    if note:
        note.content = file_text
        note.updated_at = utcnow()
        return f"Overwrote {path}."
    db.add(MemoryNote(path=path, content=file_text))
    return f"Created {path}."


async def str_replace(db: AsyncSession, path: str, old_str: str, new_str: str) -> str:
    path = normalize(path)
    note = await _get(db, path)
    if note is None:
        raise MemoryError_(f"{path} does not exist.")
    count = note.content.count(old_str)
    if count == 0:
        raise MemoryError_(f"old_str not found in {path}.")
    if count > 1:
        raise MemoryError_(f"old_str appears {count} times in {path}; include more context so it is unique.")
    note.content = note.content.replace(old_str, new_str, 1)
    note.updated_at = utcnow()
    return f"Edited {path}."


async def insert(db: AsyncSession, path: str, insert_line: int, insert_text: str) -> str:
    path = normalize(path)
    note = await _get(db, path)
    if note is None:
        raise MemoryError_(f"{path} does not exist.")
    lines = note.content.split("\n") if note.content else []
    if insert_line < 0 or insert_line > len(lines):
        raise MemoryError_(f"insert_line must be between 0 and {len(lines)}.")
    new_lines = insert_text.split("\n")
    lines[insert_line:insert_line] = new_lines
    note.content = "\n".join(lines)
    note.updated_at = utcnow()
    return f"Inserted {len(new_lines)} line(s) into {path} after line {insert_line}."


async def delete_path(db: AsyncSession, path: str) -> str:
    path = normalize(path)
    if path == ROOT:
        raise MemoryError_("Cannot delete the root directory.")
    note = await _get(db, path)
    if note:
        await db.delete(note)
        return f"Deleted {path}."
    children = await _children(db, path)
    if not children:
        raise MemoryError_(f"{path} does not exist.")
    await db.execute(delete(MemoryNote).where(MemoryNote.path.startswith(path.rstrip("/") + "/")))
    return f"Deleted directory {path} ({len(children)} file(s))."


async def rename(db: AsyncSession, old_path: str, new_path: str) -> str:
    old_path, new_path = normalize(old_path), normalize(new_path)
    if await _get(db, new_path):
        raise MemoryError_(f"{new_path} already exists.")
    note = await _get(db, old_path)
    if note:
        db.add(MemoryNote(path=new_path, content=note.content))
        await db.delete(note)
        return f"Renamed {old_path} to {new_path}."
    children = await _children(db, old_path)
    if not children:
        raise MemoryError_(f"{old_path} does not exist.")
    for child in children:
        db.add(MemoryNote(path=new_path + child.path[len(old_path):], content=child.content))
        await db.delete(child)
    return f"Renamed directory {old_path} to {new_path}."


async def execute(db: AsyncSession, command: dict) -> str:
    """Run one memory tool command. Raises MemoryError_ with a message for Claude on bad input."""
    name = command.get("command")
    if name == "view":
        return await view(db, command.get("path", ROOT), command.get("view_range"))
    if name == "create":
        return await create(db, command["path"], command.get("file_text", ""))
    if name == "str_replace":
        return await str_replace(db, command["path"], command["old_str"], command.get("new_str", ""))
    if name == "insert":
        return await insert(db, command["path"], int(command["insert_line"]), command.get("insert_text", ""))
    if name == "delete":
        return await delete_path(db, command["path"])
    if name == "rename":
        return await rename(db, command["old_path"], command["new_path"])
    raise MemoryError_(f"Unknown memory command: {name}")


async def all_notes(db: AsyncSession) -> list[MemoryNote]:
    result = await db.execute(select(MemoryNote).order_by(MemoryNote.path))
    return list(result.scalars().all())
