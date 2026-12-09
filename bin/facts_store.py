"""
Facts: what Argus knows about the owner for the long term: where he lives and works, the people in his life, standing
preferences. Unlike notes.md (freeform, dated lines) each fact is one structured entry that can be corrected or removed,
and the whole set is pinned into the owner's system prompt so it never needs searching for.

    {id, category, subject, value, created, updated}

category: home | work | person | place | preference | other
subject:  what the fact is about ("home address", "Priya (sister)"). Saving the same category+subject again REPLACES the
          value (a move or a new job is an update, not a second entry).

data/facts.json is a list of entries, written under the same cross-process lock as the other state files.
"""
import argus_common as common
import tool_api
from tool_api import ToolError, next_id, now

CATEGORIES = ("home", "work", "person", "place", "preference", "other")
LIMITS = {"subject": 100, "value": 500}
MAX_FACTS = 200
PIN_CHARS = 6000   # the pinned section is cut here, so it can never crowd out the conversation


def _key(s):
    return " ".join(s.lower().split())


class FactStore:
    def __init__(self, paths=None):
        self.paths = paths or tool_api.PATHS

    def _locked(self):
        return common.locked_json(self.paths.root, self.paths.facts, [])

    def list(self, category=None):
        items = common.load_json(self.paths.facts, [])
        items = [i for i in items if isinstance(i, dict) and "id" in i]
        return [i for i in items if category in (None, i.get("category"))]

    def save(self, category, subject, value):
        """Add a fact, or replace the value of the one with this category and subject. Returns (fact, replaced)."""
        if category not in CATEGORIES:
            raise ToolError(f"'category' must be one of {', '.join(CATEGORIES)}")
        for name, v in (("subject", subject), ("value", value)):
            if not isinstance(v, str) or not v.strip():
                raise ToolError(f"'{name}' is required")
            if len(v.strip()) > LIMITS[name]:
                raise ToolError(f"'{name}' is too long (max {LIMITS[name]} characters)")
        subject, value, today = " ".join(subject.split()), value.strip(), now().strftime("%Y-%m-%d")
        with self._locked() as items:
            for i in items:
                if i.get("category") == category and _key(i.get("subject", "")) == _key(subject):
                    old = i.get("value")
                    i.update(subject=subject, value=value, updated=today)
                    return dict(i), old
            if len(items) >= MAX_FACTS:
                raise ToolError(f"already holding {MAX_FACTS} facts; fact_forget some first")
            fact = {"id": next_id(items, "f"), "category": category, "subject": subject, "value": value,
                    "created": today, "updated": today}
            items.append(fact)
            return dict(fact), None

    def forget(self, fact_id):
        with self._locked() as items:
            for n, i in enumerate(items):
                if i.get("id") == fact_id:
                    return items.pop(n)
        raise ToolError(f"no fact {fact_id!r}")

    def pinned(self):
        """The prompt section: one line per fact, grouped by category; '' when there are none."""
        facts = self.list()
        lines = []
        for cat in CATEGORIES:
            lines += [f"- [{i['id']}] {cat}: {i.get('subject')}: {i.get('value')}" for i in facts if i.get("category") == cat]
        text = "\n".join(lines)
        return text if len(text) <= PIN_CHARS else text[:PIN_CHARS].rsplit("\n", 1)[0] + "\n- (more: fact_list)"
