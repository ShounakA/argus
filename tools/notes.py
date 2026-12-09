"""note_append / note_read — durable preferences and context."""
import os

import argus_common as common
from tool_api import S, now, schema, text


def note_append(args, ctx):
    t = text(args, "text", max_len=1000)
    with common.file_lock(ctx.paths.root):
        os.makedirs(ctx.paths.data, exist_ok=True)
        with open(ctx.paths.notes, "a") as f:
            f.write(f"- {now().strftime('%Y-%m-%d')}: {t}\n")
    return {"saved": True}


def note_read(args, ctx):
    return open(ctx.paths.notes).read() if os.path.exists(ctx.paths.notes) else ""


TOOLS = {
    "note_append": (note_append, "Remember a durable fact/preference (appends a dated line to notes).",
                    schema({"text": S}, ["text"])),
    "note_read": (note_read, "Read the saved notes.", schema({})),
}
