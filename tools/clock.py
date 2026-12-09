"""current_time — the model has no clock of its own."""
from tool_api import S, now, schema


def current_time(args, ctx):
    n = now()
    return {"iso": n.isoformat(timespec="seconds"), "date": n.strftime("%A %B %d, %Y"),
            "time": n.strftime("%I:%M %p").lstrip("0"), "timezone": str(n.tzinfo)}


TOOLS = {
    "current_time": (current_time, "The current local date, time and timezone. You have no clock of your own: "
                     "call this whenever the time or date matters.", schema({})),
}
