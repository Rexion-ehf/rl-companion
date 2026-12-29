#!/usr/bin/env python3
"""Serve the kiosk UI with the bundled DEMO dataset (fictional player names, no real IDs).

Usage:  python3 demo/serve_demo.py [--port 8096]
Then open http://127.0.0.1:8096/kiosk?nocursor=1&view=live
Add &demo_live=1 to show the Live tab as if the latest demo match were in progress.
Nothing here connects to Rocket League or reads your real match data.
"""
import argparse, json, math, os
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
import sys
sys.path.insert(0, ROOT)
import rl_version
from rl_realtime import Realtime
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
    me = next((p for p in h["players"] if p["name"] == "DemoPlayer"), {})
    team = me.get("team", 1)
    for i, p in enumerate(s["players"]):
        if p.get("team") == team:
            if p.get("boost") is None:
                p["boost"] = 64 if p["name"] == "DemoPlayer" else 38
            if p.get("touches") is None:
                p["touches"] = 25 if p["name"] == "DemoPlayer" else 21 + i
    s["realtime"] = demo_realtime(key, team, "live", int(tl.get("elapsed") or 1800) * 10)
    tl["realtime"] = s["realtime"]
    return s

def victory_state():
    """A completed demo match won without conceding, for the flawless-victory demo."""
    s = load("state.json")
    h = None
    for r in load("replays.json")["replays"]:
        key = r.get("match_guid")
        if key and safe(key) and os.path.exists(os.path.join(DATA, "hist_" + key + ".json")):
            candidate = load("hist_" + key + ".json")
            if candidate.get("result") == "W" and candidate.get("ga") == 0:
                h = candidate
                break
    if h is None:
        return live_state()
    key = h["key"]
    tl = dict(h["timeline"], ended=True, history=False)
    team = next((p["team"] for p in h["players"] if p["name"] == "DemoPlayer"), 1)
    for i, p in enumerate(h["players"]):
        if p["team"] == team and p.get("boost") is None:
            p["boost"] = 64 if p["name"] == "DemoPlayer" else 38
    s.update(connected=True, in_match=False, guid=key, players=h["players"], teams=h["teams"],
             clock=0, overtime=False, winner=h.get("winner"), timeline=tl,
             playlist_name=h.get("playlist_name"), arena_name=h.get("arena_name"),
             own_rank=h.get("own_rank"), realtime=demo_realtime(key, team, "last", 3000))
    return s


def demo_realtime(guid, team=1, mode="live", ticks=1800):
    """Deterministic synthetic telemetry."""
    rt = Realtime(DATA, lambda: ({"DemoPlayer"}, set()), lambda *a: None, persist=False)
    rt._new(guid)
    c = rt.cur
    ticks = max(1, int(ticks or 1800))
    c.update(guid=guid, started="2026-12-27T20:40:26+00:00", team=team, ticks=ticks,
             poss_own=round(ticks * .56), poss_opp=ticks-round(ticks * .56),
             vehicle_available=True, has_car_field=True, car_n=ticks,
             super_n=ticks, speed_n=ticks, speed_sum=ticks * 43.0)
    c["air"] = round(ticks * .248)
    c["wall"] = round(ticks * .071)
    c["ground"] = ticks-c["air"]-c["wall"]
    c["super"] = round(ticks * .162)
    for i in range(ticks):
        phase = i % 100
        if phase < 8:
            b = 0
        elif phase < 68:
            b = 100 - round((phase - 8) * 94 / 59)
        elif phase < 80:
            b = 90 + (i % 11)
        else:
            b = 70 - (phase - 80) * 2
        c["boost_n"] += 1
        c["boost_sum"] += b
        c["boost_zero"] += int(b <= 0)
        c["boost_high"] += int(b > 80)
        c["boost_now"] = b
        if c["boost_n"] % 10 == 1:
            c["boost_samples"].append(b)
    c["boost_now"] = 64
    for i in range(25):
        z = 110 if i < 14 else (380 if i < 22 else 900)
        y = [-2600, -400, 2400, 600, 3200, -2100, 300][i % 7]
        if team == 1:
            y = -y
        rt._hit(c, {"Players": [{"Name": "DemoPlayer", "TeamNum": team}],
                    "Ball": {"Location": {"X": 0, "Y": y, "Z": z},
                             "PostHitSpeed": [35, 62, 95, 71, 44, 88, 77][i % 7]}})
    out = rt._summary(c)
    out.update(mode=mode, label={"live": "Live", "last": "Last match", "history": "Saved match"}[mode])
    return out


def enrich_state(s):
    if not s.get("realtime"):
        matches = s["recent"]["matches"]
        h = load("hist_" + matches[-1]["key"] + ".json")
        me = next((p for p in h["players"] if p["name"] == "DemoPlayer"), {})
        s["realtime"] = demo_realtime(h.get("guid"), me.get("team", 1), "last", 3000)
    highs = []
    for r in load("replays.json")["replays"][:10]:
        fn = os.path.join(DATA, "replay_" + r["id"] + ".json")
        if os.path.exists(fn):
            me = next((p for p in load(os.path.basename(fn))["players"] if p.get("is_me")), {})
            if me.get("air"):
                highs.append(float(me["air"].get("pct_high_air") or 0))
    if highs:
        s["live_air"] = {"mode": "empty", "trend": {
            "n": len(highs), "avg_high_air": round(sum(highs)/len(highs), 1),
            "best_high_air": max(highs)}}
    s["me"] = {"names": ["DemoPlayer"], "display": "DemoPlayer"}
    s["version"] = rl_version.__version__
    return s


def demo_replay3d(rid=None):
    """Generate a synthetic 3D replay using only the demo dataset's fictional players."""
    rid = rid or load("replay.json")["id"]
    if not safe(rid) or not os.path.exists(os.path.join(DATA, "replay_" + rid + ".json")):
        return None
    rp = load("replay_" + rid + ".json")
    players = [dict(idx=i, name=p["name"], team=p["team"], is_me=bool(p.get("is_me")),
                    **{k: p.get(k, 0) for k in ("goals", "assists", "saves", "shots", "score")})
               for i, p in enumerate(rp["players"])]
    duration = float(rp.get("duration_s") or 300)
    frames = []
    def pos(t, i=None):
        bx = 2450 * math.sin(t * .115) + 650 * math.sin(t * .31)
        by = 3400 * math.sin(t * .073 + .4) + 650 * math.sin(t * .19)
        bz = 94 + 920 * abs(math.sin(t * .16)) ** 2
        if i is None:
            return bx, by, bz
        p = players[i]
        direction = -1 if p["team"] == 0 else 1
        lag = t - .9 - .65 * i
        x = 2450 * math.sin(lag * .115) + 650 * math.sin(lag * .31)
        y = 3400 * math.sin(lag * .073 + .4) + 650 * math.sin(lag * .19)
        x += (i - (len(players)-1)/2) * 650 + 300 * math.cos(t * .09 + i)
        y += direction * (450 + 350 * (i % 2))
        z = 17
        if p.get("is_me") or i == 2:
            z += 720 * max(0, math.sin(t * .16 + i * .3)) ** 3
        return x, y, z
    # Use 2 fps for a compact synthetic demonstration.
    fps = 2.0
    t = 0.0
    while t <= duration:
        b = [int(round(v)) for v in pos(t)]
        cars = []
        for i in range(len(players)):
            x, y, z = pos(t, i)
            x2, y2, _ = pos(t + .1, i)
            yaw = int(round(math.degrees(math.atan2(y2-y, x2-x))))
            cars.append([i, int(x), int(y), int(z), yaw])
        frames.append([round(t, 2), b[0], b[1], b[2], cars])
        t += 1 / fps
    events = [{"t": g.get("time_s", 0), "type": "goal", "team": g.get("scorer_team", 0),
               "scorer": g.get("scorer", "?"), "label": "GOAL: " + g.get("scorer", "?")}
              for g in rp.get("goals", [])]
    return {"id": rid, "arena_name": rp.get("arena_name", ""), "date_display": rp.get("date_display", ""),
            "score": rp.get("score", [0, 0]), "result": rp.get("result"), "duration_s": duration,
            "fps": fps, "players": players, "events": events, "frames": frames}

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
        as_victory = bool(q.get("demo_victory") or ref.get("demo_victory"))
        try:
            if p in ("/", "/kiosk", "/kiosk/", "/kiosk.html"):
                with open(os.path.join(ROOT, "kiosk.html"), "rb") as f:
                    return self.send(f.read(), "text/html; charset=utf-8")
            if p == "/state":
                s = victory_state() if as_victory else (live_state() if as_live else load('state.json'))
                enrich_state(s)
                return self.send(s)
            if p == "/events":
                s = victory_state() if as_victory else (live_state() if as_live else load('state.json'))
                enrich_state(s)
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
                        h = load(f"hist_{key}.json")
                        me = next((p for p in h.get("players", []) if p.get("name") == "DemoPlayer"), {})
                        h["realtime"] = demo_realtime(key, me.get("team", 1), "history",
                                                      int((h.get("timeline") or {}).get("elapsed") or 300) * 10)
                        return self.send(h)
                    return self.send({"found": False}, code=404)
                if as_victory:
                    return self.send(victory_state()["timeline"])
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
            if p in ("/replay3d", "/replay3d/"):
                d3 = demo_replay3d((q.get("id") or [None])[0])
                if d3 is None:
                    return self.send({"error": "replay not found"}, code=404)
                return self.send(d3)
            if p.startswith("/static/"):
                fname = p[len("/static/"):]
                if fname in ("OrbitControls.js", "replay3d.js", "three.module.min.js"):
                    with open(os.path.join(ROOT, "static", fname), "rb") as f:
                        return self.send(f.read(), "application/javascript; charset=utf-8")
            if p.startswith("/sounds/"):
                fname = p[len("/sounds/"):]
                if fname and fname == os.path.basename(fname) and fname.endswith(".wav"):
                    fpath = os.path.join(ROOT, "sounds", fname)
                    if os.path.isfile(fpath):
                        with open(fpath, "rb") as f:
                            return self.send(f.read(), "audio/wav")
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
