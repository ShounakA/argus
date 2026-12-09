"""fact_save / fact_forget / fact_list: long-term facts about him (home, work, people, preferences); see bin/facts_store.py."""
from facts_store import CATEGORIES, FactStore
from tool_api import S, schema


def fact_save(args, ctx):
    fact, old = FactStore(ctx.paths).save(args.get("category"), args.get("subject"), args.get("value"))
    return {"saved": fact["id"], "replaced": old} if old is not None else {"saved": fact["id"]}


def fact_forget(args, ctx):
    fact = FactStore(ctx.paths).forget(args.get("id"))
    return {"forgot": fact["id"], "was": fact["value"]}


def fact_list(args, ctx):
    cat = args.get("category")
    if cat is not None and cat not in CATEGORIES:
        from tool_api import ToolError
        raise ToolError(f"'category' must be one of {', '.join(CATEGORIES)}")
    return FactStore(ctx.paths).list(cat)


_CAT = {"type": "string", "enum": list(CATEGORIES)}
TOOLS = {
    "fact_save": (fact_save, "Remember a long-term fact about him: where he lives or works, a person in his life (name, "
                  "relationship, details), a place, a standing preference. One fact per call. Saving the same category and "
                  "subject again replaces the value, so use it to correct or update (a move, a new job). The facts are always "
                  "shown to you; do this unprompted when he tells you one. Use note_append for anything freeform.",
                  schema({"category": _CAT, "subject": {"type": "string", "description": "what it is about, e.g. 'home address', 'Priya (sister)'"},
                          "value": {"type": "string", "description": "the fact itself"}}, ["category", "subject", "value"])),
    "fact_forget": (fact_forget, "Delete a long-term fact by id (shown in brackets), when it is wrong or no longer true.",
                    schema({"id": S}, ["id"])),
    "fact_list": (fact_list, "List the saved long-term facts, optionally for one category.", schema({"category": _CAT})),
}
