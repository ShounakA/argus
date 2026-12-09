#!/usr/bin/env python3
"""Compaction: how old conversation is folded down so the context stays inside its budget, without losing a job.

When the prompt nears the budget (or a session grows past MAX_MESSAGES), everything older than the newest `keep_messages`
is dropped from the session. Before it goes:

  1. Its turns are split by the work items they touched (messages carry a "work" tag, set by the harness).
       - turns about an open item are folded into THAT item's digest (item["digest"], limit `item_thread_tokens`);
       - the rest go into the rolling summary (session["summary"], limit `summary_tokens`).
  2. The summariser also lists anything still unfinished that no work item covers. Each becomes a new work item
     (the flush), so a promise or an errand never exists only inside a summary.
  3. The dropped messages are appended to data/archive/<session>.jsonl, which memory_search reads.

Nothing is written until every model call has succeeded; if one fails, the session is left as it was. An open item's
goal, context, next step and state are never touched: only its digest of older conversation is compressed.
"""
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import usage as usage_log  # noqa: E402
from llm import LLMError  # noqa: E402
from work_store import LIMITS, WorkStore  # noqa: E402

MAX_MESSAGES = 400        # compact a session this long even if the prompt is small
MAX_ITEM_DIGESTS = 4      # items digested per compaction; turns about any others go to the rolling summary
MAX_NEW_ITEMS = 5         # work items one compaction may create from what it finds unfinished
CHARS_PER_TOKEN = 4
TOOL_CLIP, MSG_CLIP, TRANSCRIPT_CLIP = 400, 1500, 60000

SUMMARY_PROMPT = (
    "Summarise this conversation for your own later reference. Keep facts learned, decisions, what he asked for in his "
    "own words where the wording matters, promises made, and preferences. Be concise and specific; at most {words} words. "
    "Then list anything still UNFINISHED (a promise, an errand, a question he is waiting on) that none of the jobs "
    "already open covers.\nReply with ONLY a JSON object: "
    '{{"summary": "...", "open_items": [{{"title": "...", "goal": "...", "context": "..."}}]}}. '
    "Use an empty open_items list when nothing is unfinished.")
DIGEST_PROMPT = (
    "Summarise what has happened on this one job so far, for your own later reference: what he asked for and said (in his "
    "words where the wording matters), decisions, results, what was promised, what is still to do. At most {words} words. "
    "Reply with the summary text only.")


def turns(messages):
    """Group messages into turns: a user message and everything after it up to the next user message. Each turn carries the
    set of work ids its user message was tagged with."""
    out = []
    for m in messages:
        if m.get("role") == "user" or not out:
            out.append({"work": set(m.get("work") or []), "msgs": [m]})
        else:
            out[-1]["msgs"].append(m)
    return out


def transcript(messages):
    """Messages as plain lines. Tool output is the bulkiest and cheapest to lose, so it is clipped hardest."""
    lines = []
    for m in messages:
        clip = TOOL_CLIP if m.get("role") == "tool" else MSG_CLIP
        lines.append(f"{m['role']}: {str(m.get('content') or m.get('tool_calls') or '')[:clip]}")
    return "\n".join(lines)


def parse_summary(text):
    """(summary, open_items) from the summariser's reply. If it isn't the JSON we asked for, the whole text is the
    summary and nothing is flushed."""
    raw = (text or "").strip()
    raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw)
    try:
        data = json.loads(raw)
    except ValueError:
        return (text or "").strip(), []
    if not isinstance(data, dict) or not isinstance(data.get("summary"), str):
        return (text or "").strip(), []
    items = [i for i in data.get("open_items") or [] if isinstance(i, dict) and isinstance(i.get("title"), str) and i["title"].strip()]
    return data["summary"].strip(), items


class Compactor:
    def __init__(self, client, sessions, paths, log=print):
        self.client, self.sessions, self.paths, self.log = client, sessions, paths, log

    def needed(self, s, limits):
        return s["prompt_tokens"] >= limits["context_tokens"] * limits["compact_at"] or len(s["messages"]) >= MAX_MESSAGES

    def cut_point(self, msgs, keep):
        """Index where the kept messages start: a user message, so a tool call is never split from its results."""
        cut = len(msgs) - max(keep, 2)
        while cut > 0 and msgs[cut].get("role") != "user":
            cut -= 1
        return max(cut, 0)

    def _ask(self, cfg, system, user, max_tokens, spend):
        u = {}
        model = self.client.models(cfg)["fast"]
        out = self.client.chat(cfg, model, [{"role": "system", "content": system}, {"role": "user", "content": user}],
                               max_tokens=max_tokens, last_usage=u)
        spend.append(usage_log.call_record("compact", model, u))
        return (out.get("content") or "").strip()

    def run(self, s, key, cfg, limits, spend):
        """Fold old messages away if the session needs it. Returns how many messages were dropped (0 = nothing done)."""
        if not self.needed(s, limits):
            return 0
        msgs = s["messages"]
        cut = self.cut_point(msgs, limits["keep_messages"])
        if cut <= 0:
            return 0
        work = WorkStore(self.paths)
        open_items = {i["id"]: i for i in work.list() if i.get("status") in ("open", "waiting")}
        by_item, rest = {}, []
        for t in turns(msgs[:cut]):
            ids = [w for w in sorted(t["work"]) if w in open_items]
            if ids and len(set(by_item) | set(ids)) <= MAX_ITEM_DIGESTS:
                for w in ids:
                    by_item.setdefault(w, []).extend(t["msgs"])
            else:
                rest.extend(t["msgs"])
        s_words = max(limits["summary_tokens"] * 3 // 4, 50)
        d_words = max(limits["item_thread_tokens"] * 3 // 4, 50)
        try:
            summary, found = s["summary"], []
            if rest or not by_item:
                open_lines = "\n".join(work.index(limit=30)) or "(none)"
                text = self._ask(cfg, SUMMARY_PROMPT.format(words=s_words),
                                 (f"Jobs already open:\n{open_lines}\n\n" + (f"Summary so far:\n{s['summary']}\n\n" if s["summary"] else "")
                                  + "New conversation:\n" + transcript(rest)[-TRANSCRIPT_CLIP:]),
                                 limits["summary_tokens"], spend)
                new_summary, found = parse_summary(text)
                summary = new_summary or s["summary"]
            digests = {}
            for wid, ms in by_item.items():
                it = open_items[wid]
                digests[wid] = self._ask(cfg, DIGEST_PROMPT.format(words=d_words),
                                         f"Job {wid}: {it['title']}\nGoal: {it.get('goal', '')}\n\n"
                                         + (f"Digest so far:\n{it['digest']}\n\n" if it.get("digest") else "")
                                         + "New conversation about it:\n" + transcript(ms)[-TRANSCRIPT_CLIP:],
                                         limits["item_thread_tokens"], spend)
        except LLMError as exc:
            self.log(f"[harness] compaction failed: {exc}")
            return 0
        # every call worked: now change things
        for wid, d in digests.items():
            if d:
                work.set_digest(wid, d[-limits["item_thread_tokens"] * CHARS_PER_TOKEN:])
        made = self.flush(work, found)
        self.sessions.archive(key, msgs[:cut])
        s["summary"] = summary[-limits["summary_tokens"] * CHARS_PER_TOKEN:]
        s["messages"], s["prompt_tokens"] = msgs[cut:], 0
        self.log(f"[harness] compacted {cut} messages ({len(digests)} job digest(s), {len(made)} new job(s) from unfinished business)")
        return cut

    def flush(self, work, found):
        """Unfinished things the summariser found that no open item covers become work items. Returns the new ids."""
        have = [i["title"].lower() for i in work.list() if i.get("status") in ("open", "waiting")]
        made = []
        for f in found[:MAX_NEW_ITEMS]:
            title = f["title"].strip()[:LIMITS["title"]]
            if any(title.lower() in h or h in title.lower() for h in have):
                continue
            fields = {k: str(f.get(k) or "")[:LIMITS[k]] for k in ("goal", "context")}
            made.append(work.add(title, by="compaction", **{k: v for k, v in fields.items() if v})["id"])
            have.append(title.lower())
        return made
