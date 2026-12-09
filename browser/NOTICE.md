# Vendored: hermes-browser-viewer

`bv_core.py`, `bv_server.py`, `bv_ua.py` and `web/index.html` are copied unmodified from
https://github.com/vittoriocompagno/hermes-browser-viewer (v0.3.5, MIT, see LICENSE) so Argus can run its
own live-view / human-handoff server and managed Chromium without depending on Hermes.
Argus runs it with its own data dir (`data/browser-viewer`), its own ports and its own browser profile.
