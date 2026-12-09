"""read_file / write_file / edit_file — project files only, behind the path guards in tool_api.
Harness-only: in claude_cli mode Claude Code has its own Read/Write/Edit."""
import os

from argus_common import clip
from policy import check_read, check_write
from tool_api import S, ToolError, schema

SURFACE = "harness"


def read_file(args, ctx):
    rp = check_read(args.get("path"), ctx)
    if os.path.isdir(rp):
        return "\n".join(sorted(os.listdir(rp)))
    if not os.path.exists(rp):
        raise ToolError("no such file")
    start = max(int(args.get("offset") or 1), 1)
    limit = min(max(int(args.get("limit") or 2000), 1), 2000)
    try:
        with open(rp, encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
    except OSError as exc:
        raise ToolError(str(exc))
    chunk = lines[start - 1:start - 1 + limit]
    return clip("".join(f"{start + i}: {ln}" for i, ln in enumerate(chunk))) or "(empty)"


def write_file(args, ctx):
    rp = check_write(args.get("path"), ctx)
    content = args.get("content")
    if not isinstance(content, str):
        raise ToolError("'content' must be a string")
    os.makedirs(os.path.dirname(rp), exist_ok=True)
    with open(rp, "w", encoding="utf-8") as f:
        f.write(content)
    return f"wrote {len(content)} characters to {_rel(rp, ctx)}"


def _rel(rp, ctx):
    return os.path.relpath(rp, ctx.paths.root)


def edit_file(args, ctx):
    rp = check_write(args.get("path"), ctx)
    old, new = args.get("old_string"), args.get("new_string")
    if not isinstance(old, str) or not isinstance(new, str) or old == "":
        raise ToolError("'old_string' (non-empty) and 'new_string' are required")
    if not os.path.isfile(rp):
        raise ToolError("no such file")
    with open(rp, encoding="utf-8") as f:
        t = f.read()
    n = t.count(old)
    if n == 0:
        raise ToolError("old_string not found")
    if n > 1 and not args.get("replace_all"):
        raise ToolError(f"old_string matches {n} places; add context or set replace_all")
    with open(rp, "w", encoding="utf-8") as f:
        f.write(t.replace(old, new))
    return f"edited {_rel(rp, ctx)} ({n} replacement{'s' if n > 1 else ''})"


TOOLS = {
    "read_file": (read_file, "Read a text file in the project (or list a directory). Lines are numbered.",
                  schema({"path": S, "offset": {"type": "integer"}, "limit": {"type": "integer"}}, ["path"])),
    "write_file": (write_file, "Create or overwrite a file inside the project. Scratch work goes under data/.",
                   schema({"path": S, "content": S}, ["path", "content"])),
    "edit_file": (edit_file, "Replace exact text in a project file. old_string must match exactly once unless "
                  "replace_all is true.", schema({"path": S, "old_string": S, "new_string": S,
                                                  "replace_all": {"type": "boolean"}}, ["path", "old_string", "new_string"])),
}
