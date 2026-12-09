"""connector_propose — draft a declarative API connector (see bin/connectors.py) for him to approve.
Harness-only. Nothing is installed until the owner texts `approve connector <name>` (handled by the daemon)."""
import json
import os

import connectors
from tool_api import ToolError, schema

SURFACE = "harness"
MAX_PENDING = 10


def connector_propose(args, ctx):
    spec = args.get("spec")
    try:
        connectors.validate(spec)
        connectors.check_vault(spec)
    except ValueError as exc:
        raise ToolError(str(exc))
    name = spec["name"]
    proposals = ctx.paths.connector_proposals
    pending = os.listdir(proposals) if os.path.isdir(proposals) else []
    if f"{name}.json" not in pending and len(pending) >= MAX_PENDING:
        raise ToolError("too many proposals waiting; ask him to approve or reject some first")
    os.makedirs(proposals, exist_ok=True)
    with open(os.path.join(proposals, f"{name}.json"), "w", encoding="utf-8") as f:
        json.dump(spec, f, indent=2)
    tools = ", ".join(connectors.tool_name(spec, e) for e in spec["endpoints"])
    return (f"Queued connector '{name}' ({tools}). Tell him in one line, and that he can reply "
            f"`show connector {name}` to review or `approve connector {name}` to install it. "
            "It does nothing until he approves, and its login must be enabled for Argus (agent use).")


TOOLS = {
    "connector_propose": (connector_propose, "Propose a connector for an HTTP API he has a saved token/login for "
                          "(check vault_list; use vault_add_login first if none). `spec` is JSON: name, description, "
                          "handle (vault), base_url (https), auth (bearer|basic|header:NAME) and endpoints "
                          "{name: {method, path with {placeholders}, description, params: {p: {type, in: "
                          "path|query|body, required?, description?}}}}. Only describe endpoints the API docs "
                          "document. He must approve it.",
                          schema({"spec": {"type": "object"}}, ["spec"])),
}
