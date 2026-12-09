"""Shared fakes for the daemon and channel tests: a WhatsApp bridge that records what it is sent."""
import json
import urllib.error


class Bridge:
    """Stands in for the Node bridge's HTTP API. Records /send texts and /react (id, emoji); `fail` makes the next N
    calls answer HTTP 500, like the bridge does while it reconnects."""

    def __init__(self):
        self.sent, self.reacts, self.calls, self.fail = [], [], 0, 0
        self.fail_paths = None  # e.g. "/send": only calls to that endpoint fail

    def urlopen(self, req, timeout=0):
        self.calls += 1
        if self.fail and (self.fail_paths is None or req.full_url.endswith(self.fail_paths)):
            self.fail -= 1
            raise urllib.error.HTTPError(req.full_url, 500, "Internal Server Error", {}, None)
        body = json.loads(req.data)
        if req.full_url.endswith("/send"):
            self.sent.append(body["text"])
        elif req.full_url.endswith("/react"):
            self.reacts.append((body["id"], body["emoji"]))
        return object()
