# Security policy

Gus gives a language model tools on your own computer, so security reports matter. Thank you for taking the time.

## Reporting a vulnerability

**Please don't open a public issue for security problems.**

Use GitHub's private reporting: go to the repo's **Security** tab and choose **Report a vulnerability**. Include what
you found, how to reproduce it, and what an attacker could do. I'll acknowledge it as soon as I can and keep you
updated. This is a spare-time project, so please allow some days.

## What's in scope

- Ways for a text, web page, email or message from another agent to make the model escape its limits (read secrets,
  write protected paths, run code outside the sandbox, send messages to someone other than the owner).
- Sandbox escapes in the shell tool (macOS Seatbelt, Linux bubblewrap).
- Credential leaks: secrets reaching the model, logs, or the repo.
- Authentication problems in the A2A listener or the browser hand-off.
- Anything that lets a non-owner get a reply or trigger a turn.

## Known soft spots

These are documented in the README's "Security model" section (for example, poisoned notes being read back later,
and an empty `browser.allowed_domains` allowing any public site). Reports that go beyond them are very welcome.

## Supported versions

Only the latest commit on `main` is supported.

## Using Gus safely

- Treat `whatsapp/auth/` and `config/gus.env` like passwords. They are gitignored; keep them that way.
- Use a spare WhatsApp number, or the "Message yourself" chat. Gus links as an unofficial WhatsApp Web device, and
  WhatsApp may restrict accounts that use unofficial clients.
- Keep `owner` in `config/config.json` limited to your own numbers.
