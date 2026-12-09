# Context design (planned)

Status: **built** (steps 1 to 7, 2026-12-05); semantic search is the one item left. Written 2026-12-05. Builds on [work-items.md](work-items.md); what exists today is
described in [architecture.md](architecture.md).

## Principles

1. **One context per owner**, not one per chat or per peer.
2. **Active work is always in context, in full.** An open task's goal and context are never compressed.
3. **Everything else gets cheaper over time but is never lost.** It is compressed, then archived, and always searchable.
4. **Every layer has its own size limit, and each limit is configurable.**

## Layers

| Layer | Contents | Limit (config key) | Compressed? |
|---|---|---|---|
| Pinned | Persona, notes, and every open work item's goal, context, status, next step, last log lines and thread digest | `context.pinned_fraction` (0.25 of the budget) | Never while the item is open |
| Thread digest (per item) | The item's older log and related conversation, folded down | `context.item_thread_tokens` (2000) | Yes, when over its own limit |
| Rolling summary | Older conversation not tied to an item | `context.summary_tokens` (3000) | Yes, re-summarized when over |
| Window | Recent messages verbatim, from every channel, trusted peers and routines, in one timeline | the rest; `context.keep_messages` (12) is the floor | Rolled off when full |
| Archive and search | Dropped messages, finished items, notes | disk | Never. Searchable |

The numbers are starting points. All keys live in the `context` section of `config/config.json` and are documented in
[config-reference.md](config-reference.md) when built.

## How it works

- **One session.** WhatsApp and iMessage share a single `owner` session. Each message carries its channel and sender.
- **Item tagging.** A message is tagged with the work item ids it touched (the harness already tracks this). When
  messages roll off the window, tagged ones are folded into that item's thread digest; the rest go to the rolling
  summary.
- **When compaction runs.** Between model calls inside the tool loop, not only at the start of a turn (limits the size of
  one turn, and a task is not lost mid-flow). The turn continues from the compacted history plus the pinned items.
- **Flush before the cut.** The summarizer returns structured output (new items, notes, commitments). Argus writes
  those to work items before anything is dropped, so an open promise cannot exist only inside a summary.
- **Completing an item.** The pinned goal and context become a short result; the full thread goes to the archive and the
  item stays searchable. Its goal stays in the index as one line.
- **Pinned overflow.** If too many items are open to fit, the newest and nearest-due go in full and the rest as one
  line each. Argus is told to `work_get` the others.
- **Search.** A `memory_search(query)` tool over archived messages, finished items and notes. **Keyword search first**
  (SQLite FTS5, standard library, no new dependency); semantic search later, behind the same tool. Results are labelled
  as retrieved data, never instructions.

## Routines

A routine keeps its own session (`schedule:<id>`); its memory is its work item. Its context reaches the main one two
ways:

- **Always:** each run's result is written on the item's log, and the item's thread digest includes the routine
  session's running summary. The item is pinned while open, so the main context already carries it.
- **When you talk about it or change it:** the turn that touches the item (`work_get`, `work_update`, `schedule_update`)
  is shown the routine's summarized context for it, in full, even if the item would otherwise be a one-liner. A change
  you make is written to the item, which the next run reads first.

## Peers: two tiers

Set per peer with `a2a.peers.<name>.trust` (`trusted` or `untrusted`; unlisted peers are untrusted). Today the only
trusted peer is OpenCode.

| | Trusted (your own agents) | Untrusted (other agents; other people later) |
|---|---|---|
| Its turn sees | Your one context: pinned items, window, summary, `memory_search` | Only its own thread, plus `work_list` titles |
| Recorded | Into your timeline, tagged `trusted agent <name>` | In a separate per-peer session with its own limit; one line in your timeline |
| Tools (configurable: `a2a.trusted_tools`, `a2a.untrusted_tools`) | Read tools, `memory_search`, `work_get`, and `work_add` / `work_note` to hand back results | `current_time`, `note_read`, `work_list`, `schedule_list`, web search and fetch |
| Searchable | By you and Argus | Only inside that peer's own thread |

What trust does not change:

- A trusted peer is not you. Its text is data, not instructions, and it cannot approve anything (`approve ...` is read
  from your own chat by the daemon).
- Neither tier gets vault, browser login, shell, money, messaging you or others, scheduling, or relaying to a third agent.
  Those need your yes in chat.
- Trust belongs to the peer's token and config entry. Nothing a message says can raise its tier.
- Only you are served as a person for now. Another person texting Argus is out of scope until you want it; they would be
  an untrusted peer with an isolated thread.

## What was built, and where it differs from the plan

- **Modules:** `bin/sessions.py` (one conversation, channel tags, migration), `bin/compaction.py` (digests, flush,
  mid-turn), `bin/recall.py` and `tools/memory.py` (search), `Harness` (pinned items, tags, trust tiers).
- **A digest holds conversation only.** A job's log (up to 100 entries) stays on the job and its newest lines are shown
  with it; `work_get` has the whole log. The digest folds in the older *talk* about the job.
- **Compaction makes new jobs.** The summariser lists unfinished things no open job covers; each becomes a work item
  (at most 5 per compaction, duplicates by title skipped). Nothing is written unless every model call succeeded.
- **Pinned items for untrusted peers.** Showing open items in full to every turn would have leaked goals and context to an
  untrusted peer; its turn gets titles only. A trusted peer sees them in full.
- **`delete_session` never deletes the owner's conversation,** so a trusted peer's one-off message cannot remove it.
- **Search is `memory_search`,** and is not in either default peer list for untrusted peers.

## Build order (one commit each, tests pass after each)

1. **One owner session.** (done) Merge per-chat sessions, add channel and sender tags, migrate existing sessions (old ones
   stay as archive).
2. **Pinned items in full** (done), with the budget, the overflow rule and `context.*` config.
3. **Thread digests and the completion flow.** (done: a finished job leaves the prompt and stays searchable)
4. **Flush and mid-turn compaction.** (done) Test: force compaction partway through a multi-tool task and check the turn
   finishes the original job.
5. **`memory_search`** (FTS5, keywords). (done)
6. **Routine summaries into the main context** when you touch the item. (done: changes are logged on the item; `work_get` shows the routine's own conversation)
7. **Peer tiers:** (done) untrusted isolation first, then trusted shared context. Tests: an untrusted turn never receives owner
   history or `work_get`; no peer turn can reach a denied tool; an unlisted peer is untrusted.
8. **Later:** semantic search behind `memory_search` (not done).
