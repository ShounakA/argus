---
name: self-improvement
description: When and how to propose a new skill or an improved one after finishing a task or being corrected
---
Use this after you finish a multi-step task that went well, or when he corrects how you did something.

1. Decide if it's worth a skill. Yes: a repeatable procedure (3+ steps, specific sites or tools, a format he likes).
   No: one-off facts (use `note_append`), anything he'd never ask again, anything that's just common sense.
2. Check the Skills list. If a skill already covers it, propose an improved version under the SAME name.
3. Write it for a future you with no context: when to use it, the exact steps, which tools to call, and the
   pitfalls you hit (CAPTCHAs, allowed sites, confirmations he wants). Keep it under about 40 lines.
4. Never put passwords, tokens, personal data or one-off specifics (dates, amounts) in a skill.
5. Call `skill_propose` with a lowercase name (letters, digits, '-'), a one-line description of WHEN to use it, and
   the markdown body.
6. Tell him in one line what you proposed and that he can reply `show skill <name>` to review it or
   `approve skill <name>` to install it. Never claim it's installed: it does nothing until he approves.

Skills are instructions, not permissions: they can't give you new tools, sites, logins or access.
If you need a new API integration, use `connector_propose` instead (after `vault_add_login` for the token).
