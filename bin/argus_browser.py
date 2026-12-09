#!/usr/bin/env python3
"""
Argus browser driver — its own managed Chromium (persistent profile) + a live view you can open
from your phone to solve CAPTCHAs / log in by hand. Run under the project venv (needs aiohttp):

    .venv/bin/python bin/argus_browser.py <command> '<json args>'     -> prints one JSON object

Commands: status, open, read, click, type, press, login, handoff, stop

Built on the vendored hermes-browser-viewer core (browser/, MIT) for the Chromium lifecycle and the
human-handoff server; the page driving below talks Chrome DevTools Protocol directly.

Safety rules enforced here (not just in the prompt):
  - own browser profile, separate from yours; loopback CDP only
  - `open` only goes to allowed_domains (config browser.allowed_domains)
  - `type` refuses password fields; passwords are only ever filled by `login`, from the vault, in this
    process, and never printed
  - `login` needs user_confirmed=true, only fills on the login's own site, and is audit-logged (no secrets)
"""
import asyncio
import json
import os
import re
import sys
import time
import traceback
from datetime import datetime, timezone
from urllib.parse import urlsplit

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("BROWSER_VIEWER_HOME", os.path.join(ROOT, "data", "browser-viewer"))
sys.path[:0] = [os.path.join(ROOT, "browser"), os.path.join(ROOT, "bin")]

import aiohttp  # noqa: E402
import settings  # noqa: E402
import bv_core  # noqa: E402

AUDIT_LOG = os.path.join(ROOT, "data", "browser-viewer", "audit.log")
TURN_PATH = os.path.join(ROOT, "data", ".turn.json")
TURN_MAX_AGE = 900  # seconds: a "yes" is only good for the run it triggered
MAX_TEXT = 6000
MAX_ELEMENTS = 60
CHALLENGE_JS = r"""(() => {
  const t = (document.title + ' ' + (document.body ? document.body.innerText.slice(0, 3000) : '')).toLowerCase();
  const words = ['just a moment', 'checking your browser', 'verify you are human', 'verifying you are human',
                 'security verification', 'are you a robot', 'captcha', 'unusual traffic', 'press and hold'];
  const frames = [...document.querySelectorAll('iframe')].some(f => /recaptcha|turnstile|hcaptcha|challenges\.cloudflare/i.test(f.src || ''));
  return frames || words.some(w => t.includes(w));
})()"""
READ_JS = r"""(() => {
  const vis = e => { const r = e.getBoundingClientRect(), s = getComputedStyle(e);
    return r.width > 1 && r.height > 1 && s.visibility !== 'hidden' && s.display !== 'none'; };
  document.querySelectorAll('[data-argus-i]').forEach(e => e.removeAttribute('data-argus-i'));
  const els = [], sel = 'a[href],button,input,select,textarea,[role=button],[role=link],[role=tab],[onclick]';
  for (const e of document.querySelectorAll(sel)) {
    if (!vis(e) || els.length >= %(max)d) continue;
    const i = els.length; e.setAttribute('data-argus-i', i);
    const type = (e.getAttribute('type') || '').toLowerCase();
    const label = (e.innerText || e.getAttribute('aria-label') || e.getAttribute('placeholder') || e.getAttribute('title')
                   || e.getAttribute('alt') || e.value || '').toString().trim().replace(/\s+/g, ' ').slice(0, 80);
    els.push({i, tag: e.tagName.toLowerCase(), type: type || undefined, label,
              name: e.getAttribute('name') || undefined, href: e.tagName === 'A' ? (e.getAttribute('href') || '').slice(0, 100) : undefined});
  }
  return {url: location.href, title: document.title,
          text: (document.body ? document.body.innerText : '').replace(/\n{3,}/g, '\n\n').slice(0, %(text)d), elements: els};
})()"""


class BrowserError(Exception):
    pass


def _cfg():
    try:
        path = os.environ.get("ARGUS_CONFIG")
        c = (settings.load_file(path) if path else settings.load()).get("browser", {})
    except (OSError, ValueError):
        c = {}
    if not c.get("enabled"):
        raise BrowserError("the browser is turned off (config browser.enabled)")
    return {"name": c.get("name", "argus"), "cdp_port": int(c.get("cdp_port", 9322)),
            "server_port": int(c.get("server_port", 9381)), "headless": bool(c.get("headless", True)),
            "allow_local": bool(c.get("allow_local", False)),
            "allowed_domains": [d.lower().lstrip(".") for d in c.get("allowed_domains", [])]}


def _host_matches(host, domains):
    host = (host or "").lower()
    return any(host == d or host.endswith("." + d) for d in domains)


def _is_local(host):
    """Loopback, private and link-local targets: the browser must never be talked into probing the Mac's own
    services (vault-gate, the WhatsApp bridge, CDP itself) or the home network."""
    import ipaddress
    host = (host or "").lower().strip("[]")
    if host in ("localhost", "ip6-localhost") or host.endswith((".local", ".localhost", ".internal", ".lan")):
        return True
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_loopback or ip.is_private or ip.is_link_local or ip.is_reserved or ip.is_unspecified
    except ValueError:
        return "." not in host  # bare single-label names resolve to local machines


def audit(event, **fields):
    os.makedirs(os.path.dirname(AUDIT_LOG), exist_ok=True)
    with open(AUDIT_LOG, "a") as f:
        f.write(json.dumps({"t": datetime.now(timezone.utc).isoformat(timespec="seconds"), "event": event, **fields}) + "\n")
    os.chmod(AUDIT_LOG, 0o600)


# --- browser lifecycle ----------------------------------------------------------

def ensure_browser(cfg):
    try:
        info = bv_core.start_instance(cfg["name"], url="about:blank", port=cfg["cdp_port"], headless=cfg["headless"])
    except bv_core.ViewerError as exc:
        raise BrowserError(f"couldn't start the browser: {exc}")
    return info["cdp"]


class Page:
    """One CDP session on the browser's first tab."""

    def __init__(self, cdp):
        self.cdp, self._id, self._session, self._ws = cdp, 0, None, None

    async def __aenter__(self):
        tabs = [t for t in bv_core.cdp_tabs(self.cdp) if t.get("type") == "page" and t.get("webSocketDebuggerUrl")]
        if not tabs:
            raise BrowserError("the browser has no open tab")
        self._session = aiohttp.ClientSession()
        self._ws = await self._session.ws_connect(tabs[0]["webSocketDebuggerUrl"], max_msg_size=0, heartbeat=20)
        await self.send("Page.enable")
        return self

    async def __aexit__(self, *exc):
        await self._ws.close()
        await self._session.close()

    async def send(self, method, **params):
        self._id += 1
        mid = self._id
        await self._ws.send_json({"id": mid, "method": method, "params": params})
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            msg = await asyncio.wait_for(self._ws.receive(), timeout=30)
            if msg.type != aiohttp.WSMsgType.TEXT:
                raise BrowserError("lost the connection to the browser")
            data = json.loads(msg.data)
            if data.get("id") == mid:
                if "error" in data:
                    raise BrowserError(f"{method}: {data['error'].get('message', 'error')}")
                return data.get("result", {})
        raise BrowserError(f"{method} timed out")

    async def js(self, expr):
        r = await self.send("Runtime.evaluate", expression=expr, returnByValue=True, awaitPromise=True)
        if r.get("exceptionDetails"):
            raise BrowserError("page script failed: " + str(r["exceptionDetails"].get("text", ""))[:120])
        return r.get("result", {}).get("value")

    async def settle(self, seconds=20):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            try:
                if await self.js("document.readyState") == "complete":
                    break
            except BrowserError:
                pass
            await asyncio.sleep(0.4)
        await asyncio.sleep(1.2)  # let SPAs render

    async def snapshot(self):
        data = await self.js(READ_JS % {"max": MAX_ELEMENTS, "text": MAX_TEXT})
        data["challenge"] = bool(await self.js(CHALLENGE_JS))
        if data["challenge"]:
            data["hint"] = ("A bot check or CAPTCHA is blocking the page. Don't retry it. Call browser_handoff so he "
                            "can solve it by hand on his phone, then read the page again.")
        return data

    async def element_center(self, index):
        r = await self.js("""(() => { const e = document.querySelector('[data-argus-i="%d"]'); if (!e) return null;
          e.scrollIntoView({block: 'center'}); const r = e.getBoundingClientRect();
          return {x: r.left + r.width / 2, y: r.top + r.height / 2, type: (e.getAttribute('type') || '').toLowerCase(),
                  tag: e.tagName.toLowerCase()}; })()""" % int(index))
        if not r:
            raise BrowserError(f"no element {index}; call browser_read again for fresh numbers")
        return r

    async def click_at(self, x, y):
        for kind in ("mouseMoved", "mousePressed", "mouseReleased"):
            await self.send("Input.dispatchMouseEvent", type=kind, x=x, y=y, button="left", clickCount=1)

    async def focus_and_clear(self, selector_js):
        ok = await self.js("""(() => { const e = %s; if (!e) return false; e.focus(); if (e.select) e.select(); return true; })()"""
                           % selector_js)
        if not ok:
            raise BrowserError("couldn't focus that field")

    async def insert(self, text):
        await self.send("Input.insertText", text=text)

    async def press(self, key):
        keys = {"Enter": (13, "\r"), "Tab": (9, "\t"), "Escape": (27, ""), "ArrowDown": (40, ""), "ArrowUp": (38, ""),
                "Backspace": (8, "")}
        if key not in keys:
            raise BrowserError(f"key must be one of {', '.join(keys)}")
        code, text = keys[key]
        await self.send("Input.dispatchKeyEvent", type="keyDown", key=key, windowsVirtualKeyCode=code, text=text)
        await self.send("Input.dispatchKeyEvent", type="keyUp", key=key, windowsVirtualKeyCode=code)


# --- commands ---------------------------------------------------------------------

async def cmd_open(cfg, a):
    url = str(a.get("url", ""))
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise BrowserError("url must start with http:// or https://")
    if _is_local(parts.hostname) and not cfg["allow_local"]:
        raise BrowserError("local and private-network addresses are blocked")
    if cfg["allowed_domains"] and not _host_matches(parts.hostname, cfg["allowed_domains"]):
        raise BrowserError(f"{parts.hostname} isn't an allowed site. Allowed: {', '.join(cfg['allowed_domains'])}. "
                           "He can add it to browser.allowed_domains in config/config.json.")
    cdp = ensure_browser(cfg)
    async with Page(cdp) as p:
        await p.send("Page.navigate", url=url)
        await p.settle()
        return await p.snapshot()


async def cmd_read(cfg, a):
    async with Page(ensure_browser(cfg)) as p:
        return await p.snapshot()


async def cmd_click(cfg, a):
    async with Page(ensure_browser(cfg)) as p:
        c = await p.element_center(a.get("index"))
        await p.click_at(c["x"], c["y"])
        await p.settle(8)
        return await p.snapshot()


async def cmd_type(cfg, a):
    text = str(a.get("text", ""))
    async with Page(ensure_browser(cfg)) as p:
        c = await p.element_center(a.get("index"))
        if c["type"] == "password":
            raise BrowserError("won't type into a password field. Use browser_login (it fills from the vault).")
        await p.focus_and_clear('document.querySelector(\'[data-argus-i="%d"]\')' % int(a["index"]))
        await p.insert(text)
        if a.get("submit"):
            await p.press("Enter")
            await p.settle(8)
        return await p.snapshot()


async def cmd_press(cfg, a):
    async with Page(ensure_browser(cfg)) as p:
        await p.press(str(a.get("key", "")))
        await p.settle(8)
        return await p.snapshot()


FIND_FIELDS_JS = r"""(() => {
  const vis = e => { const r = e.getBoundingClientRect(), s = getComputedStyle(e);
    return r.width > 1 && r.height > 1 && s.visibility !== 'hidden' && s.display !== 'none' && !e.disabled; };
  document.querySelectorAll('[data-argus-f]').forEach(e => e.removeAttribute('data-argus-f'));
  const inputs = [...document.querySelectorAll('input')].filter(vis);
  const pw = inputs.find(e => e.type === 'password');
  const userish = e => ['text', 'email', 'tel', ''].includes((e.getAttribute('type') || '').toLowerCase());
  const score = e => { const s = ((e.name || '') + ' ' + (e.id || '') + ' ' + (e.autocomplete || '') + ' ' +
                                  (e.getAttribute('aria-label') || '') + ' ' + (e.placeholder || '')).toLowerCase();
    return (/user|email|login|account|session_key|identifier/.test(s) ? 2 : 0) + (e.type === 'email' ? 1 : 0); };
  const cands = inputs.filter(userish).sort((a, b) => score(b) - score(a));
  const user = cands.length && (score(cands[0]) > 0 || pw) ? cands[0] : null;
  if (user) user.setAttribute('data-argus-f', 'user');
  if (pw) pw.setAttribute('data-argus-f', 'pass');
  return {host: location.hostname, user: !!user, pass: !!pw};
})()"""


_LOGIN_ASK = re.compile(r"\b(log ?in|sign ?in|log me in|sign me in|login)\b", re.I)
_YES = re.compile(r"^\s*(yes|yeah|yep|yup|ok|okay|sure|y|confirm(ed)?|go ahead|do it|go for it|please do)"
                  r"([\s,.!]+(yes|please|go ahead|do it|thanks|thank you|sure|ok|okay|log in|sign in|login))*[\s.!]*$", re.I)


def login_authorised():
    """Code-level confirmation: the run must have been triggered by HIS message, and that message must either
    ask to log in/sign in or be a plain yes (answering Argus's question). A scheduled run, or text injected
    through a web page, can't satisfy this, because the model can't write the turn file."""
    try:
        turn = json.load(open(TURN_PATH))
    except (OSError, ValueError):
        return False, "no record of what you asked; ask him to message you again"
    if turn.get("source") != "user":
        return False, "scheduled runs can't log in; ask him in chat first"
    if time.time() - float(turn.get("t", 0)) > TURN_MAX_AGE:
        return False, "that request is stale; ask him again"
    text = str(turn.get("text", ""))
    if _LOGIN_ASK.search(text) or _YES.search(text):
        return True, ""
    return False, ("he hasn't asked you to log in. Ask 'OK to log in to <site> now?' and call this again only "
                   "after he replies yes")


async def cmd_login(cfg, a):
    import argus_vault
    handle = str(a.get("handle", ""))
    if a.get("user_confirmed") is not True:
        raise BrowserError("ask him first, and only call this after he says yes (set user_confirmed=true)")
    allowed, why = login_authorised()
    if not allowed:
        audit("login_refused", handle=str(a.get("handle", "")), reason=why[:60])
        raise BrowserError(why)
    try:
        meta = argus_vault.get_item(handle)
        if not meta.get("agent_use"):
            raise BrowserError(f"{handle} isn't enabled for Argus")
        identifier, secret = argus_vault.get_credentials(handle)
    except argus_vault.VaultError as exc:
        raise BrowserError(str(exc))
    site_host = (urlsplit(meta["origin"]).hostname or "").lower()
    async with Page(ensure_browser(cfg)) as p:
        found = await p.js(FIND_FIELDS_JS)
        page_host = (found["host"] or "").lower()
        site_root = site_host[4:] if site_host.startswith("www.") else site_host
        if not (page_host == site_root or page_host.endswith("." + site_root)):
            audit("login_refused", handle=handle, page=page_host, reason="wrong site")
            raise BrowserError(f"this page is {page_host}, but that login is for {site_host}. Open the right page first.")
        if not found["user"] and not found["pass"]:
            raise BrowserError("no login fields on this page. Open the sign-in page first.")
        filled = {"username": False, "password": False}
        if found["user"] and identifier:
            await p.focus_and_clear("document.querySelector('[data-argus-f=\"user\"]')")
            await p.insert(identifier)
            filled["username"] = bool(await p.js("(document.querySelector('[data-argus-f=\"user\"]').value||'').length>0"))
        if found["pass"]:
            await p.focus_and_clear("document.querySelector('[data-argus-f=\"pass\"]')")
            await p.insert(secret)
            filled["password"] = bool(await p.js("(document.querySelector('[data-argus-f=\"pass\"]').value||'').length>0"))
        audit("login_filled", handle=handle, host=page_host, filled=filled, submit=bool(a.get("submit")))
        if a.get("submit") and (filled["password"] or filled["username"]):
            await p.press("Enter")
            await p.settle(12)
        snap = await p.snapshot()
        snap["filled"] = filled
        if filled["username"] and not found["pass"]:
            snap["next"] = "Username filled; click Next/Continue, then call browser_login again for the password."
        return snap


async def cmd_handoff(cfg, a):
    cdp = ensure_browser(cfg)
    try:
        if not bv_core.tls_settings():
            bv_core.set_tls("tailscale")
        bv_core.start_server(port=cfg["server_port"])
        links = bv_core.links(cfg["name"])
    except bv_core.ViewerError as exc:
        raise BrowserError(f"couldn't start the live view: {exc}")
    https = [u for u in links if u.startswith("https://")]
    audit("handoff_link_created")
    return {"link": (https or links)[0], "expires": "10 minutes, works once",
            "note": "The owner opens this on their phone (Tailscale on), sees the browser, solves the check or logs in by hand, "
                    "then tells you. Then call browser_read."}


async def cmd_status(cfg, a):
    return {"browser": [i for i in bv_core.list_instances() if i.get("name") == cfg["name"]],
            "server": bv_core.server_info(), "allowed_domains": cfg["allowed_domains"]}


async def cmd_stop(cfg, a):
    out = {"browser": bv_core.stop_instance(cfg["name"])}
    if a.get("server"):
        out["server"] = bv_core.stop_server()
    return out


COMMANDS = {"status": cmd_status, "open": cmd_open, "read": cmd_read, "click": cmd_click, "type": cmd_type,
            "press": cmd_press, "login": cmd_login, "handoff": cmd_handoff, "stop": cmd_stop}


def main(argv):
    if len(argv) < 2 or argv[1] not in COMMANDS:
        print(json.dumps({"ok": False, "error": f"usage: argus_browser.py <{'|'.join(COMMANDS)}> '<json args>'"}))
        return 2
    try:
        args = json.loads(argv[2]) if len(argv) > 2 else {}
        result = asyncio.run(COMMANDS[argv[1]](_cfg(), args))
        print(json.dumps({"ok": True, **result}, default=str))
        return 0
    except BrowserError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 1
    except Exception as exc:  # never leak internals or secrets in a traceback to the caller
        traceback.print_exc(file=sys.stderr)
        print(json.dumps({"ok": False, "error": f"internal error: {type(exc).__name__}"}))
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
