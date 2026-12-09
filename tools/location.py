"""location_get — a fresh shared WhatsApp pin, else the Mac's IP-based city."""
import json
import urllib.request

import argus_common as common
from tool_api import ToolError, now, schema


def location_get(args, ctx):
    loc = common.load_json(ctx.paths.location, None)
    if loc and loc.get("updated"):
        age = (now() - common.parse_iso(loc["updated"])).total_seconds()
        if age < (3600 if loc.get("live") else 12 * 3600):
            return {"lat": loc["lat"], "lon": loc["lon"], "place": loc.get("name"), "timezone": str(now().tzinfo)}
    try:
        req = urllib.request.Request("https://ipinfo.io/json", headers={"Accept": "application/json"})
        d = json.load(urllib.request.urlopen(req, timeout=8))
        lat, lon = (float(x) for x in d["loc"].split(","))
        return {"lat": lat, "lon": lon, "place": ", ".join(x for x in (d.get("city"), d.get("region")) if x),
                "timezone": d.get("timezone")}
    except Exception as exc:
        raise ToolError(f"couldn't determine location: {exc}")


TOOLS = {
    "location_get": (location_get, "Where the owner is now: a fresh shared WhatsApp pin, else the machine's city. Use for "
                     "'weather here', 'near me'.", schema({})),
}
