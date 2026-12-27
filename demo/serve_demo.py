#!/usr/bin/env python3
"""Serve the kiosk UI with the bundled DEMO dataset (fictional player names, no real IDs).

Usage:  python3 demo/serve_demo.py [--port 8096]
Then open http://127.0.0.1:8096/kiosk?nocursor=1&view=live
Add &demo_live=1 to show the Live tab as if the latest demo match were in progress.
Nothing here connects to Rocket League or reads your real match data.
"""
import argparse, json, os
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
import sys
sys.path.insert(0, ROOT)
import rl_version
DATA = os.path.join(HERE, "data")

def load(name):
    with open(os.path.join(DATA, name), encoding="utf-8") as f:
        return json.load(f)

def safe(key):
    return key and all(c in "0123456789ABCDEF" for c in key)

def live_state():
    """Demo state presented as a match in progress (latest recorded demo match)."""
    s = load("state.json")
    key = s["recent"]["matches"][-1]["key"]
    h = load(f"hist_{key}.json")
    tl = dict(h["timeline"], ended=False, history=False)
    s.update(connected=True, in_match=True, guid=key, players=h["players"], teams=h["teams"],
             clock=h["timeline"].get("clock"), overtime=h.get("overtime", False), winner=None,
             timeline=tl, playlist_name=h.get("playlist_name"), arena_name=h.get("arena_name"),
             own_rank=h.get("own_rank"))
    return s

class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, body, ctype="application/json; charset=utf-8", code=200):
        if not isinstance(body, bytes):
            body = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urlparse(self.path)
        p, q = u.path, parse_qs(u.query)
        # The page's own fetches (/state, /events, /timeline) carry the page URL as Referer.
        ref = parse_qs(urlparse(self.headers.get("Referer") or "").query)
        as_live = bool(q.get("demo_live") or ref.get("demo_live"))
        try:
            if p in ("/", "/kiosk", "/kiosk/", "/kiosk.html"):
                with open(os.path.join(ROOT, "kiosk.html"), "rb") as f:
                    return self.send(f.read(), "text/html; charset=utf-8")
            if p == "/state":
                s = live_state() if as_live else load("state.json")
                s["me"] = {"names": ["DemoPlayer"], "display": "DemoPlayer"}
                s["version"] = rl_version.__version__
                return self.send(s)
            if p == "/events":
                s = live_state() if as_live else load("state.json")
                s["me"] = {"names": ["DemoPlayer"], "display": "DemoPlayer"}
                s["version"] = rl_version.__version__
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                self.wfile.write(b"data: " + json.dumps(s, ensure_ascii=False).encode() + b"\n\n")
                self.wfile.flush()
                import time
                try:
                    while True:
                        time.sleep(15)
                        self.wfile.write(b": keepalive\n\n")
                        self.wfile.flush()
                except OSError:
                    pass
                return
            if p in ("/timeline", "/timeline/"):
                key = (q.get("guid") or q.get("key") or [None])[0]
                if key:
                    if safe(key) and os.path.exists(os.path.join(DATA, f"hist_{key}.json")):
                        return self.send(load(f"hist_{key}.json"))
                    return self.send({"found": False}, code=404)
                if as_live:
                    return self.send(live_state()["timeline"])
                return self.send(load("timeline.json"))
            if p in ("/replays", "/replays/"):
                return self.send(load("replays.json"))
            if p in ("/replay", "/replay/"):
                rid = (q.get("id") or [None])[0]
                if rid:
                    if safe(rid) and os.path.exists(os.path.join(DATA, f"replay_{rid}.json")):
                        return self.send(load(f"replay_{rid}.json"))
                    return self.send({"error": "replay not found"}, code=404)
                return self.send(load("replay.json"))
            if p in ("/playstyle", "/playstyle/"):
                return self.send(load("playstyle.json"))
            if p in ("/h2h", "/h2h/"):
                return self.send(load("h2h.json"))
            if p in ("/version", "/version/"):
                return self.send({"name": "rl-companion", "version": rl_version.__version__, "demo": True})
        except BrokenPipeError:
            return
        self.send({"error": "not found"}, code=404)

if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", type=int, default=8096)
    ap.add_argument("--bind", default="127.0.0.1")
    a = ap.parse_args()
    print(f"RL Companion DEMO kiosk on http://{a.bind}:{a.port}/kiosk?nocursor=1&view=live")
    ThreadingHTTPServer((a.bind, a.port), H).serve_forever()
