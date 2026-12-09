"""vault_list / vault_add_login / vault_request — saved logins the model uses without ever seeing the secret."""
from urllib.parse import urlsplit

import argus_vault
import vault_gate
from tool_api import S, ToolError, schema, text


def vault_list(args, ctx):
    out = []
    for it in argus_vault.list_items():
        row = {k: it[k] for k in ("handle", "label", "origin", "identifier", "agent_use")}
        row["status"] = vault_gate.status(it) if it.get("source") == "bws" else "saved"
        out.append(row)
    return out


def vault_add_login(args, ctx):
    """Ask vault-gate for a one-time link where he saves the login. The values are typed on the form
    and written straight to Bitwarden; they never pass through chat or through the model."""
    site = text(args, "site", max_len=200)
    label = text(args, "label", required=False, max_len=40) or ""
    kind = args.get("kind") or "login"
    if kind not in ("login", "token"):
        raise ToolError("'kind' must be login (username+password) or token (single API token)")
    origin = argus_vault.normalize_origin(site)
    host = urlsplit(origin).hostname
    if urlsplit(origin).scheme != "https" and host not in ("localhost", "127.0.0.1"):
        raise ToolError("only https sites can be saved")
    items = argus_vault.list_items()
    for it in items:
        if it["origin"] != origin or it.get("kind", "login") != kind:
            continue
        saved = vault_gate.status(it) != "pending" if it.get("source") == "bws" else True
        if saved:
            return {"status": "already_saved", "handle": it["handle"]}
    taken = {i.get("service") for i in items if i.get("service")}
    service = vault_gate.service_name(host, taken)
    base = vault_gate.service_name(host)  # e.g. LINKEDIN: look for a login saved earlier under that name
    reuse = vault_gate.find_existing(kind, base) if base not in taken else None
    if reuse:
        handle = argus_vault.add_gate_item(label or host, origin, kind, reuse, base)
        return {"status": "already_saved", "handle": handle,
                "note": "Found a login he saved earlier in Bitwarden; no link needed."}
    req = vault_gate.request(kind, service)
    handle = argus_vault.add_gate_item(label or host, origin, kind, req["secret_ids"], service)
    return {"status": "link_created", "handle": handle, "url": req["url"], "expires_in_minutes": 30,
            "note": "Send him this link (works once). He enters it on the page; you never see it. "
                    "Then he can ask again and you'll use it."}


def vault_request(args, ctx):
    headers = args.get("headers") or []
    if not isinstance(headers, list) or not all(isinstance(h, str) for h in headers):
        raise ToolError("'headers' must be a list of 'Name: value' strings")
    status, body = argus_vault.request(text(args, "handle"), text(args, "url"),
                                       args.get("method") or "GET", headers, args.get("data"),
                                       args.get("auth") or "basic")
    return argus_vault.render(status, body)


TOOLS = {
    "vault_list": (vault_list, "List saved logins (handle, label, site, username). Never returns passwords.",
                   schema({})),
    "vault_add_login": (vault_add_login, "No saved login for a site? Get a one-time secure link (vault-gate) for him to open "
                        "on his phone and save one: kind=login for username+password, kind=token for a single API "
                        "token. Values go straight to Bitwarden, never through chat or you. Send him the link. "
                        "Never ask him to type a password in chat.",
                        schema({"site": S, "label": S, "kind": {"type": "string", "enum": ["login", "token"]}},
                               ["site"])),
    "vault_request": (vault_request, "HTTP request authenticated with a saved login, restricted to that login's own "
                      "site. The credential is added by the vault; you never see it.",
                      schema({"handle": S, "url": S,
                              "method": {"type": "string", "enum": ["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"]},
                              "headers": {"type": "array", "items": S}, "data": S,
                              "auth": {"type": "string", "description": "basic (default), bearer, or header:NAME"}},
                             ["handle", "url"])),
}
