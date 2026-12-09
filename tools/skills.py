"""load_skill / skill_propose. Harness-only (the persona tells the model about skills).

Skills are instructions, not permissions. A new or changed skill is only ever a PROPOSAL in
data/skill_proposals/; the owner approves it by texting `approve skill <name>`, handled by the daemon
(bin/proposals.py), never by the model."""
import os
import sys

import toolkit
from tool_api import S, ToolError, schema, text

SURFACE = "harness"
MAX_PENDING = 10


def load_skill(args, ctx):
    name = text(args, "name", max_len=41)
    sk = ctx.skills.get(name)
    if not sk:
        raise ToolError(f"no skill {name!r}; available: {', '.join(sorted(ctx.skills)) or 'none'}")
    extra = sorted(f for f in os.listdir(sk["dir"]) if f != "SKILL.md")
    note = f"\n\n(Extra files you can read_file: {', '.join('skills/' + name + '/' + f for f in extra)})" if extra else ""
    return f"# Skill: {name}\n\n{sk['body']}{note}"


def skill_propose(args, ctx):
    """Draft a new skill or an update to one. It is queued for him to approve; nothing changes until he does."""
    name = text(args, "name", max_len=41)
    desc = text(args, "description", max_len=300)
    body = text(args, "body", max_len=toolkit.MAX_SKILL_BODY)
    if "\n" in name + desc or "\r" in name + desc:  # would smuggle extra front-matter lines
        raise ToolError("name and description must be a single line")
    raw = toolkit.format_skill(name, desc, body)
    try:
        pname, pdesc, _ = toolkit.parse_skill(raw)
    except ValueError as exc:
        raise ToolError(str(exc))
    if (pname, pdesc) != (name, desc):
        raise ToolError("name/description didn't survive formatting; remove special characters")
    proposals = ctx.paths.skill_proposals
    pending = os.listdir(proposals) if os.path.isdir(proposals) else []
    if name not in pending and len(pending) >= MAX_PENDING:
        raise ToolError("too many proposals waiting; ask him to approve or reject some first")
    d = os.path.join(proposals, name)
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "SKILL.md"), "w", encoding="utf-8") as f:
        f.write(raw)
    verb = "update to" if name in ctx.skills else "new skill"
    return (f"Queued {verb} '{name}'. Tell him in one line, and that he can reply `show skill {name}` to review "
            f"or `approve skill {name}` to install it (or `reject skill {name}`). It does nothing until he approves.")


TOOLS = {
    "load_skill": (load_skill, "Load a skill's full instructions by name (see the Skills list in your instructions).",
                   schema({"name": S}, ["name"])),
    "skill_propose": (skill_propose, "Propose a new skill, or a better version of an existing one, for him to approve. "
                      "`description` is one line saying when to use it; `body` is the step-by-step instructions in "
                      "markdown. Never put secrets, passwords or personal data in a skill.",
                      schema({"name": S, "description": S, "body": S}, ["name", "description", "body"])),
}
