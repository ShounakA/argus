# Work items and context

Argus's job is to orchestrate and delegate: get things done for you, mostly by handing work to other agents and
following up. That only works if what it knows about a job survives the conversation it started in. This page says how.

## What was lossy

- A task was `{text, due, status}`: no goal, no context, no result. A routine was a bare prompt that ran "with NO
  conversation context" and left nothing behind.
- Messages Argus sent on its own never reached the chat session, so your reply to a check-in ("yes, book it") was judged
  against a stale conversation.
- Delegating to another agent left no record, and nothing woke Argus when the agent finished.
- Compaction folded old messages into one prose summary written by a cheap model, and deleted the originals.

## The model

A picture of one job's life (a chat turn creates it, a scheduled run reads and logs it, your reply lands in the same
conversation) is in [architecture.md](architecture.md#a-jobs-life-work-items-routines-and-context).

Durable things live in structured records, so the conversation can be summarised freely.

**A work item** (`data/work.json`, `bin/work_store.py`) is a job:

| Field | Meaning |
|---|---|
| `title`, `goal` | What it is, and what you want |
| `context` | Everything known when it was created, in your words where they matter |
| `status` | `open`, `waiting` (on someone or something), `snoozed`, `done`, `cancelled` |
| `owner` | `argus`, `user`, or `peer:<name>` |
| `due`, `next_step`, `result` | When, what is next, how it ended |
| `state` | A small JSON object a routine saves for its next run (the last price seen) |
| `log` | Append-only: created, update, run, said, result, delegated. Newest 100 kept; `log_dropped` counts the rest |
| `routine` | The `schedule.json` entry that fires it |
| `digest` | Compressed account of older conversation about this job, written by compaction (never by the model's tools); shown with the job |

Nothing is overwritten without a log line. `work_list` is the compact view (any peer may call it); `work_get` returns
everything, plus the routine's own conversation (summary and last exchanges) when the item has one, and is offered only to
you and to trusted peers.

**`data/schedule.json` is only the trigger table**: `when`, `chat`, a `work` link, and `closes` (true when the entry
created the item, so a one-off firing finishes it; false for a follow-up check on an item that has other business).
The race-safe firing logic in `Daemon.run_schedule` is unchanged.

**What a routine run is told.** `Daemon.routine_prompt` puts the linked item's goal, context, next step, result, saved
state and last three runs in front of the entry's prompt, so a run picks up where the last stopped. After the run, the
daemon appends a `run` line to the log and closes a one-off item (unless the turn parked it as `waiting` or `snoozed`).

**What Argus knows without being asked.** The system prompt lists open and waiting items, one line each (`## Work in
flight`); `work_get` loads the rest.

**Argus's own messages are part of the conversation.** `Daemon.deliver` and `notify_owner` take a `source` and write a
sent message into the chat you reply in (`Harness.record_outbound`), tagged like `[routine s2, Fri 09:00] ...`. Only in
custom-harness mode.

**Compaction keeps the originals.** Messages dropped by compaction are appended to `data/archive/<key>.jsonl` (searchable
with `memory_search`, not writable by Argus) before they are replaced by a summary. A turn that was about an open item is
folded into that item's `digest` rather than the general summary, so what was said about a job stays with the job. See
[context-design.md](context-design.md).

## Cost

Every model call (the turn itself, triage, compaction, `web_search`) is one line in `data/usage.jsonl`, with the work
items it belonged to. A routine run is attributed exactly (its schedule entry names the item). A chat turn is attributed
to the items it touched with `work_*` tools or by scheduling for them, a shared turn is split evenly in reports, and a
turn that touched none is `(unattributed)`. A failed turn still records what it spent. `cost` is what OpenRouter reported;
a call with none is counted and flagged so a total isn't read as complete. `work_get` shows an item's running spend.

```
python3 bin/usage.py --since 7d --by work          # cost per work item, with titles
python3 bin/usage.py --work w3                      # one item, by day
python3 bin/usage.py --by purpose                   # triage vs turns vs compaction vs search
python3 bin/usage.py --session 'schedule:*' --by day
```

Filters (`--since`, `--work`, `--session`, `--model`, `--purpose`) combine; `--by` is `day`, `work`, `purpose`, `model`
or `session`. Recording started with this change, so earlier turns (only a cost in `daemon.log`) can't be attributed.
Not built: a daily cap.

## Migration

`WorkStore.migrate` runs at daemon start and on first use: each task in `tasks.json` becomes an item (`legacy_id` keeps
the old id), a pending reminder is linked to its task's item and its old "then mark task tN done" instruction is
stripped (the daemon closes the item now), and a pending routine with no task gets an item of its own. It runs once;
`tasks.json` is left in place and unused.

## Status

| Step | What | State |
|---|---|---|
| 1 | Argus's own messages into the chat session; archive on compaction | Done |
| 2 | Work items replace tasks; routines get a brief, state and a run log | Done |
| 2b | Cost per model call, filterable by work item | Done |
| 3 | Delegation tracking: `delegate` records the A2A task id on the item, the daemon polls the peer and wakes Argus on completion | Planned. Until then Argus follows the manual recipe in `CLAUDE.md` (item in `waiting`, task id in a note, a follow-up scheduled) |
| 4 | Compaction flush: unfinished things found when old messages are dropped become work items; tool output is clipped hardest; compaction also runs between model calls | Done |
| 5 | One owner conversation, open items pinned in full, per-item digests, `memory_search`, routine context in `work_get`, trusted and untrusted peers | Done ([context-design.md](context-design.md)) |

Decisions: delegation is to A2A peers only (no internal worker turns); work items replace tasks (the trigger table
stays separate).
