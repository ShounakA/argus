# Architecture

How Argus is put together, and how one message travels through it. The diagrams are Mermaid; GitHub, VS Code and most
Markdown viewers render them. Model names are the defaults in `config/config.example.json`.

## The pieces

| Piece | Runs as | What it does |
|---|---|---|
| `bin/daemon.py` | launchd `com.argus.daemon` | One `Daemon` object (paths, config, channel cursors, channels, A2A store, `run_turn`) whose loop polls channels, A2A and the schedule and runs turns. |
| `whatsapp/bridge.js` | launchd `com.argus.wabridge` | A Baileys WhatsApp connection (its own linked device). Writes `data/wa_inbox.jsonl`; `POST /send` and `/react` on `127.0.0.1:7890`. |
| `bin/a2a_server.py` | launchd `com.argus.a2a` | The A2A listener on `127.0.0.1:7891`. Authenticates and queues messages from other agents. |
| `bin/argus_browser.py`, `browser/` | spawned on demand | Argus's own Chromium, plus a live view you can open from your phone. |
| `bin/sessions.py`, `bin/compaction.py`, `bin/recall.py` | used by the harness | The one conversation, how old messages are folded away, and `memory_search`. See [context-design.md](context-design.md). |
| `bin/usage.py` | run by you in Terminal | The cost report over `data/usage.jsonl`: by work item, day, model, purpose or session. |
| `bin/argus_mcp.py` | spawned by `claude -p` | A small MCP shim over the same tools, for the older `claude -p` mode only. |
| `bin/mcp_client.py` | inside the daemon | The other direction: connects to the MCP servers in `config.json` (local stdio processes it keeps running, or remote HTTP ones through the vault) and turns their tools into `mcp_<server>_<tool>`. Servers connect in the background, so a slow or dead one never stalls a turn. |

## Modules

```mermaid
flowchart LR
    subgraph entry [Entry points]
        daemon[daemon.py: Daemon]
        a2a_server[a2a_server.py]
        mcp[argus_mcp.py]
        usage_cli[usage.py: report]
    end

    subgraph turn [Running a turn]
        harness[harness.py: Harness]
        claude_cli[claude_cli.py]
        llm[llm.py]
        reply[reply.py]
        sessions[sessions.py: SessionStore]
        compaction[compaction.py: Compactor]
    end

    subgraph io [Channels, queue and work]
        channels[channels.py]
        a2a_store[a2a_store.py: A2AStore]
        work_store[work_store.py: WorkStore]
        usage[usage.py: UsageLog]
        recall[recall.py: memory index]
        proposals[proposals.py]
    end

    subgraph tools [Tools]
        toolkit[toolkit.py]
        connectors[connectors.py]
        mcpc[mcp_client.py]
        tools_dir[tools/*.py]
    end

    subgraph base [Shared base]
        tool_api[tool_api.py: Ctx, Paths, ToolError]
        policy[policy.py: what the model may touch]
        common[argus_common.py: locks, JSON, clip]
        settings[settings.py: the config loader]
    end

    subgraph secrets [Secrets]
        vault[argus_vault.py]
        gate[vault_gate.py]
        bws[bws_secrets.py]
    end

    daemon --> channels
    daemon --> harness
    daemon --> claude_cli
    daemon --> a2a_store
    daemon --> work_store
    daemon --> settings
    daemon --> proposals
    a2a_server --> a2a_store
    a2a_server --> settings
    mcp --> toolkit
    usage_cli --> usage

    harness --> llm
    harness --> toolkit
    harness --> reply
    harness --> usage
    harness --> work_store
    harness --> sessions
    harness --> compaction
    compaction --> llm
    compaction --> usage
    compaction --> work_store
    sessions --> common
    recall --> work_store
    claude_cli --> policy
    claude_cli --> bws
    usage --> work_store

    toolkit --> tools_dir
    toolkit --> connectors
    toolkit --> mcpc
    mcpc --> vault
    mcpc --> settings
    proposals --> toolkit
    proposals --> connectors
    tools_dir --> policy
    tools_dir --> vault
    tools_dir --> work_store
    tools_dir --> usage
    tools_dir --> sessions
    tools_dir --> recall
    connectors --> vault
    vault --> gate

    policy --> tool_api
    settings --> tool_api
    toolkit --> tool_api
    tools_dir --> tool_api
    a2a_store --> common
    work_store --> common
```

Rules the layout follows:

- **Tools are plugins.** `toolkit.py` scans `tools/*.py`; the harness never imports a tool. A tool is
  `TOOLS = {name: (fn, description, schema)}` with `fn(args, ctx)`. Adding one means adding a file.
- **Everything a tool may touch comes through `ctx`.** `ctx.paths` (a `Paths` object) holds every file and directory,
  so a test can point a whole turn at a temp directory. `ctx.config` (with `ctx.section(name)`), `ctx.session_key`, `ctx.skills` and `ctx.usage` (how a tool reports a model
  call it made, e.g. `web_search`) complete it.
- **What the model may read or write is decided in one place**, `policy.py`, and enforced three ways (file tools, the
  `bash` sandbox, the `claude -p` rules), all relative to `ctx.paths.root`. `tests/test_policy.py` checks they agree.
- **`config/config.json` is read in one place**, `settings.py`, which also flags keys nobody reads.
- **Anything that talks to the outside world is passed in**: channels take their transport, the harness takes a model
  client and a tool registry. Production uses the defaults; tests pass fakes.
- **What Argus is doing lives in work items, not in the conversation.** A conversation is summarised and trimmed; a work
  item (`work_store.py`) keeps the goal, the context, saved state and an append-only log. Routines read their item
  every run. See [work-items.md](work-items.md).
- **Every model call is recorded** (`usage.py`), with the work items it belonged to.
- **Secrets never reach the model.** Tools that need a credential call `argus_vault.request`, which adds it itself.

## The daemon loop

```mermaid
flowchart TD
    A([main loop, every poll_interval_sec = 15 s]) --> RL[reload config.json, log keys nobody reads]
    RL --> P1[poll_channel: iMessage]
    P1 --> P2[poll_channel: WhatsApp]
    P2 --> P3[poll_a2a: queued messages from other agents]
    P3 --> P4[run_schedule: due triggers]
    P4 --> SV[save state] --> A

    subgraph pc [poll_channel]
        direction TB
        B1[channel.poll gives a Batch of Inbound] --> B2[channel.received for all: WhatsApp shows 👀]
        B2 --> B3[handle_inbound for each]
        B3 --> B4[batch.finish: record how far we got]
    end

    subgraph hi [handle_inbound]
        direction TB
        H0[remember this chat as last_session] --> H1
        H1{approve / reject / show<br/>skill or connector?}
        H1 -->|yes| H2[answer it directly. No model sees the text]
        H1 -->|no| H3[run_turn gives a Reply]
        H3 --> H4{reply.silent?}
        H4 -->|yes| H5[send nothing]
        H4 -->|no| H6[channel.say the reply]
        H2 --> H7
        H5 --> H7
        H6 --> H7[channel.react: ✅ if ok and sent, else ❌]
    end

    subgraph rs [run_schedule, for each due trigger]
        direction TB
        R1[routine_prompt: the work item's goal, context,<br/>saved state and last runs, then the trigger's prompt] --> R2[run_turn, session schedule:id]
        R2 --> R2b{did the turn finish?}
        R2b -->|no, under 3 failures| R7[send nothing; retry_at = 2, then 4 minutes on]
        R2b -->|no, third failure| R8[a notice: it failed, and what it was meant to say]
        R8 --> R4
        R2b -->|yes| R3{reply.silent?}
        R3 -->|no| R4[deliver, source = routine id]
        R3 -->|yes| R5
        R4 --> R5[log the run on the work item,<br/>close it if a one-off]
        R5 --> R6[update the trigger: last_run, next_when or done;<br/>a failed send is retried next cycle]
    end

    subgraph dl [deliver and notify_owner]
        direction TB
        D1[channel.say to the owner] --> D2{sent, and a source given?}
        D2 -->|yes| D3[record_outbound: the text goes into<br/>the chat's session, tagged with its source]
    end

    P1 -.-> pc
    B3 -.-> hi
    P4 -.-> rs
    R4 -.-> dl
    P3 -.->|a note about the exchange| dl
```

`Daemon.run_turn` writes `data/.turn.json` (who started this turn: you, a schedule, or a peer), then runs the custom harness
(`"harness": "custom"`, the default) or `claude -p` through `claude_cli.py`. Both return a `Reply(text, ok, silent)`.

Anything Argus sends on its own (a routine's check-in, a note about an agent) goes through `Daemon.deliver` /
`notify_owner` with a `source`, and is also written into the chat's conversation (`Harness.record_outbound`), so your
reply to it has the message it answers.

A turn that does not finish (timed out, out of steps, a provider error) is never delivered as a scheduled message: it
is run again two minutes later, then four, and the third failure sends a notice with what the entry was meant to say.
The turn timeout uses the monotonic clock, so a Mac asleep mid-turn does not count as time spent.

Scheduled turns and A2A turns go through the same `run_turn`. A scheduled run is first given its work item (goal,
context, saved state, last runs; `Daemon.routine_prompt`), sends its result with `deliver`, and then logs the run on the
item and closes it if it was a one-off. An A2A reply goes back to the peer with `A2AStore.finish`, and you get a short
note through `Daemon.notify_owner`.

## One turn inside the harness

```mermaid
flowchart TD
    S([prompt + session key]) --> L["load the session: your one conversation, owner.json<br/>for any channel and for trusted peers; a routine or<br/>an untrusted peer has a file of its own"]
    L --> CP{near 70% of the budget<br/>or 400 messages?}
    CP -->|yes| CM[["compaction, see below"]]
    CP -->|no| T
    CM --> T

    T{key starts with<br/>schedule: or a2a: ?}
    T -->|yes| MAIN
    T -->|no| TR[["TRIAGE, System 1<br/>decide model: clef-flash<br/>sees the last reply (300 chars) and the new text (500)"]]

    TR --> R{route}
    R -->|ack, confidence 0.8 or more,<br/>and the last reply was not a question| ACK[Reply.nothing: send nothing]
    R -->|fast, confidence 0.8 or more| FAST
    R -->|main, low confidence,<br/>error, or no answer| MAIN

    FAST["fast model: jev-router<br/>only fast_tools, plus escalate"]
    FAST -.->|escalate, an error, a timeout or no steps left,<br/>and nothing was changed yet: the turn is dropped| MAIN
    MAIN["main model, System 2: claude-haiku-5.5"]
    FAST --> LOOP
    MAIN --> LOOP

    subgraph LOOP [_tool_loop: up to max_turns model calls or 600 s]
        direction TB
        M0{"prompt over the budget<br/>again, mid-task?"} -->|yes| MC[["compaction, then carry on<br/>with this turn's own messages"]]
        MC --> M1
        M0 -->|no| M1
        M1["model call: persona, skills index, open work items in full,<br/>summary, history, tools"] --> M2{tool calls?}
        M2 -->|yes| M3[run each tool, append the results,<br/>tag the turn with the work items it touched]
        M3 --> M0
        M2 -->|no| M4[Reply.of final text]
    end

    LOOP --> SAVE[save session, log route / model / cost]
    SAVE --> OUT([Reply])
    LOOP -.->|LLM error| ERR[Reply.failure; half-finished turn discarded]
    ERR -.-> USE
    SAVE --> USE[append every model call of the turn to data/usage.jsonl:<br/>work = items touched, or the routine's own item]
    ACK -.-> USE

    PT[/"a2a: turns get a tool allowlist by trust:<br/>untrusted = read-only, titles of work only;<br/>trusted = your conversation, plus search and work_get"/] -.-> LOOP
```

Before a turn ends, every model call it made (even a failed turn's) is appended to `data/usage.jsonl`. The work items
it is attributed to are the ones it touched with `work_*` tools or by scheduling for them; a scheduled run's item comes
from its trigger.

A turn's messages carry a `work` tag (the jobs it was about; a routine's turn is tagged with its own job) and a
`channel` tag (WhatsApp, iMessage, or `agent <name>`). Tags are bookkeeping: they are removed before the messages go to a
model, except that a message that arrives on a different channel from the one before gets a `[via imessage]` prefix.

### Compaction

```mermaid
flowchart TD
    A([prompt over 70% of the budget, or 400 messages]) --> B[keep the newest 12 messages,<br/>cut at a user message so a tool call stays with its results]
    B --> C[split the older turns by the work items they touched]
    C -->|turns about an open job| D1["fast model: that job's digest<br/>limit: item_thread_tokens"]
    C -->|everything else, with the old summary| D2["fast model: rolling summary<br/>limit: summary_tokens<br/>and anything unfinished that no job covers"]
    D1 --> OK{every call worked?}
    D2 --> OK
    OK -->|no| NO([nothing changes])
    OK -->|yes| W1[(the job's digest, shown with the job)]
    OK -->|yes| W2[(the session's summary)]
    OK -->|yes| W3[(a new work item for each unfinished thing)]
    OK -->|yes| W4[(data/archive: the dropped messages, verbatim)]
    W4 --> W5[(data/memory.db: found by memory_search)]
```

An open job's goal, context, next step and state are never touched: only its digest of older conversation is compressed,
and the job is shown in full on every call. A finished job drops out of the prompt but stays searchable. Compaction also
runs between model calls inside a long task, so the task is not cut off; an error afterwards keeps the compaction and
drops only the half-finished turn.

Fail-closed rules in triage: any error, an unanswered question or a low confidence goes to `main`; an `ack` is turned
into `main` if Argus's last message ended with `?` (the new text may be the answer).

### Model slots

| Slot | Default | Role |
|---|---|---|
| `decide` | `cloudflare/clef-flash` | System 1: triage only (ack / fast / main), through OpenRouter's Decisions API. |
| `fast` | `typesafe/jev-router` | Simple turns (a short tool list, with a way to hand over to main), summarising old messages, `web_search`. |
| `main` | `anthropic/claude-haiku-5.5` | System 2: multi-step work and anything unclear. |

## A job's life: work items, routines and context

```mermaid
sequenceDiagram
    autonumber
    actor You
    participant Chat as Chat turn
    participant Work as work.json
    participant Sched as schedule.json
    participant Sess as Your conversation
    participant Run as Scheduled run
    participant Use as usage.jsonl

    You->>Chat: "watch the TAP fare, tell me if it's under $500"
    Chat->>Work: work_add (goal, context in your words)
    Chat->>Sched: schedule_add (daily 09:00, work = w1)
    Chat-->>You: "I'll check daily."
    Chat->>Use: every model call, with work = w1

    Note over Sched,Run: next morning, 09:00
    Sched->>Run: due
    Run->>Work: read w1: goal, context, saved state, last runs
    Run->>Run: run_turn (may update state and next step)
    Run->>Work: log the run
    Run->>Use: every model call, with work = w1
    Run-->>You: "Fare is $410. Want me to book it?"
    Run->>Sess: record_outbound, tagged "routine s1"

    You->>Chat: "yes, book it"
    Sess-->>Chat: history now includes the check-in
    Chat->>Work: work_note (he said yes), work_update
    Note over Work,Sess: a long conversation is compacted: w1 stays pinned in full, its older talk becomes its digest, the rest goes to archive/
```

Why it is built this way: a conversation gets summarised and trimmed, so anything Argus must still know next week lives
in a work item, which a scheduled run reads every time. `schedule.json` is only the trigger table. The design, field
by field, and how cost is attributed are in [work-items.md](work-items.md).

## What a model call is made of

| Layer | Holds | Limit (`context.*`) | Compressed? |
|---|---|---|---|
| Persona and skills | `CLAUDE.md`, the skills index | fixed | no |
| Open work items | Goal, context, next step, state, newest log lines and the job's digest, in full | `pinned_fraction` of the budget; the rest as one line each | never while open |
| Rolling summary | Older conversation not tied to a job | `summary_tokens` | yes, re-summarised |
| Recent messages | The newest messages, verbatim, from every channel | `keep_messages` and up | rolled off when full |
| Archive | Everything dropped, and finished jobs | disk | never; `memory_search` |

Who sees which: your turns see all of it. A trusted peer's turn shares your conversation. An untrusted peer's turn gets
only its own thread and the *titles* of open work, never their goals or context. The reasoning and the decisions behind
this are in [context-design.md](context-design.md).

## Where state lives

| Path | What | Written by |
|---|---|---|
| `data/sessions/owner.json` | Your one conversation: every channel, and trusted peers. Older per-chat files are kept as `*.migrated` | harness |
| `data/sessions/<key>.json` | A routine's (`schedule_<id>`) or an untrusted peer's (`a2a_<peer>_<ctx>`) own history | harness |
| `data/memory.db` | The search index behind `memory_search`: derived, safe to delete, rebuilt on the next search | tools/memory.py |
| `data/usage.jsonl` | One line per model call: model, tokens, cached tokens, cost, purpose, session, work items. Report with `bin/usage.py` | harness |
| `data/archive/<key>.jsonl` | Messages dropped by compaction, kept verbatim (a summary is a view, not the only copy). Searchable with `memory_search`; not writable by Argus | compaction |
| `data/state.json` | Channel cursors (`wa_offset`, seen ids, iMessage row ids), `last_session` per channel, and `claude -p` session ids | daemon |
| `data/work.json` | Work items: goal, context, state, status, append-only log ([work-items.md](work-items.md)) | work tools, daemon |
| `data/schedule.json` | The trigger table: when, chat, and the work item each entry belongs to | schedule tools, daemon |
| `data/tasks.json` | Legacy: imported into `work.json` once, then unused | (old tools) |
| `data/notes.md` | Durable notes Argus keeps about you | `note_append` |
| `data/facts.json` | Long-term facts about you (home, work, people, places, preferences), pinned into your own prompt and never shown to peer agents | `fact_save`, `fact_forget`, `fact_list` |
| `data/a2a_tasks.json` | Queue of messages from other agents | a2a listener, daemon |
| `data/wa_inbox.jsonl` | Incoming WhatsApp messages | WhatsApp bridge |
| `data/skill_proposals/`, `data/connector_proposals/` | Waiting for your approval | propose tools |
| `data/vault/` | Login metadata (secrets are in the Keychain, a mode-600 file on Linux, or Bitwarden) | vault |
| `data/browser-viewer/` | The browser profile | browser |
| `data/.turn.json`, `data/.lock` | Who started the current turn; the cross-process file lock | daemon, `locked_json` |

All JSON read-modify-write goes through `argus_common.locked_json`, which holds `data/.lock` and saves only when the
data changed. The model can't write any of these directly (see `policy.py`); it uses the typed tools.
