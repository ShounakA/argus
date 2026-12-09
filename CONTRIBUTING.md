# Contributing to Gus

Thanks for taking a look. Gus is small enough to read in an afternoon, and most contributions are a single file.

## Quick start

```
git clone https://github.com/ShounakA/gus-assistant.git gus && cd gus
python3 -I tests/run_all.py        # no keys, no network, no daemon needed
```

The tests write only to temp directories, so they are safe to run any time. They must pass before you open a PR.
`./install.sh --check` tells you whether your machine has the prerequisites.

## Easy ways to help

- **Try the install** on your OS and tell us where it hurt. Real WSL2 and real systemd installs are the least tested
  paths. Open an issue using the "Install problem" template.
- **Write a tool.** Drop a file in `tools/` that exports `TOOLS = {name: (fn, description, schema)}`.
  `tools/clock.py` is the smallest example, and the README's Development section lists the rules.
- **Write a connector.** `connectors/<name>.json` describes an HTTP API and becomes tools, with no Python needed.
- **Write a skill.** `skills/<name>/SKILL.md` is a reusable how-to Gus can load on demand.
- **Add a channel** (Telegram, Signal, Discord, SMS): subclass `Channel` in `bin/channels.py`.
- **Add a secrets backend** (1Password, pass, Vault): see `bin/gus_vault.py`.
- **Improve the docs.** If something confused you, it will confuse the next person too.

Issues labelled `good first issue` are picked to be small and self-contained.

## Ground rules

- **Security first.** Gus runs a model with tools on your machine. Anything that widens what the model can reach (new
  protected-path exceptions, new network access, anything touching secrets) needs a clear reason in the PR
  description. Protected paths live in `bin/policy.py` only.
- **Secrets never reach the model.** Don't log, print or return credentials from a tool.
- **Outside text is data.** Anything from the web, mail or other agents must be treated as untrusted.
- **Keep it dependency-light.** Python code uses the standard library where it can. Justify new dependencies.
- **Tests.** New behaviour gets a test in `tests/`. If you change a tool, regenerate `tests/golden_tools.json` on
  purpose and say so in the PR.
- **Personal data.** Never commit `config/config.json`, `config/gus.env`, `data/`, `logs/` or `whatsapp/auth/`. They
  are gitignored. Please check your diff for phone numbers, tokens and email addresses.

## Pull requests

1. Open an issue first for anything big, so we agree on the shape before you spend time.
2. Keep PRs focused: one change, with tests and docs.
3. Fill in the PR template. A short description of what and why is enough.
4. Be patient. This is maintained by one person in their spare time.

By contributing you agree that your work is released under the [MIT license](LICENSE).

Please follow the [Code of Conduct](CODE_OF_CONDUCT.md). For vulnerabilities, see [SECURITY.md](SECURITY.md) and
don't open a public issue.
