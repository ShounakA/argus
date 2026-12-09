#!/usr/bin/env python3
"""
Manage A2A peers (owner-only; run in Terminal). Peers live in config/config.json under "a2a.peers".

  a2a_admin.py add-peer NAME [--url URL --vault-handle HANDLE]
      Creates a token the peer must send as `Authorization: Bearer <token>`. It is printed ONCE; only its SHA-256
      hash is stored. --url/--vault-handle are only needed if Argus should also message that agent (the vault login
      holding the token the OTHER agent gave you; its site must match --url).
  a2a_admin.py list
  a2a_admin.py remove-peer NAME
  a2a_admin.py rotate NAME             new inbound token for an existing peer
"""
import argparse
import hashlib
import os
import re
import secrets
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import argus_common as common  # noqa: E402
import settings  # noqa: E402

NAME_RE = re.compile(r"\A[a-z0-9][a-z0-9_-]{1,31}\Z")


def _cfg():
    cfg = settings.load()
    return cfg, cfg.setdefault("a2a", {}).setdefault("peers", {})


def _token():
    tok = secrets.token_urlsafe(32)
    return tok, hashlib.sha256(tok.encode()).hexdigest()


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add-peer")
    a.add_argument("name")
    a.add_argument("--url")
    a.add_argument("--vault-handle")
    a.add_argument("--trusted", action="store_true", help="one of your own agents: shares your conversation, gets more tools")
    t = sub.add_parser("set-trust", help="make a peer trusted (one of your own agents) or untrusted")
    t.add_argument("name")
    t.add_argument("trust", choices=["trusted", "untrusted"])
    sub.add_parser("list")
    sub.add_parser("remove-peer").add_argument("name")
    sub.add_parser("rotate").add_argument("name")
    args = ap.parse_args(argv)
    cfg, peers = _cfg()

    if args.cmd == "list":
        for n, p in sorted(peers.items()):
            print(f"{n:<20} {p.get('trust', 'untrusted'):<10} url={p.get('url') or '-':<40} vault={p.get('vault_handle') or '-'}")
        return 0
    if args.cmd == "set-trust":
        if args.name not in peers:
            sys.exit(f"no such peer: {args.name}")
        peers[args.name]["trust"] = args.trust
        common.save_json(settings.config_path(), cfg)
        print(f"{args.name} is now {args.trust}")
        return 0
    if args.cmd == "add-peer":
        if not NAME_RE.match(args.name):
            sys.exit("name must be 2-32 chars: lowercase letters, digits, '-' or '_'")
        if args.name in peers:
            sys.exit(f"{args.name} already exists (use rotate for a new token)")
        tok, digest = _token()
        peers[args.name] = {"token_sha256": digest, "trust": "trusted" if args.trusted else "untrusted"}
        if args.url:
            peers[args.name]["url"] = args.url
        if args.vault_handle:
            peers[args.name]["vault_handle"] = args.vault_handle
    elif args.cmd == "rotate":
        if args.name not in peers:
            sys.exit(f"no such peer: {args.name}")
        tok, peers[args.name]["token_sha256"] = _token()
    else:  # remove-peer
        if peers.pop(args.name, None) is None:
            sys.exit(f"no such peer: {args.name}")
        common.save_json(settings.config_path(), cfg)
        print(f"removed {args.name}")
        return 0
    common.save_json(settings.config_path(), cfg)
    print(f"Token for {args.name} (shown once; give it to that agent, never paste it in chat):\n\n  {tok}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
