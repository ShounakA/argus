"""
Owner-only commands for approving what Argus proposes. Called by the daemon on the owner's own incoming text,
BEFORE any model sees it, so the model can neither approve its own proposals nor be talked into it by page text:

    approve|reject|show skill <name>
    approve|reject|show connector <name>
    proposals                      (list what is waiting)

Returns the reply text for a recognised command, else None (the message goes to the model as usual).
"""
import difflib
import json
import os
import re
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import connectors  # noqa: E402
import toolkit  # noqa: E402
import tool_api  # noqa: E402

CMD = re.compile(r"\A\s*(approve|reject|show)\s+(skill|connector)\s+([a-z0-9][a-z0-9_-]{1,40})\s*[.!]?\s*\Z", re.I)
LIST = re.compile(r"\A\s*(proposals|pending proposals|list proposals)\s*[.!?]?\s*\Z", re.I)


def _pending(paths):
    sp, cp = paths.skill_proposals, paths.connector_proposals
    skills = sorted(os.listdir(sp)) if os.path.isdir(sp) else []
    conns = sorted(f[:-5] for f in os.listdir(cp) if f.endswith(".json")) if os.path.isdir(cp) else []
    return skills, conns


def _skill(action, name, paths):
    pdir = os.path.join(paths.skill_proposals, name)
    ppath = os.path.join(pdir, "SKILL.md")
    if not os.path.isfile(ppath):
        return f"No pending skill '{name}'."
    raw = open(ppath, encoding="utf-8").read()
    live = os.path.join(paths.skills, name, "SKILL.md")
    if action == "reject":
        shutil.rmtree(pdir, ignore_errors=True)
        return f"Rejected skill '{name}'."
    try:
        pname, desc, body = toolkit.parse_skill(raw)      # re-validate: the file is only a proposal until now
        if pname != name:
            raise ValueError("name doesn't match")
    except ValueError as exc:
        return f"Skill '{name}' is invalid ({exc}); not installed."
    if action == "show":
        if os.path.isfile(live):
            diff = "".join(difflib.unified_diff(open(live, encoding="utf-8").read().splitlines(True),
                                                raw.splitlines(True), "current", "proposed"))
            return f"Update to skill '{name}':\n{diff[:1500] or '(no changes)'}"
        return f"New skill '{name}': {desc}\n\n{body[:1200]}{'...' if len(body) > 1200 else ''}"
    os.makedirs(os.path.dirname(live), exist_ok=True)
    if os.path.isfile(live):
        shutil.copy2(live, live + ".prev")
    with open(live, "w", encoding="utf-8") as f:
        f.write(raw)
    shutil.rmtree(pdir, ignore_errors=True)
    return f"Installed skill '{name}'. It's available on my next message."


def _connector(action, name, paths):
    ppath = os.path.join(paths.connector_proposals, f"{name}.json")
    if not os.path.isfile(ppath):
        return f"No pending connector '{name}'."
    if action == "reject":
        os.remove(ppath)
        return f"Rejected connector '{name}'."
    try:
        spec = connectors.validate(json.load(open(ppath, encoding="utf-8")))
        if spec["name"] != name:
            raise ValueError("name doesn't match")
        if action == "approve":
            connectors.check_vault(spec)
    except (ValueError, OSError) as exc:
        return f"Connector '{name}' is invalid ({exc}); not installed."
    if action == "show":
        eps = "\n".join(f"- {e}: {ep['method']} {ep['path']}" for e, ep in spec["endpoints"].items())
        return f"Connector '{name}' ({spec['description']})\n{spec['base_url']} via login {spec['handle']}, auth {spec.get('auth', 'bearer')}\n{eps}"
    os.makedirs(paths.connectors, exist_ok=True)
    live = os.path.join(paths.connectors, f"{name}.json")
    if os.path.isfile(live):
        shutil.copy2(live, live + ".prev")
    with open(live, "w", encoding="utf-8") as f:
        json.dump(spec, f, indent=2)
    os.remove(ppath)
    return (f"Installed connector '{name}' ({len(spec['endpoints'])} tools). Available on my next message. "
            f"Note: the login must be enabled for Argus (agent use) in Terminal.")


def handle_command(text, paths=None):
    paths = paths or tool_api.PATHS
    if not isinstance(text, str):
        return None
    if LIST.match(text):
        skills, conns = _pending(paths)
        if not (skills or conns):
            return "Nothing waiting for approval."
        return ("Waiting for approval:\n" + "\n".join([f"- skill {s}" for s in skills] + [f"- connector {c}" for c in conns]))
    m = CMD.match(text)
    if not m:
        return None
    action, kind, name = m.group(1).lower(), m.group(2).lower(), m.group(3).lower()
    try:
        return _skill(action, name, paths) if kind == "skill" else _connector(action, name, paths)
    except Exception as exc:  # never let a command crash the daemon loop
        return f"Couldn't {action} {kind} '{name}': {exc}"
