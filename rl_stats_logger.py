#!/usr/bin/env python3
"""Rocket League Stats API logger.

Connects to the game's Stats API TCP socket (127.0.0.1:49123), reconnecting while it runs,
and writes per-match files under ~/rl-stats/:
  <time>_<guid>.jsonl        every event except UpdateState (plus compact state snapshots)
  <time>_<guid>.summary.txt  human-readable match summary
  index.jsonl                one line per finished/abandoned match
  logger.log                 connection log
"""
import json, os, socket, sys, time, datetime, signal, threading, random
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import rl_config
import rl_version
try:
    import rl_replay_3d
except Exception:
    rl_replay_3d = None
try:
    import rl_tts
except Exception:
    rl_tts = None
import rl_enrich
import rl_kiosk_data
import rl_replay_watcher
import rl_playstyle
import rl_realtime

HOST = rl_config.STATS_HOST
PORT = rl_config.STATS_PORT
OUT = rl_config.DATA_DIR
SNAPSHOT_EVERY = 5.0  # seconds between compact UpdateState snapshots

TEAM = {0: "Blue", 1: "Orange"}

def now():
    return datetime.datetime.now().astimezone()

def log(msg):
    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(OUT, "logger.log"), "a") as f:
        f.write(f"{now():%Y-%m-%d %H:%M:%S} {msg}\n")

class Decoder:
    """Incrementally splits a TCP stream into JSON objects."""
    def __init__(self):
        self.buf = ""
        self.dec = json.JSONDecoder()
    def feed(self, chunk):
        self.buf += chunk
        out = []
        while True:
            self.buf = self.buf.lstrip()
            if not self.buf:
                break
            try:
                obj, end = self.dec.raw_decode(self.buf)
            except json.JSONDecodeError:
                break
            out.append(obj)
            self.buf = self.buf[end:]
        return out

def norm(msg):
    data = msg.get("Data", {})
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except Exception:
            data = {"raw": data}
    return msg.get("Event", "?"), data if isinstance(data, dict) else {"value": data}

def pname(p):
    if not p:
        return None
    return p.get("Name")

def _is_valid_goal(d):
    sc = d.get("Scorer") or {}
    if not pname(sc):
        return False
    spd = d.get("GoalSpeed")
    if spd is not None and float(spd) <= 0.0:
        return False
    return True

def _goal_last_touch(d):
    blt = d.get("BallLastTouch") or {}
    pl = blt.get("Player") or {}
    lt_name = pname(pl)
    lt_team = pl.get("TeamNum")
    sc = d.get("Scorer") or {}
    sc_team = sc.get("TeamNum")
    own_goal = bool(lt_name and lt_team is not None and sc_team is not None and lt_team != sc_team)
    return lt_name, lt_team, own_goal

class Match:
    def __init__(self, guid):
        self.guid = guid or "noguid"
        self.start = now()
        stamp = self.start.strftime("%Y%m%d-%H%M%S")
        g = "".join(c for c in self.guid if c.isalnum())[:8] or "noguid"
        self.base = os.path.join(OUT, f"{stamp}_{g}")
        self.players = {}
        self.teams = {}
        self.score = {0: 0, 1: 0}
        self.goals = []
        self.saves = []
        self.demos = []
        self.ended = False
        self.winner = None
        self.arena = None
        self.playlist = None
        self.last_snapshot = 0.0
        self.ids = {}          # player name -> PrimaryId (platform|id|0)
        self.enrich = {}       # opponent name -> lookup result
        self.summary_reason = None
        try:
            self.own_rank = rl_enrich.own_rank_at(self.start)
        except Exception as e:
            self.own_rank = None
            log(f"own rank parse error: {e!r}")
        self.write("logger", {"note": "match file opened"})
        self._rank_from_events = False
        if self.own_rank:
            self.write("OwnRank", self.own_rank)

    def path(self, ext):
        return self.base + ext

    def write(self, event, data, ts=None):
        rec = {"ts": (ts or now()).isoformat(timespec="milliseconds"), "Event": event, "Data": data}
        with open(self.path(".jsonl"), "a") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    def see_player(self, name, team=None, **stats):
        if not name:
            return
        p = self.players.setdefault(name, {"name": name, "team": None})
        if team is not None:
            p["team"] = team
        for k, v in stats.items():
            if v is not None:
                p[k] = v

    def handle_state(self, d):
        game = d.get("Game") or {}
        for t in game.get("Teams") or []:
            tn = t.get("TeamNum")
            if tn is not None:
                self.teams[tn] = t.get("Name") or TEAM.get(tn, str(tn))
                if "Score" in t:
                    self.score[tn] = t["Score"]
        self.arena = game.get("Arena", self.arena)
        self.playlist = game.get("PlaylistId", self.playlist)
        for p in d.get("Players") or []:
            self.see_player(p.get("Name"), p.get("TeamNum"), score=p.get("Score"), goals=p.get("Goals"),
                            shots=p.get("Shots"), assists=p.get("Assists"), saves=p.get("Saves"),
                            demos=p.get("Demos"), touches=p.get("Touches"))
        t = time.time()
        if t - self.last_snapshot >= SNAPSHOT_EVERY:
            self.last_snapshot = t
            snap = {"score": {TEAM.get(k, k): v for k, v in self.score.items()},
                    "clock": game.get("TimeSeconds"), "overtime": game.get("bOvertime"),
                    "players": [{"name": p.get("Name"), "team": p.get("TeamNum"), "score": p.get("Score"),
                                 "boost": p.get("Boost"), "demos": p.get("Demos")} for p in d.get("Players") or []]}
            self.write("UpdateStateSnapshot", snap)

    def summary(self, reason, write_index=True):
        L = []
        L.append(f"Match {self.guid}")
        L.append(f"Started: {self.start:%Y-%m-%d %H:%M:%S}   Ended: {now():%Y-%m-%d %H:%M:%S} ({reason})")
        if self.arena: L.append(f"Arena: {self.arena}")
        if self.playlist is not None: L.append(f"PlaylistId: {self.playlist}")
        r = self.own_rank
        if r:
            line = f"Your rank: {r['tier_name']} (tier {r['tier']})"
            if r.get("mmr") is not None: line += f", matchmaking rating {r['mmr']:.2f}"
            if r.get("playlist"): line += f", {r['playlist']}"
            L.append(line)
            ch = r.get("change")
            if ch:
                bits = []
                if ch.get("tier"): bits.append(("promoted " if ch.get("promoted") else "demoted ") + ch["tier"])
                if ch.get("mmr_delta") is not None: bits.append(f"rating {'+' if ch['mmr_delta'] >= 0 else ''}{ch['mmr_delta']:.2f} since previous queue")
                if bits: L.append("Rank change: " + "; ".join(bits))
        t0 = self.teams.get(0, "Blue"); t1 = self.teams.get(1, "Orange")
        L.append(f"Final score: {t0} {self.score.get(0, 0)} - {self.score.get(1, 0)} {t1}")
        if self.winner is not None:
            L.append(f"Winner: {self.teams.get(self.winner, TEAM.get(self.winner, self.winner))}")
        L.append("")
        L.append("Players:")
        for p in sorted(self.players.values(), key=lambda x: (x.get("team") if x.get("team") is not None else 9, x["name"])):
            tn = p.get("team")
            team = self.teams.get(tn, TEAM.get(tn, "?")) if tn is not None else "?"
            L.append(f"  {p['name']:<24} {team:<7} score={p.get('score','?')} goals={p.get('goals','?')} "
                     f"assists={p.get('assists','?')} saves={p.get('saves','?')} shots={p.get('shots','?')} demos={p.get('demos','?')}")
            pid = self.ids.get(p["name"])
            if pid: L[-1] += f"  [{pid}]"
            e = self.enrich.get(p["name"])
            if e:
                rk = e.get("rank") or {}
                cr = e.get("creator") or {}
                rtxt = rk.get("rank") if rk.get("status") == "ok" else "unknown"
                if rk.get("status") == "ok" and rk.get("mmr") is not None: rtxt += f" (MMR {rk['mmr']})"
                extra = f"      opponent rank: {rtxt}"
                if rk.get("status") != "ok" and rk.get("note"): extra += f" ({rk['note']})"
                if cr.get("flag"): extra += "  ** CREATOR/STREAMER: " + "; ".join(cr.get("evidence") or []) + " **"
                else: extra += "  creator flag: no"
                L.append(extra)
            elif not is_me(p["name"], pid) and p["name"] not in self.enrich and ENRICHER is not None:
                L.append("      opponent rank: pending  creator flag: pending")
        L.append("")
        L.append("Goals:")
        for g in self.goals:
            s = f"  {g['time']}  {g['scorer']} ({g['team']})"
            if g.get("assister"): s += f", assist {g['assister']}"
            if g.get("speed") is not None: s += f"  [ball speed {g['speed']:.1f}]" if isinstance(g['speed'], (int, float)) else f"  [ball speed {g['speed']}]"
            if g.get("own_goal"): s += f"  [own goal / deflection by {g.get('last_touch')}]"
            elif g.get("last_touch") and g.get("last_touch") != g.get("scorer"): s += f"  [last touch {g.get('last_touch')}]"
            L.append(s)
        if not self.goals: L.append("  (none recorded)")
        L.append("Saves:")
        for s in self.saves: L.append(f"  {s['time']}  {s['player']}")
        if not self.saves: L.append("  (none recorded)")
        L.append("Demolitions:")
        for d in self.demos: L.append(f"  {d['time']}  {d['attacker']} demolished {d['victim']}")
        if not self.demos: L.append("  (none recorded)")
        with open(self.path(".summary.txt"), "w") as f:
            f.write("\n".join(L) + "\n")
        self.summary_reason = reason
        for n in list(self.players):
            if n not in self.enrich:
                request_enrich(self, n, self.ids.get(n))
        rec = {"start": self.start.isoformat(timespec="seconds"), "guid": self.guid,
               "reason": reason, "score": {self.teams.get(k, TEAM.get(k)): v for k, v in self.score.items()},
               "players": sorted(self.players), "file": os.path.basename(self.path(".jsonl"))}
        if self.own_rank:
            rec["own_rank"] = {k: self.own_rank.get(k) for k in ("tier", "tier_name", "mmr", "playlist", "change")}
        if self.ids:
            rec["player_ids"] = dict(self.ids)
        if self.enrich:
            rec["opponents"] = {n: {"rank": (e.get("rank") or {}).get("rank") if (e.get("rank") or {}).get("status") == "ok" else "unknown",
                                    "creator": bool((e.get("creator") or {}).get("flag")),
                                    "creator_evidence": (e.get("creator") or {}).get("evidence") or []}
                                for n, e in self.enrich.items()}
        if write_index:
            with open(os.path.join(OUT, "index.jsonl"), "a") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    def rewrite_summary(self):
        """Called when a background lookup finishes after the summary was written."""
        if self.summary_reason is None:
            return
        self.summary(self.summary_reason, write_index=False)
        try:
            ip = os.path.join(OUT, "index.jsonl")
            fname = os.path.basename(self.path(".jsonl"))
            with open(ip) as f:
                lines = f.readlines()
            out = []
            for ln in lines:
                try:
                    rec = json.loads(ln)
                except ValueError:
                    out.append(ln); continue
                if rec.get("file") == fname and rec.get("reason") == self.summary_reason and self.enrich:
                    rec["opponents"] = {n: {"rank": (e.get("rank") or {}).get("rank") if (e.get("rank") or {}).get("status") == "ok" else "unknown",
                                            "creator": bool((e.get("creator") or {}).get("flag")),
                                            "creator_evidence": (e.get("creator") or {}).get("evidence") or []}
                                        for n, e in self.enrich.items()}
                    ln = json.dumps(rec, ensure_ascii=False) + "\n"
                out.append(ln)
            tmp = ip + ".tmp"
            with open(tmp, "w") as f:
                f.writelines(out)
            os.replace(tmp, ip)
        except OSError:
            pass

RT = None
RT_LOCK = threading.Lock()

def realtime():
    global RT
    with RT_LOCK:
        if RT is None:
            RT = rl_realtime.Realtime(
                OUT, lambda: (set(ME_NAMES), set(ME_IDS)), log, persist=not REPLAY)
        return RT


class Logger:
    def __init__(self):
        self.match = None

    def close_match(self, reason):
        if not str(reason).startswith("new match"):
            try:
                realtime().finish()
            except Exception as e:
                log(f"realtime close error: {e!r}")
        if not str(reason).startswith("new match"):
            tl_close(reason)
        if self.match and not self.match.ended:
            self.match.ended = True
            self.match.summary(reason)
        self.match = None

    def ensure(self, guid):
        if self.match is None or (guid and self.match.guid not in (guid, "noguid")):
            if self.match is not None:
                self.close_match("new match started")
            self.match = Match(guid)
        elif guid and self.match.guid == "noguid":
            self.match.guid = guid
        return self.match

    def handle(self, msg):
        ev, d = norm(msg)
        try:
            realtime().handle(ev, d)
        except Exception as e:
            log(f"realtime update error: {e!r}")
        try:
            if ev == "UpdateState":
                live_update_state(d)
            else:
                live_event(ev, d)
        except Exception as e:
            log(f"live update error: {e!r}")
        try:
            if ev == "UpdateState":
                tl_state(d)
            elif ev != "UpdateStateSnapshot":
                tl_event(ev, d)
        except Exception as e:
            log(f"timeline error: {e!r}")
        guid = d.get("MatchGuid")
        ts = now()
        tstr = ts.strftime("%H:%M:%S")
        if ev == "MatchCreated":
            if self.match is not None:
                self.close_match("new match created")
            self.match = Match(guid)
        if self.match is None and ev in ("MatchDestroyed", "PodiumStart", "MatchEnded"):
            return  # trailing events after the match was already closed
        if ev == "UpdateStateSnapshot" and REPLAY:
            # Stored files keep compact snapshots instead of full UpdateState; rebuild score/stats from them on replay.
            m = self.ensure(guid)
            for k, v in (d.get("score") or {}).items():
                for tn in (0, 1):
                    if k == TEAM[tn] or k == m.teams.get(tn):
                        m.score[tn] = v
            for p in d.get("players") or []:
                m.see_player(p.get("name"), p.get("team"), score=p.get("score"), demos=p.get("demos"))
            return
        m = self.ensure(guid)
        # Stored events carry their original timestamp; use it so replays get the rank of that time.
        if not m._rank_from_events and isinstance(msg, dict) and msg.get("ts"):
            try:
                t0 = datetime.datetime.fromisoformat(msg["ts"])
                m._rank_from_events = True
                if abs((t0 - m.start).total_seconds()) > 120:
                    m.start = t0
                    m.own_rank = rl_enrich.own_rank_at(t0)
                    set_live_rank(m)
            except Exception:
                pass
        if LIVE.get("own_rank") is not m.own_rank:
            set_live_rank(m)
        if ev == "UpdateState":
            m.handle_state(d)
            for p in d.get("Players") or []:
                if p.get("Name") and p.get("Name") not in m.enrich:
                    request_enrich(m, p.get("Name"), p.get("PrimaryId"))
            return
        m.write(ev, d, ts)
        if ev == "PlayerJoined":
            m.see_player(d.get("PlayerName"))
            if d.get("PlayerName") and d.get("PrimaryId"):
                m.ids[d["PlayerName"]] = d["PrimaryId"]
            request_enrich(m, d.get("PlayerName"), d.get("PrimaryId"))
        elif ev == "GoalScored":
            if _is_valid_goal(d):
                sc = d.get("Scorer") or {}
                lt_name, lt_team, own_goal = _goal_last_touch(d)
                m.goals.append({"time": tstr, "scorer": pname(sc), "team": TEAM.get(sc.get("TeamNum"), sc.get("TeamNum")),
                                "assister": pname(d.get("Assister")), "speed": d.get("GoalSpeed"),
                                "last_touch": lt_name, "last_touch_team": lt_team, "own_goal": own_goal})
                m.see_player(pname(sc), sc.get("TeamNum"))
        elif ev == "StatfeedEvent":
            name = (d.get("EventName") or "")
            main = pname(d.get("MainTarget")); sec = pname(d.get("SecondaryTarget"))
            if name.lower().startswith("demol"):
                m.demos.append({"time": tstr, "attacker": main, "victim": sec})
            elif "save" in name.lower():
                m.saves.append({"time": tstr, "player": main})
        elif ev == "MatchEnded":
            m.winner = d.get("WinnerTeamNum")
            m.ended = True
            m.summary("MatchEnded")
            self.match = None
            threading.Thread(target=recompute_playstyle, args=("match_ended",), daemon=True).start()
        elif ev == "MatchDestroyed":
            if self.match is not None and not m.ended:
                self.close_match("left match (MatchDestroyed)")

# ---------------------------------------------------------------- live match timeline (kiosk Live chart)
# Timestamped events of the current match (goals, demos, shots, saves, assists) on the match clock.
# After MatchEnded the finished timeline stays available until the next match starts.
TL_LOCK = threading.Lock()
TL_KINDS = ("goal", "demo", "shot", "save", "assist")

def _tl_new():
    return {"guid": None, "started": None, "ended": False, "end_reason": None, "winner": None,
            "regulation": 300, "clock": None, "overtime": False, "elapsed": 0.0, "ot_elapsed": 0.0,
            "teams": {0: "Blue", 1: "Orange"}, "score": [0, 0], "players": {}, "events": [], "seq": 0,
            "last_save": {},
            "boost": {},        # player -> {"team": t, "samples": [[t, boost], ...]}
            "plastats": {},     # player -> latest touches/score from UpdateState
            "last_sample_wall": 0.0, "last_sample_t": None, "bInReplay": False}

TL = _tl_new()
TL_HAVE = [False]   # a match timeline exists (current or last finished)

def _tl_elapsed_locked():
    if TL["ended"]:
        return TL["elapsed"]
    c = TL["clock"]
    if c is None:
        return TL["elapsed"]
    if TL["overtime"]:
        e = TL["regulation"] + max(0.0, float(c))
    else:
        e = max(0.0, TL["regulation"] - float(c))
    return max(e, TL["elapsed"])

def tl_start(guid):
    global TL
    if TL_HAVE[0] and not REPLAY:
        tl_persist()  # keep the previous match (finished or abandoned) for the kiosk history
    with TL_LOCK:
        TL = _tl_new()
        TL["guid"] = guid or None
        TL["started"] = now().isoformat(timespec="seconds")
        TL_HAVE[0] = True

def tl_clock(clock, overtime, guid=None):
    """Track the match clock (regulation counts down from 300, overtime counts up from 0)."""
    if clock is None:
        return
    if not TL_HAVE[0]:
        tl_start(guid)
    with TL_LOCK:
        if TL["ended"]:
            return
        if guid and not TL["guid"]:
            TL["guid"] = guid
        try:
            c = float(clock)
        except (TypeError, ValueError):
            return
        if overtime:
            # the clock can reset to 0 right at the end of an overtime match; keep the last value then
            if c <= 0 and TL["ot_elapsed"] > 0:
                TL["overtime"] = True
                return
            TL["overtime"] = True
            TL["ot_elapsed"] = max(TL["ot_elapsed"], c)
            TL["clock"] = c
            TL["elapsed"] = max(TL["elapsed"], TL["regulation"] + c)
        else:
            if TL["overtime"]:
                return
            if c > TL["regulation"]:
                TL["regulation"] = int(c)
            TL["clock"] = c
            TL["elapsed"] = max(TL["elapsed"], TL["regulation"] - c)

def tl_state(d):
    game = d.get("Game") or {}
    guid = d.get("MatchGuid")
    if not TL_HAVE[0]:
        tl_start(guid)
    elif guid and TL["guid"] and guid != TL["guid"]:
        tl_start(guid)
    with TL_LOCK:
        if guid and not TL["guid"]:
            TL["guid"] = guid
        for t in game.get("Teams") or []:
            tn = t.get("TeamNum")
            if tn in (0, 1):
                TL["teams"][tn] = t.get("Name") or TEAM.get(tn)
                if not TL["ended"] and "Score" in t:
                    TL["score"][tn] = t["Score"]
        for p in d.get("Players") or []:
            if p.get("Name") and p.get("TeamNum") in (0, 1):
                TL["players"][p["Name"]] = p["TeamNum"]
    if "TimeSeconds" in game:
        tl_clock(game.get("TimeSeconds"), game.get("bOvertime"), guid)
    tl_sample(d)

def tl_sample(d):
    """About once per second: record each player's boost (and touches) on the match timeline."""
    game = d.get("Game") or {}
    players = d.get("Players") or []
    if not players:
        return
    w = time.time()
    with TL_LOCK:
        if not TL_HAVE[0] or TL["ended"]:
            return
        TL["bInReplay"] = bool(game.get("bReplay"))
        for p in players:
            n = p.get("Name")
            if n and p.get("TeamNum") in (0, 1):
                TL["plastats"][n] = {"team": p["TeamNum"], "touches": p.get("Touches"), "score": p.get("Score")}
        if w - TL["last_sample_wall"] < 0.95:
            return
        if game.get("bReplay"):
            return  # goal replay: boost is frozen / not meaningful
        t = round(_tl_elapsed_locked(), 1)
        if TL["last_sample_t"] is not None and t < TL["last_sample_t"]:
            return
        TL["last_sample_wall"] = w
        TL["last_sample_t"] = t
        for p in players:
            n = p.get("Name")
            if not n or p.get("TeamNum") not in (0, 1):
                continue
            b = p.get("Boost")
            rec = TL["boost"].setdefault(n, {"team": p["TeamNum"], "samples": []})
            rec["team"] = p["TeamNum"]
            if b is None:
                continue
            try:
                b = int(round(float(b)))
            except (TypeError, ValueError):
                continue
            if rec["samples"] and rec["samples"][-1][0] == t:
                rec["samples"][-1][1] = b
            else:
                rec["samples"].append([t, b])

def _boost_stats(samples):
    """Average boost, share of time at 0 / 100, and boost used / collected estimated from changes between samples."""
    if not samples:
        return None
    vals = [b for _, b in samples]
    n = len(vals)
    used = 0
    collected = 0
    resets = 0
    for (_, a), (_, b) in zip(samples, samples[1:]):
        if b < a:
            used += a - b
        elif b > a:
            if b == 33 and a < 33:
                resets += 1  # respawn / kickoff reset to 33
            else:
                collected += b - a
    return {"avg": round(sum(vals) / n, 1),
            "zero_pct": round(100.0 * sum(1 for v in vals if v <= 0) / n, 1),
            "full_pct": round(100.0 * sum(1 for v in vals if v >= 100) / n, 1),
            "used": used, "collected": collected, "samples": n}

def _tl_boost_locked():
    out = {}
    for n, rec in TL["boost"].items():
        sm = rec["samples"]
        out[n] = {"team": rec["team"], "samples": [list(x) for x in sm], "stats": _boost_stats(sm),
                  "touches": (TL["plastats"].get(n) or {}).get("touches")}
    for n, ps in TL["plastats"].items():
        if n not in out:
            out[n] = {"team": ps["team"], "samples": [], "stats": None, "touches": ps.get("touches")}
    teams = {}
    for tn in (0, 1):
        sts = [v["stats"] for v in out.values() if v["team"] == tn and v["stats"]]
        if sts:
            teams[str(tn)] = {"avg": round(sum(x["avg"] for x in sts) / len(sts), 1),
                              "zero_pct": round(sum(x["zero_pct"] for x in sts) / len(sts), 1),
                              "used": sum(x["used"] for x in sts), "collected": sum(x["collected"] for x in sts)}
        else:
            teams[str(tn)] = None
    return {"players": out, "teams": teams}

def _tl_team_of(name, fallback=None):
    if name and name in TL["players"]:
        return TL["players"][name]
    return fallback

def _tl_add(kind, team, player, victim=None, victim_team=None, extra=None):
    if team not in (0, 1):
        return
    TL["seq"] += 1
    ev = {"seq": TL["seq"], "t": round(_tl_elapsed_locked(), 1), "clock": TL["clock"], "ot": bool(TL["overtime"]),
          "wall": now().isoformat(timespec="milliseconds"), "kind": kind, "team": team, "player": player}
    if victim:
        ev["victim"] = victim
        ev["victim_team"] = victim_team
    if extra:
        ev.update(extra)
    TL["events"].append(ev)

def tl_event(ev, d):
    guid = d.get("MatchGuid")
    if ev == "MatchCreated":
        tl_start(guid)
        return
    if ev == "ClockUpdatedSeconds":
        tl_clock(d.get("TimeSeconds"), d.get("bOvertime"), guid)
        return
    save_tl = False
    if not TL_HAVE[0]:
        if ev in ("MatchDestroyed", "PodiumStart", "MatchEnded"):
            return
        tl_start(guid)
    with TL_LOCK:
        if guid and not TL["guid"]:
            TL["guid"] = guid
        if ev == "PlayerJoined":
            return
        if TL["ended"] and ev != "MatchEnded":
            if ev == "MatchDestroyed":
                return
            return
        if ev == "GoalScored":
            if not _is_valid_goal(d):
                return
            sc = d.get("Scorer") or {}
            lt_name, lt_team, own_goal = _goal_last_touch(d)
            team = sc.get("TeamNum")
            extra = {"speed": round(float(d.get("GoalSpeed") or 0) * 0.036, 1)}  # km/h
            if own_goal:
                extra["own_goal"] = True
                extra["last_touch"] = lt_name
            a = pname(d.get("Assister"))
            if a:
                extra["assister"] = a
            _tl_add("goal", team, pname(sc), extra=extra)
            if team in (0, 1):
                TL["score"][team] = TL["score"][team] + 1
        elif ev == "StatfeedEvent":
            name = (d.get("EventName") or "").lower()
            main = d.get("MainTarget") or {}
            sec = d.get("SecondaryTarget") or {}
            mn = pname(main)
            mt = main.get("TeamNum") if main.get("TeamNum") in (0, 1) else _tl_team_of(mn)
            if name.startswith("demol"):
                st = sec.get("TeamNum") if sec.get("TeamNum") in (0, 1) else _tl_team_of(pname(sec))
                _tl_add("demo", mt, mn, pname(sec), st)
            elif name == "shot":
                _tl_add("shot", mt, mn)
            elif name in ("save", "epicsave"):
                el = _tl_elapsed_locked()
                prev = TL["last_save"].get(mn)
                if name == "save" and prev is not None and abs(el - prev) <= 2.0:
                    return  # EpicSave already recorded for this save
                TL["last_save"][mn] = el
                _tl_add("save", mt, mn, extra={"epic": True} if name == "epicsave" else None)
            elif name == "assist":
                _tl_add("assist", mt, mn)
        elif ev == "MatchEnded":
            TL["elapsed"] = _tl_elapsed_locked()
            TL["ended"] = True
            TL["end_reason"] = "MatchEnded"
            w = d.get("WinnerTeamNum")
            TL["winner"] = w if w in (0, 1) else None
            save_tl = True
        elif ev == "MatchDestroyed":
            if not TL["ended"]:
                TL["elapsed"] = _tl_elapsed_locked()
                TL["ended"] = True
                TL["end_reason"] = "left match"
                save_tl = True
    if save_tl:
        tl_persist()

def tl_close(reason):
    with TL_LOCK:
        if TL_HAVE[0] and not TL["ended"]:
            TL["elapsed"] = _tl_elapsed_locked()
            TL["ended"] = True
            TL["end_reason"] = reason
    if TL_HAVE[0]:
        tl_persist()

def timeline_snapshot():
    with TL_LOCK:
        if not TL_HAVE[0]:
            return {"available": False, "events": [], "elapsed": 0, "regulation": 300, "overtime": False,
                    "ended": False, "totals": {k: [0, 0] for k in TL_KINDS}}
        totals = {k: [0, 0] for k in TL_KINDS}
        for e in TL["events"]:
            if e["kind"] in totals and e["team"] in (0, 1):
                totals[e["kind"]][e["team"]] += 1
        elapsed = _tl_elapsed_locked()
        end = max(float(TL["regulation"]), elapsed, TL["regulation"] + TL["ot_elapsed"])
        return {
            "available": True,
            "guid": TL["guid"],
            "started": TL["started"],
            "ended": TL["ended"],
            "end_reason": TL["end_reason"],
            "winner": TL["winner"],
            "regulation": TL["regulation"],
            "clock": TL["clock"],
            "overtime": TL["overtime"],
            "elapsed": round(elapsed, 1),
            "duration": round(end, 1),
            "teams": {"0": TL["teams"][0], "1": TL["teams"][1]},
            "score": list(TL["score"]),
            "totals": totals,
            "events": [dict(e) for e in TL["events"]],
            "boost": _tl_boost_locked(),
        }

# ---------------------------------------------------------------- rank / creator enrichment
REPLAY = False
ME_NAMES = rl_config.ME_NAMES
ME_IDS = rl_config.ME_IDS
ME_DISPLAY = rl_config.ME_DISPLAY
ENRICHER = None
REPLAY_WATCHER = None
PLAYSTYLE_LOCK = threading.Lock()
PLAYSTYLE_CACHE = None

def recompute_playstyle(reason=""):
    global PLAYSTYLE_CACHE
    try:
        with PLAYSTYLE_LOCK:
            res = rl_playstyle.write_playstyle_json(
                OUT,
                player_names=ME_NAMES,
                player_ids=ME_IDS,
                player_display=ME_DISPLAY,
            )
            PLAYSTYLE_CACHE = res
        if reason:
            log(f"playstyle updated ({reason}): hash={res['input_hash'][:12]} replays={res['sample']['replays']}")
        return res
    except Exception as e:
        log(f"playstyle update error ({reason}): {e!r}")
        return PLAYSTYLE_CACHE

def get_playstyle():
    global PLAYSTYLE_CACHE
    with PLAYSTYLE_LOCK:
        if PLAYSTYLE_CACHE is not None:
            return PLAYSTYLE_CACHE
    path = os.path.join(OUT, "playstyle.json")
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        with PLAYSTYLE_LOCK:
            PLAYSTYLE_CACHE = data
        return data
    except (OSError, json.JSONDecodeError):
        return recompute_playstyle("on_demand")
ENRICH_LOCK = threading.Lock()
MATCHES = {}   # match base path -> Match (for late lookup results)

def is_me(name, pid=None):
    return (name in ME_NAMES) or (pid in ME_IDS) or (name or "").startswith("***")

def request_enrich(m, name, pid=None):
    if ENRICHER is None or not name or is_me(name, pid):
        return
    MATCHES[m.base] = m
    pl = None
    if m.own_rank and m.own_rank.get("playlists"):
        pl = m.own_rank["playlists"][0]
    ENRICHER.submit(m.base, name, pid or m.ids.get(name), pl)

def on_enrich(base, name, result):
    m = MATCHES.get(base)
    if m is None:
        return
    with ENRICH_LOCK:
        m.enrich[name] = result
        m.write("OpponentInfo", result)
        if m.summary_reason is not None:
            m.rewrite_summary()
    with LIVE_LOCK:
        LIVE.setdefault("opponents", {})[name] = live_opponent(result)
    push(force=True)

def live_opponent(result):
    rk = result.get("rank") or {}
    cr = result.get("creator") or {}
    return {"rank": rk.get("rank") if rk.get("status") == "ok" else "unknown",
            "mmr": rk.get("mmr") if rk.get("status") == "ok" else None,
            "creator": bool(cr.get("flag")), "evidence": cr.get("evidence") or []}

def set_live_rank(m):
    with LIVE_LOCK:
        LIVE["own_rank"] = m.own_rank
        LIVE["opponents"] = {n: live_opponent(e) for n, e in m.enrich.items()}

# ---------------------------------------------------------------- live scoreboard
import threading, queue, glob, ipaddress, html
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

WEB_PORT = rl_config.WEB_PORT
WEB_BIND = rl_config.WEB_BIND
LAN_NETS = [ipaddress.ip_network(n) for n in rl_config.WEB_ALLOW]

LIVE = {
    "connected": False,
    "in_match": False,
    "guid": None,
    "teams": {0: {"name": "Blue", "score": 0}, 1: {"name": "Orange", "score": 0}},
    "clock": None, "overtime": False, "arena": None,
    "players": [],
    "last_event": "",
    "last_event_ts": None,
    "winner": None,
    "own_rank": None,
    "opponents": {},
    "playlist": None,
    "toast": None,
}
TOAST_SEQ = [0]

def set_toast(kind, title, sub="", team=None, ms=2600):
    TOAST_SEQ[0] += 1
    with LIVE_LOCK:
        LIVE["toast"] = {"seq": TOAST_SEQ[0], "kind": kind, "title": title, "sub": sub, "team": team,
                         "ms": ms, "ts": time.time()}
LIVE_LOCK = threading.Lock()
SUBS = []
SUBS_LOCK = threading.Lock()
_last_push = [0.0]

def last_summary():
    files = sorted(glob.glob(os.path.join(OUT, "*.summary.txt")))
    if not files:
        return None
    try:
        with open(files[-1]) as f:
            return {"file": os.path.basename(files[-1]), "text": f.read()}
    except OSError:
        return None

# ---------------------------------------------------------------- recent results (kiosk Live W/L trend strip)
_RECENT_CACHE = {"sig": None, "data": None}
_RECENT_LOCK = threading.Lock()

def recent_results(n=15):
    """Last n logged matches with a result for the local player, oldest first, plus W-L tally and current streak."""
    sig = _h2h_sig()
    with _RECENT_LOCK:
        if _RECENT_CACHE["sig"] == sig and _RECENT_CACHE["data"] is not None:
            return _RECENT_CACHE["data"]
    try:
        ms = [m for m in rl_kiosk_data.collect_matches(OUT) if m.get("result") in ("W", "L")]
    except Exception as e:
        log(f"recent results error: {e!r}")
        return _RECENT_CACHE["data"] or {"matches": [], "wins": 0, "losses": 0, "streak": None}
    out = []
    for m in ms[-n:]:
        gf, ga = rl_kiosk_data._my_score(m)
        out.append({"start": m["start"], "time": m.get("time"), "result": m["result"],
                    "score": f"{gf}\u2013{ga}", "gf": gf, "ga": ga,
                    "playlist": m.get("playlist"), "completed": m.get("completed")})
    wins = sum(1 for m in out if m["result"] == "W")
    streak = None
    if out:
        k = out[-1]["result"]
        c = 0
        for m in reversed(out):
            if m["result"] != k:
                break
            c += 1
        streak = {"result": k, "count": c}
    data = {"matches": out, "wins": wins, "losses": len(out) - wins, "streak": streak, "total_logged": len(ms)}
    with _RECENT_LOCK:
        _RECENT_CACHE.update(sig=sig, data=data)
    return data

# ---------------- Live player air/positioning tracker (from BallHit) + sound/callout state
LIVE_AIR_LOCK = threading.Lock()
LIVE_AIR_ACC = {
    "touches": 0, "ground": 0, "low_air": 0, "high_air": 0,
    "def3": 0, "mid3": 0, "off3": 0, "own_half": 0, "opp_half": 0,
    "spd_slow": 0, "spd_fast": 0, "spd_hard": 0, "spd_sum": 0.0, "spd_n": 0,
}
_AIR_TREND_CACHE = {"sig": None, "data": None}
_MY_DEMO_TIMES = []
_MY_DEMO_COUNT = 0
_DEMO_CLIP_ROT = ["annihilated", "denied", "dominated"]
_LAST_MATCH_ENDED_TS = 0.0
SOUND_EVENT = None
END_CALLOUT = None
_REPLAY3D_LOCK = threading.Lock()
STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
SOUNDS_DIR = rl_config.SOUNDS_DIR


def _reset_live_air():
    global _MY_DEMO_COUNT
    with LIVE_AIR_LOCK:
        for k in LIVE_AIR_ACC:
            LIVE_AIR_ACC[k] = 0.0 if isinstance(LIVE_AIR_ACC[k], float) else 0
        _MY_DEMO_TIMES.clear()
        _MY_DEMO_COUNT = 0


def _record_live_ball_hit(d):
    ps = d.get("Players") or []
    me_p = next((p for p in ps if is_me(p.get("Name"))), None)
    if not me_p:
        return
    ball = d.get("Ball") or {}
    loc = ball.get("Location") or {}
    if loc.get("Z") is None or loc.get("Y") is None:
        return
    z = float(loc["Z"])
    y = float(loc["Y"])
    team = me_p.get("TeamNum")
    if team == 1:
        y = -y
    spd = ball.get("PostHitSpeed")
    with LIVE_AIR_LOCK:
        LIVE_AIR_ACC["touches"] += 1
        if z < 140.0:
            LIVE_AIR_ACC["ground"] += 1
        elif z < 642.0:
            LIVE_AIR_ACC["low_air"] += 1
        else:
            LIVE_AIR_ACC["high_air"] += 1
        if y < -1706.67:
            LIVE_AIR_ACC["def3"] += 1
        elif y <= 1706.67:
            LIVE_AIR_ACC["mid3"] += 1
        else:
            LIVE_AIR_ACC["off3"] += 1
        if y < 0.0:
            LIVE_AIR_ACC["own_half"] += 1
        else:
            LIVE_AIR_ACC["opp_half"] += 1
        if spd is not None:
            s = float(spd)
            LIVE_AIR_ACC["spd_sum"] += s
            LIVE_AIR_ACC["spd_n"] += 1
            if s < 50.0:
                LIVE_AIR_ACC["spd_slow"] += 1
            elif s < 85.0:
                LIVE_AIR_ACC["spd_fast"] += 1
            else:
                LIVE_AIR_ACC["spd_hard"] += 1


def _get_air_trend_and_latest():
    if REPLAY_WATCHER is None:
        return None, None
    try:
        ridx = REPLAY_WATCHER.list_replays()
        recs = ridx.get("replays") or []
    except Exception:
        return None, None
    sig = (len(recs), recs[0]["id"] if recs else None)
    if _AIR_TREND_CACHE["sig"] == sig and _AIR_TREND_CACHE["data"] is not None:
        return _AIR_TREND_CACHE["data"]
    ha_vals, la_vals, gr_vals = [], [], []
    latest_rec = None
    for r in recs[:10]:
        full = REPLAY_WATCHER.get_replay(r["id"])
        if not full:
            continue
        if latest_rec is None:
            latest_rec = full
        me = next((p for p in (full.get("players") or []) if p.get("is_me")), None)
        if me and me.get("air"):
            a = me["air"]
            ha_vals.append(float(a.get("pct_high_air") or 0.0))
            la_vals.append(float(a.get("pct_low_air") or 0.0))
            gr_vals.append(float(a.get("pct_ground") or 0.0))
    trend = None
    if ha_vals:
        trend = {
            "n": len(ha_vals),
            "avg_high_air": round(sum(ha_vals) / len(ha_vals), 1),
            "avg_low_air": round(sum(la_vals) / len(la_vals), 1),
            "avg_ground": round(sum(gr_vals) / len(gr_vals), 1),
            "best_high_air": round(max(ha_vals), 1),
        }
    _AIR_TREND_CACHE["sig"] = sig
    _AIR_TREND_CACHE["data"] = (trend, latest_rec)
    return trend, latest_rec


def _live_air_snapshot(in_match):
    trend, latest_rp = _get_air_trend_and_latest()
    with LIVE_AIR_LOCK:
        acc = dict(LIVE_AIR_ACC)
    if in_match and acc["touches"] >= 1:
        n = max(1, acc["touches"])
        sn = max(1, acc["spd_n"])
        return {
            "mode": "live_touches",
            "label": f"Live · {acc['touches']} ball touch{'es' if acc['touches'] != 1 else ''}",
            "touches": acc["touches"],
            "air": {
                "pct_ground": round(100.0 * acc["ground"] / n, 1),
                "pct_low_air": round(100.0 * acc["low_air"] / n, 1),
                "pct_high_air": round(100.0 * acc["high_air"] / n, 1),
            },
            "positioning": {
                "pct_def_third": round(100.0 * acc["def3"] / n, 1),
                "pct_mid_third": round(100.0 * acc["mid3"] / n, 1),
                "pct_off_third": round(100.0 * acc["off3"] / n, 1),
                "pct_own_half": round(100.0 * acc["own_half"] / n, 1),
                "pct_opp_half": round(100.0 * acc["opp_half"] / n, 1),
            },
            "ball_speed": {
                "pct_slow": round(100.0 * acc["spd_slow"] / sn, 1) if acc["spd_n"] else 0.0,
                "pct_fast": round(100.0 * acc["spd_fast"] / sn, 1) if acc["spd_n"] else 0.0,
                "pct_hard": round(100.0 * acc["spd_hard"] / sn, 1) if acc["spd_n"] else 0.0,
                "avg_kmh": round(acc["spd_sum"] / sn, 1) if acc["spd_n"] else 0.0,
            },
            "trend": trend,
        }
    if latest_rp:
        me = next((p for p in (latest_rp.get("players") or []) if p.get("is_me")), None)
        if me:
            spd = me.get("speed") or {}
            return {
                "mode": "latest_replay",
                "label": f"Latest replay · {latest_rp.get('date_display') or ''}".strip(" ·"),
                "replay_id": latest_rp.get("id"),
                "touches": me.get("touches") or 0,
                "air": me.get("air") or {},
                "positioning": me.get("positioning") or {},
                "speed": spd,
                "trend": trend,
            }
    return {"mode": "empty", "label": "No replay or live touches yet", "trend": trend}


def _trigger_demo_sound(attacker, victim):
    global SOUND_EVENT, _MY_DEMO_COUNT
    now_t = time.time()
    clip = None
    label = None
    if is_me(attacker):
        with LIVE_AIR_LOCK:
            _MY_DEMO_COUNT += 1
            _MY_DEMO_TIMES.append(now_t)
            recent = [t for t in _MY_DEMO_TIMES if (now_t - t) <= 15.0]
            _MY_DEMO_TIMES[:] = recent
            cnt = _MY_DEMO_COUNT
        roll = random.random()
        if roll < 0.20:
            clip, label = "babality", ANNOUNCER_LABELS["babality"]
        elif roll < 0.35:
            clip, label = "annihilated", "ANNIHILATED!"
        else:
            clip, label = "fatality", ANNOUNCER_LABELS["fatality"]
    elif is_me(victim):
        clip, label = "humiliation", "HUMILIATION!"
    if clip:
        _ann_record({
            "id": int(now_t * 1000),
            "ts": now().strftime("%H:%M:%S"),
            "clip": clip,
            "label": label,
            "attacker": attacker,
            "victim": victim,
            "announcer": clip in ANNOUNCER_LABELS,
        })



# ---------------- v1.2.0: generated announcer callouts
ANNOUNCER_LABELS = {
    "flawless_victory": "FLAWLESS VICTORY",
    "fatality": "FATALITY",
    "babality": "BABALITY",
    "finish_him": "FINISH HIM!",
    "toasty": "TOASTY!",
}
ANNOUNCER_EVENTS = []
_ANNOUNCER_LAST_ID = 0

def _ann_new(guid=None, active=False, full=False):
    return {"guid": guid or None, "active": active, "full": full, "ended": False,
            "team": None, "score": {0: 0, 1: 0}, "goals": {0: 0, 1: 0},
            "clock": None, "overtime": False, "finish": False, "replay": False}

ANN = _ann_new()

def _ann_record(event):
    global SOUND_EVENT, _ANNOUNCER_LAST_ID
    event = dict(event)
    _ANNOUNCER_LAST_ID = max(int(event.get("id") or time.time() * 1000), _ANNOUNCER_LAST_ID + 1)
    event["id"] = _ANNOUNCER_LAST_ID
    SOUND_EVENT = event
    ANNOUNCER_EVENTS.append(event)
    del ANNOUNCER_EVENTS[:-20]
    return event

def _ann_make(clip):
    n = time.time()
    return {"id": int(n * 1000), "ts": now().strftime("%H:%M:%S"),
            "clip": clip, "label": ANNOUNCER_LABELS[clip], "announcer": True}

def _ann_emit(clip):
    if ANNOUNCER_LABELS.get(clip):
        _ann_record(_ann_make(clip))

def _ann_track(guid):
    global ANN
    if guid and ANN["guid"] and guid != ANN["guid"]:
        ANN = _ann_new(guid, active=True)
    elif not ANN["active"] and not ANN["ended"]:
        ANN["active"] = True
    if guid and not ANN["guid"]:
        ANN["guid"] = guid

def _ann_finish():
    if not ANN["active"] or ANN["ended"] or ANN["finish"] or ANN["replay"]:
        return
    team = ANN["team"]
    c = ANN["clock"]
    if team not in (0, 1) or c is None or ANN["overtime"]:
        return
    try:
        c = float(c)
    except (TypeError, ValueError):
        return
    if 0 <= c <= 30 and ANN["score"][team] > ANN["score"][1 - team]:
        ANN["finish"] = True
        _ann_emit("finish_him")

def _ann_state(d):
    _ann_track(d.get("MatchGuid"))
    if ANN["ended"]:
        return
    game = d.get("Game") or {}
    ANN["replay"] = bool(game.get("bReplay"))
    if ANN["replay"]:
        return
    for t in game.get("Teams") or []:
        tn = t.get("TeamNum")
        if tn in (0, 1) and "Score" in t:
            score = int(t.get("Score") or 0)
            if ANN["full"]:
                score = max(score, ANN["goals"][tn])
            ANN["score"][tn] = score
    for p in d.get("Players") or []:
        if is_me(p.get("Name")) and p.get("TeamNum") in (0, 1):
            ANN["team"] = p["TeamNum"]
            break
    if "TimeSeconds" in game:
        ANN["clock"] = game.get("TimeSeconds")
    if "bOvertime" in game:
        ANN["overtime"] = bool(game.get("bOvertime"))
    _ann_finish()

def _ann_goal(d):
    if ANN["ended"]:
        return
    _ann_track(d.get("MatchGuid"))
    sc = d.get("Scorer") or {}
    team = sc.get("TeamNum")
    if team in (0, 1):
        ANN["goals"][team] += 1
        if ANN["full"]:
            ANN["score"][team] = max(ANN["score"][team], ANN["goals"][team])
        else:
            ANN["score"][team] += 1
    _, _, own_goal = _goal_last_touch(d)
    if is_me(pname(sc)) and pname(sc) and not own_goal:
        if random.random() < 0.10:
            _ann_emit("toasty")
    _ann_finish()

def _ann_end(d):
    global ANN
    guid = d.get("MatchGuid")
    if guid and ANN["guid"] and guid != ANN["guid"]:
        # Do not produce a result for a different match.
        return None
    if ANN["ended"]:
        return None
    ANN["ended"] = True
    ANN["active"] = False
    team = ANN["team"]
    winner = d.get("WinnerTeamNum")
    if team not in (0, 1) or winner not in (0, 1) or winner != team:
        return None
    mine, theirs = ANN["score"][team], ANN["score"][1 - team]
    if mine <= theirs:
        return None
    if theirs == 0:
        return _ann_make("flawless_victory")
    if mine - theirs >= 4:
        return _ann_make("babality")
    return None


def _trigger_end_callout(replay=None, victory=None):
    global END_CALLOUT
    if rl_tts is None and victory is None:
        return
    if rl_tts is not None:
        trend, _ = _get_air_trend_and_latest()
        avg10 = trend["avg_high_air"] if trend else None
        if replay is not None:
            callout = rl_tts.build_end_callout(replay=replay, air_avg_10=avg10)
        else:
            with LIVE_LOCK:
                st = json.loads(json.dumps(LIVE))
            st["live_air"] = _live_air_snapshot(True)
            callout = rl_tts.build_end_callout(live_state=st, air_avg_10=avg10)
    else:
        team = ANN["team"]
        callout = {"id": int(time.time() * 1000), "result": "W",
                   "score": [ANN["score"][0], ANN["score"][1]], "source": "live",
                   "weaknesses": [], "positive": "", "speech_text": ""}
    if victory:
        callout = dict(callout)
        callout["announcer"] = victory
    END_CALLOUT = callout
    push(force=True)

def live_snapshot():
    with LIVE_LOCK:
        d = json.loads(json.dumps(LIVE))
    d["me"] = {"names": sorted(ME_NAMES), "display": ME_DISPLAY}
    d["version"] = rl_version.__version__
    d["last_summary"] = last_summary()
    d["timeline"] = timeline_snapshot()
    d["recent"] = recent_results()
    d["server_time"] = now().isoformat(timespec="seconds")
    d["arena_name"] = rl_kiosk_data.arena_name(d.get("arena"))
    pl = d.get("playlist")
    if pl is None and d.get("own_rank") and d["own_rank"].get("playlists"):
        pl = d["own_rank"]["playlists"][0]
    d["playlist_name"] = rl_kiosk_data.playlist_name(pl)
    d["session"] = session_cached()
    d["h2h"] = h2h_cached()[1]
    d["live_air"] = _live_air_snapshot(bool(d.get("in_match")))
    d["realtime"] = realtime().snapshot()
    d["field_probe"] = realtime().probe_snapshot()
    d["sound_event"] = SOUND_EVENT
    d["sound_events"] = list(ANNOUNCER_EVENTS)
    d["end_callout"] = END_CALLOUT
    if REPLAY_WATCHER is not None:
        try:
            ridx = REPLAY_WATCHER.list_replays()
            recs = ridx.get("replays") or []
            d["replays_meta"] = {
                "count": ridx.get("count", 0),
                "latest_id": recs[0]["id"] if recs else None,
                "latest_guid": recs[0].get("match_guid") if recs else None,
                "latest_date": recs[0].get("date") if recs else None,
                "guids": {r["match_guid"]: r["id"] for r in recs if r.get("match_guid")},
                "by_start": {(r["linked_match"]["start"][:19].replace("T", " ")): r["id"] for r in recs if (r.get("linked_match") or {}).get("start")},
            }
        except Exception:
            d["replays_meta"] = None
    return d

_SESSION_CACHE = {"t": 0.0, "data": None, "busy": False}
_SESSION_LOCK = threading.Lock()

def _session_refresh():
    try:
        data = rl_kiosk_data.session(OUT)
        with _SESSION_LOCK:
            _SESSION_CACHE["data"] = data
            _SESSION_CACHE["t"] = time.time()
    except Exception as e:
        log(f"session compute error: {e!r}")
    finally:
        with _SESSION_LOCK:
            _SESSION_CACHE["busy"] = False

def session_cached(max_age=10.0):
    """Return cached session data; recompute in the background so the Stats API loop never waits on disk."""
    with _SESSION_LOCK:
        data = _SESSION_CACHE["data"]
        stale = time.time() - _SESSION_CACHE["t"] > max_age
        if stale and not _SESSION_CACHE["busy"]:
            _SESSION_CACHE["busy"] = True
            threading.Thread(target=_session_refresh, daemon=True).start()
    return data

_H2H_CACHE = {"sig": None, "data": None, "pub": None}
_H2H_LOCK = threading.Lock()

def _h2h_sig():
    sig = []
    for p in sorted(glob.glob(os.path.join(OUT, "2*.summary.txt")) + glob.glob(os.path.join(OUT, "2*.jsonl"))):
        try:
            st = os.stat(p)
            sig.append((p, st.st_mtime_ns, st.st_size))
        except OSError:
            pass
    return tuple(sig)

def h2h_cached():
    """Head-to-head history; recomputed only when the logged match files change."""
    sig = _h2h_sig()
    with _H2H_LOCK:
        if _H2H_CACHE["sig"] == sig and _H2H_CACHE["data"] is not None:
            return _H2H_CACHE["data"], _H2H_CACHE["pub"]
    try:
        data = rl_kiosk_data.head_to_head(OUT)
        pub = rl_kiosk_data.h2h_public(data)
    except Exception as e:
        log(f"h2h compute error: {e!r}")
        return None, None
    with _H2H_LOCK:
        _H2H_CACHE.update(sig=sig, data=data, pub=pub)
    return data, pub

def push(force=False):
    t = time.time()
    if not force and t - _last_push[0] < 0.2:
        return
    _last_push[0] = t
    payload = json.dumps(live_snapshot(), ensure_ascii=False)
    with SUBS_LOCK:
        for q in list(SUBS):
            try:
                q.put_nowait(payload)
            except queue.Full:
                pass

def set_event(text):
    with LIVE_LOCK:
        LIVE["last_event"] = text
        LIVE["last_event_ts"] = now().strftime("%H:%M:%S")

def live_update_state(d):
    game = d.get("Game") or {}
    with LIVE_LOCK:
        LIVE["in_match"] = True
        if d.get("MatchGuid"):
            LIVE["guid"] = d.get("MatchGuid")
        for t in game.get("Teams") or []:
            tn = t.get("TeamNum")
            if tn in (0, 1):
                LIVE["teams"][tn] = {"name": t.get("Name") or TEAM.get(tn), "score": t.get("Score", 0)}
        if "TimeSeconds" in game:
            LIVE["clock"] = game.get("TimeSeconds")
        LIVE["overtime"] = bool(game.get("bOvertime"))
        LIVE["arena"] = game.get("Arena", LIVE["arena"])
        if game.get("PlaylistId") is not None:
            LIVE["playlist"] = game.get("PlaylistId")
        if game.get("bHasWinner") and game.get("Winner"):
            LIVE["winner"] = game.get("Winner")
        LIVE["players"] = [{
            "name": p.get("Name"), "team": p.get("TeamNum"), "score": p.get("Score", 0),
            "goals": p.get("Goals", 0), "assists": p.get("Assists", 0), "saves": p.get("Saves", 0),
            "shots": p.get("Shots", 0), "demos": p.get("Demos", 0), "boost": p.get("Boost"),
            "touches": p.get("Touches"),
        } for p in d.get("Players") or []]
    try:
        _ann_state(d)
    except Exception as e:
        log(f"announcer state error: {e!r}")
    push()

def live_event(ev, d):
    global ANN
    if ev == "MatchCreated":
        ANN = _ann_new(d.get("MatchGuid"), active=True, full=True)
    if ev == "MatchCreated":
        with LIVE_LOCK:
            LIVE["in_match"] = True
            LIVE["winner"] = None
            LIVE["guid"] = d.get("MatchGuid")
            LIVE["teams"] = {0: {"name": "Blue", "score": 0}, 1: {"name": "Orange", "score": 0}}
            LIVE["players"] = []
        set_event("Match created")
    elif ev == "GoalScored":
        if not _is_valid_goal(d):
            return
        sc = d.get("Scorer") or {}
        a = pname(d.get("Assister"))
        lt_name, _, own_goal = _goal_last_touch(d)
        sub = (pname(sc) or "") + (f"  (assist {a})" if a else "")
        if own_goal:
            sub += f"  [OG: {lt_name}]"
        set_toast("goal", "GOAL!", sub, sc.get("TeamNum"))
        set_event(f"GOAL! {sub}")
        _ann_goal(d)
    elif ev == "StatfeedEvent":
        name = (d.get("EventName") or "")
        main = pname(d.get("MainTarget")); sec = pname(d.get("SecondaryTarget"))
        if name.lower().startswith("demol"):
            set_toast("demo", "DEMO!", f"{main} demolished {sec}", (d.get("MainTarget") or {}).get("TeamNum"), 2200)
            _trigger_demo_sound(main, sec)
            set_event(f"DEMO: {main} demolished {sec}")
        elif name.lower() == "epicsave":
            set_toast("epic", "EPIC SAVE!", main or "", (d.get("MainTarget") or {}).get("TeamNum"), 2400)
            set_event(f"EPIC SAVE by {main}")
        elif "save" in name.lower():
            set_toast("save", "SAVE!", main or "", (d.get("MainTarget") or {}).get("TeamNum"), 2000)
            set_event(f"SAVE by {main}")
        else:
            set_event(f"{d.get('Type') or name}: {main}")
    elif ev == "PlayerJoined":
        set_event(f"{d.get('PlayerName')} joined")
    elif ev == "PlayerLeft":
        set_event(f"{d.get('PlayerName')} left")
    elif ev == "ClockUpdatedSeconds":
        _ann_track(d.get("MatchGuid"))
        if not ANN["ended"]:
            ANN["clock"] = d.get("TimeSeconds")
            ANN["overtime"] = bool(d.get("bOvertime"))
            _ann_finish()
    elif ev == "MatchEnded":
        if ANN["ended"]:
            return
        victory = _ann_end(d)
        ANN["ended"] = True
        ANN["active"] = False
        w = d.get("WinnerTeamNum")
        with LIVE_LOCK:
            if w in (0, 1):
                LIVE["winner"] = LIVE["teams"].get(w, {}).get("name")
            s = LIVE["teams"]
            txt = f"MATCH OVER: {s[0]['name']} {s[0]['score']} - {s[1]['score']} {s[1]['name']}"
        set_event(txt)
        global _LAST_MATCH_ENDED_TS
        _LAST_MATCH_ENDED_TS = time.time()
        _trigger_end_callout(victory=victory)
        with LIVE_LOCK:
            me = next((p for p in LIVE["players"] if is_me(p.get("name"))), None)
            t0, t1 = LIVE["teams"][0]["score"], LIVE["teams"][1]["score"]
        if me is not None and me.get("team") in (0, 1) and w in (0, 1):
            won = me["team"] == w
            mine, theirs = (t0, t1) if me["team"] == 0 else (t1, t0)
            set_toast("win" if won else "loss", "VICTORY" if won else "DEFEAT", f"{mine} - {theirs}", None, 6000)
        else:
            set_toast("goal", "MATCH OVER", txt.replace("MATCH OVER: ", ""), None, 5000)
    elif ev == "MatchDestroyed":
        ANN["active"] = False
        ANN["ended"] = True
        with LIVE_LOCK:
            LIVE["in_match"] = False
    push(force=True)

PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Rocket League live</title>
<style>
 html,body{margin:0;height:100%;background:#0b0d12;color:#f2f2f2;font-family:system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;overflow:hidden}
 #wrap{display:flex;flex-direction:column;height:100vh;padding:1.5vh 2vw;box-sizing:border-box}
 #app{display:flex;flex-direction:column;height:100%}
 .score{display:flex;align-items:center;justify-content:space-between;gap:2vw}
 .team{flex:1;text-align:center;border-radius:2vh;padding:1.5vh 1vw}
 .blue{background:linear-gradient(180deg,#0d47a1,#062a63)} .orange{background:linear-gradient(180deg,#e65100,#8a3100)}
 .tname{font-size:6vh;font-weight:700;text-transform:uppercase;letter-spacing:.05em}
 .tscore{font-size:26vh;font-weight:900;line-height:1}
 .mid{width:22vw;text-align:center}
 .clock{font-size:14vh;font-weight:800;font-variant-numeric:tabular-nums}
 .ot{font-size:4vh;color:#ffd54f;font-weight:700;min-height:4.5vh}
 .status{font-size:2.6vh;color:#9aa3b2}
 .players{display:flex;gap:2vw;flex:1;margin-top:1.5vh;min-height:0}
 .col{flex:1;display:flex;flex-direction:column;gap:1vh}
 table{width:100%;border-collapse:collapse;font-size:3.6vh}
 th{color:#9aa3b2;font-weight:600;font-size:2.6vh;text-align:center;padding:.4vh}
 td{padding:.6vh .6vw;text-align:center;border-bottom:1px solid #222836}
 td.n{text-align:left;font-weight:700;font-size:4vh}
 .rank{font-size:2.8vh;color:#ffd54f;font-weight:700;margin-top:.4vh}
 .badge{display:inline-block;margin-left:.5vw;padding:0 .4vw;border-radius:.6vh;font-size:2.4vh;font-weight:700;vertical-align:middle}
 .badge.cr{background:#9146ff;color:#fff}
 .badge.rk{background:#222836;color:#cfd6e4;font-weight:600}
 .last{margin-top:1.5vh;text-align:center;font-size:5.5vh;font-weight:800;color:#ffd54f;min-height:7vh}
 .lts{font-size:2.6vh;color:#9aa3b2;font-weight:400}
 pre{white-space:pre-wrap;font-size:3.2vh;line-height:1.35;background:#121620;border-radius:2vh;padding:2vh 2vw;margin:0;flex:1;overflow:auto;font-family:ui-monospace,Menlo,Consolas,monospace}
 h2{font-size:4.5vh;margin:0 0 1vh;color:#9aa3b2;text-align:center}
</style></head><body><div id="wrap"><div id="app"></div></div>
<script>
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
function fmtClock(c, ot){ if(c==null) return "--:--"; c=Math.max(0,Math.round(c)); const m=Math.floor(c/60), s=c%60; return (ot?"+":"") + m + ":" + String(s).padStart(2,"0"); }
let ME = new Set();
function rankLine(d){
  const r = d.own_rank;
  if (!r) return "";
  let s = "Your rank: " + esc(r.tier_name);
  if (r.mmr != null) s += " &middot; rating " + Number(r.mmr).toFixed(2);
  if (r.playlist) s += " &middot; " + esc(r.playlist);
  const ch = r.change;
  if (ch && ch.mmr_delta != null) s += " (" + (ch.mmr_delta >= 0 ? "+" : "") + Number(ch.mmr_delta).toFixed(2) + ")";
  if (ch && ch.tier) s += " &middot; " + esc(ch.tier);
  return '<div class="rank">' + s + '</div>';
}
function ptable(players, team, opps){
  const rows = players.filter(p => p.team === team).map(p => {
    const o = (opps || {})[p.name];
    let badges = "";
    if (o && !ME.has(p.name)) {
      badges += '<span class="badge rk">' + esc(o.rank === "unknown" ? "rank ?" : o.rank + (o.mmr != null ? " " + o.mmr : "")) + '</span>';
      if (o.creator) badges += '<span class="badge cr" title="' + esc((o.evidence || []).join("; ")) + '">CREATOR</span>';
    }
    return '<tr><td class="n">' + esc(p.name) + badges + '</td><td>' + p.score + '</td><td>' + p.goals + '</td><td>' + p.assists + '</td><td>' + p.saves + '</td><td>' + p.shots + '</td><td>' + p.demos + '</td></tr>'; }).join("");
  return '<table><tr><th style="text-align:left">Player</th><th>Score</th><th>Goals</th><th>Assists</th><th>Saves</th><th>Shots</th><th>Demos</th></tr>' + rows + '</table>';
}
function render(d){
  if (d.me && Array.isArray(d.me.names)) ME = new Set(d.me.names);
  const app = document.getElementById("app");
  const t0 = d.teams["0"], t1 = d.teams["1"];
  const last = '<div class="last">' + esc(d.last_event) + ' <span class="lts">' + esc(d.last_event_ts || "") + '</span></div>';
  if (d.in_match) {
    app.innerHTML =
     '<div class="score">' +
      '<div class="team blue"><div class="tname">' + esc(t0.name) + '</div><div class="tscore">' + t0.score + '</div></div>' +
      '<div class="mid"><div class="clock">' + fmtClock(d.clock, d.overtime) + '</div><div class="ot">' + (d.overtime ? "OVERTIME" : (d.winner ? "Winner: " + esc(d.winner) : "")) + '</div>' +
        '<div class="status">' + (d.connected ? "live" : "game not connected") + (d.arena ? " &middot; " + esc(d.arena) : "") + '</div></div>' +
      '<div class="team orange"><div class="tname">' + esc(t1.name) + '</div><div class="tscore">' + t1.score + '</div></div>' +
     '</div>' +
     '<div class="players"><div class="col">' + ptable(d.players, 0, d.opponents) + '</div><div class="col">' + ptable(d.players, 1, d.opponents) + '</div></div>' + rankLine(d) + last;
  } else {
    const s = d.last_summary;
    app.innerHTML = '<h2>No match running' + (d.connected ? "" : " &middot; waiting for Rocket League") + ' &middot; last match</h2>' +
      '<pre>' + (s ? esc(s.text) : "No matches logged yet.") + '</pre>' + last;
  }
}
let got = false;
function connect(){
  const es = new EventSource("/events");
  es.onmessage = e => { got = true; render(JSON.parse(e.data)); };
  es.onerror = () => { es.close(); setTimeout(connect, 2000); };
}
connect();
fetch("/state").then(r => r.json()).then(d => { if(!got) render(d); });
</script></body></html>
"""

def allowed(addr):
    try:
        ip = ipaddress.ip_address(addr.split("%")[0])
        if ip.version == 6 and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        return any(ip in n for n in LAN_NETS)
    except ValueError:
        return False

# ---------------------------------------------------------------- stored match timelines (kiosk Live: old games)
# Each finished match timeline is written to <OUT>/timelines/<guid>.json so the kiosk can reopen it later.
# Older matches (before this existed) are rebuilt on request from the logged .jsonl files, or from a saved
# replay analysis when one matches; otherwise only the final score and players are returned.
TIMELINE_DIR = os.path.join(OUT, "timelines")

def _tl_safe_id(s):
    return "".join(c for c in str(s or "") if c.isalnum() or c in "-_")[:64]

def tl_persist():
    """Write the current (finished) timeline to disk. Safe to call more than once."""
    if REPLAY:
        return
    try:
        snap = timeline_snapshot()
        if not snap.get("available"):
            return
        gid = _tl_safe_id(snap.get("guid"))
        if not gid:
            st = snap.get("started") or ""
            gid = "start-" + _tl_safe_id(st.replace("-", "").replace(":", "").replace("T", "-"))
        if not snap.get("events") and not ((snap.get("boost") or {}).get("players")):
            return
        with LIVE_LOCK:
            snap["live_players"] = json.loads(json.dumps(LIVE.get("players") or []))
            snap["live_teams"] = {str(k): dict(v) for k, v in (LIVE.get("teams") or {}).items()}
            snap["live_winner"] = LIVE.get("winner")
            snap["live_guid"] = LIVE.get("guid")
            pl = LIVE.get("playlist")
            snap["playlist_name"] = rl_kiosk_data.playlist_name(pl) if pl is not None else None
            snap["arena_name"] = rl_kiosk_data.arena_name(LIVE.get("arena"))
            snap["own_rank"] = LIVE.get("own_rank")
        if snap.get("live_guid") and snap.get("guid") and snap["live_guid"] != snap.get("guid"):
            snap["live_players"] = []
        snap["source"] = "stored"
        snap["saved_at"] = now().isoformat(timespec="seconds")
        os.makedirs(TIMELINE_DIR, exist_ok=True)
        path = os.path.join(TIMELINE_DIR, gid + ".json")
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(snap, f, ensure_ascii=False)
        os.replace(tmp, path)
    except Exception as e:
        log(f"timeline save error: {e!r}")

def _summary_index():
    """start string -> {"guid", "files": [jsonl...]} from summary files (merged duplicates share a guid)."""
    idx = {}
    by_guid = {}
    for p in sorted(glob.glob(os.path.join(OUT, "2*.summary.txt"))):
        try:
            s = rl_kiosk_data.parse_summary(p)
        except Exception:
            s = None
        if not s or "start" not in s:
            continue
        base = p[:-len(".summary.txt")]
        g = s.get("guid") if s.get("guid") not in (None, "noguid") else None
        rec = idx.setdefault(s["start"], {"guid": g, "files": []})
        if g and not rec["guid"]:
            rec["guid"] = g
        if os.path.exists(base + ".jsonl"):
            rec["files"].append(base + ".jsonl")
        if g:
            by_guid.setdefault(g, []).append(base + ".jsonl")
    return idx, by_guid

def _recent_match_list():
    try:
        ms = [m for m in rl_kiosk_data.collect_matches(OUT) if m.get("result") in ("W", "L")]
    except Exception as e:
        log(f"recent results error: {e!r}")
        return []
    idx, _ = _summary_index()
    for m in ms:
        rec = idx.get(m["start"]) or {}
        m["guid"] = rec.get("guid")
        m["key"] = rec.get("guid") or ("start:" + m["start"])
    return ms

def recent_results(n=15):
    """Last n logged matches with a result for the local player, oldest first, plus W-L tally and current streak."""
    sig = _h2h_sig()
    with _RECENT_LOCK:
        if _RECENT_CACHE["sig"] == sig and _RECENT_CACHE["data"] is not None:
            return _RECENT_CACHE["data"]
    ms = _recent_match_list()
    if not ms and _RECENT_CACHE["data"] is not None and not glob.glob(os.path.join(OUT, "2*.summary.txt")):
        return _RECENT_CACHE["data"]
    out = []
    for m in ms[-n:]:
        gf, ga = rl_kiosk_data._my_score(m)
        key = m.get("key")
        has_tl = bool(m.get("guid") and os.path.exists(os.path.join(TIMELINE_DIR, _tl_safe_id(m["guid"]) + ".json")))
        out.append({"start": m["start"], "time": m.get("time"), "result": m["result"],
                    "score": f"{gf}\u2013{ga}", "gf": gf, "ga": ga,
                    "playlist": m.get("playlist"), "completed": m.get("completed"),
                    "guid": m.get("guid"), "key": key, "timeline": has_tl})
    wins = sum(1 for m in out if m["result"] == "W")
    streak = None
    if out:
        k = out[-1]["result"]
        c = 0
        for m in reversed(out):
            if m["result"] != k:
                break
            c += 1
        streak = {"result": k, "count": c}
    data = {"matches": out, "wins": wins, "losses": len(out) - wins, "streak": streak, "total_logged": len(ms)}
    with _RECENT_LOCK:
        _RECENT_CACHE.update(sig=sig, data=data)
    return data

def _team_num(name, teams):
    if name in teams:
        return teams.index(name)
    return {"Blue": 0, "Orange": 1}.get(name)

def _match_players_view(m):
    teams = m.get("teams") or ["Blue", "Orange"]
    score = m.get("score") or [0, 0]
    players = []
    for p in m.get("players") or []:
        tn = _team_num(p.get("team"), teams)
        players.append({"name": p.get("name"), "team": tn if tn in (0, 1) else 0, "score": p.get("score") or 0,
                        "goals": p.get("goals") or 0, "assists": p.get("assists") or 0, "saves": p.get("saves") or 0,
                        "shots": p.get("shots") or 0, "demos": p.get("demos") or 0, "boost": None})
    tv = {"0": {"name": teams[0] if teams else "Blue", "score": score[0]},
          "1": {"name": teams[1] if len(teams) > 1 else "Orange", "score": score[1]}}
    winner = None
    if m.get("winner") in teams:
        winner = m["winner"]
    elif score[0] != score[1]:
        winner = tv["0" if score[0] > score[1] else "1"]["name"]
    return players, tv, winner

def _elapsed_from_clock(clock, ot, reg):
    try:
        c = float(clock)
    except (TypeError, ValueError):
        return None
    return reg + max(0.0, c) if ot else max(0.0, reg - c)

def rebuild_timeline_from_logs(files, guid=None):
    """Rebuild a timeline (same shape as timeline_snapshot) from logged .jsonl files of one match.
    The match clock comes from ClockUpdatedSeconds / snapshots; boost from the ~5 s snapshots."""
    recs = []
    for f in files:
        try:
            with open(f, encoding="utf-8") as fh:
                for ln in fh:
                    try:
                        recs.append(json.loads(ln))
                    except ValueError:
                        pass
        except OSError:
            pass
    if not recs:
        return None
    recs.sort(key=lambda r: r.get("ts") or "")
    reg = 300
    clock = None
    ot = False
    elapsed = 0.0
    ot_elapsed = 0.0
    players = {}
    teams = {0: "Blue", 1: "Orange"}
    score = [0, 0]
    events = []
    seq = 0
    last_save = {}
    boost = {}
    plastats = {}
    winner = None
    ended = False
    started = None
    in_replay = False
    seen_clock = False

    def cur_elapsed():
        return elapsed

    def set_clock(c, o):
        nonlocal clock, ot, elapsed, ot_elapsed, reg, seen_clock
        if c is None:
            return
        try:
            c = float(c)
        except (TypeError, ValueError):
            return
        seen_clock = True
        if o:
            if c <= 0 and ot_elapsed > 0:
                ot = True
                return
            ot = True
            ot_elapsed = max(ot_elapsed, c)
            clock = c
            elapsed = max(elapsed, reg + c)
        else:
            if ot:
                return
            if c > reg:
                reg = int(c)
            clock = c
            elapsed = max(elapsed, reg - c)

    def add(kind, team, player, wall, victim=None, victim_team=None, extra=None):
        nonlocal seq
        if team not in (0, 1):
            return
        seq += 1
        ev = {"seq": seq, "t": round(cur_elapsed(), 1), "clock": clock, "ot": bool(ot), "wall": wall,
              "kind": kind, "team": team, "player": player}
        if victim:
            ev["victim"] = victim
            ev["victim_team"] = victim_team
        if extra:
            ev.update(extra)
        events.append(ev)

    for r in recs:
        ev = r.get("Event")
        d = r.get("Data") or {}
        wall = r.get("ts")
        g = d.get("MatchGuid") if isinstance(d, dict) else None
        if guid and g and g != guid:
            continue
        if ev == "MatchCreated" and started is None:
            started = (wall or "")[:19]
        if ev == "ClockUpdatedSeconds":
            if not in_replay:
                set_clock(d.get("TimeSeconds"), d.get("bOvertime"))
            elif d.get("bOvertime") and not ot:
                pass
        elif ev == "GoalReplayStart":
            in_replay = True
        elif ev in ("GoalReplayEnd", "RoundStarted"):
            in_replay = False
        elif ev == "UpdateStateSnapshot":
            set_clock(d.get("clock"), d.get("overtime"))
            for tn_name, v in (d.get("score") or {}).items():
                tn = _team_num(tn_name, [teams[0], teams[1]])
                if tn in (0, 1) and isinstance(v, int) and not ended:
                    score[tn] = max(score[tn], v)
            t = round(cur_elapsed(), 1)
            for p in d.get("players") or []:
                n = p.get("name")
                if not n or p.get("team") not in (0, 1):
                    continue
                players[n] = p["team"]
                ps = plastats.setdefault(n, {"team": p["team"]})
                ps["team"] = p["team"]
                if p.get("score") is not None:
                    ps["score"] = p.get("score")
                b = p.get("boost")
                if b is None or in_replay:
                    continue
                try:
                    b = int(round(float(b)))
                except (TypeError, ValueError):
                    continue
                rec = boost.setdefault(n, {"team": p["team"], "samples": []})
                rec["team"] = p["team"]
                if rec["samples"] and rec["samples"][-1][0] == t:
                    rec["samples"][-1][1] = b
                elif not rec["samples"] or t > rec["samples"][-1][0]:
                    rec["samples"].append([t, b])
        elif ev == "PlayerJoined":
            pass
        elif ev == "GoalScored":
            if ended or not _is_valid_goal(d):
                continue
            sc = d.get("Scorer") or {}
            lt_name, lt_team, own_goal = _goal_last_touch(d)
            team = sc.get("TeamNum")
            extra = {"speed": round(float(d.get("GoalSpeed") or 0) * 0.036, 1)}
            if own_goal:
                extra["own_goal"] = True
                extra["last_touch"] = lt_name
            a = pname(d.get("Assister"))
            if a:
                extra["assister"] = a
            if pname(sc):
                players.setdefault(pname(sc), team)
            add("goal", team, pname(sc), wall, extra=extra)
        elif ev == "StatfeedEvent":
            if ended:
                continue
            name = (d.get("EventName") or "").lower()
            main = d.get("MainTarget") or {}
            sec = d.get("SecondaryTarget") or {}
            mn = pname(main)
            mt = main.get("TeamNum") if main.get("TeamNum") in (0, 1) else players.get(mn)
            if mn and mt in (0, 1):
                players.setdefault(mn, mt)
            if name.startswith("demol"):
                vn = pname(sec)
                st = sec.get("TeamNum") if sec.get("TeamNum") in (0, 1) else players.get(vn)
                add("demo", mt, mn, wall, vn, st)
            elif name == "shot":
                add("shot", mt, mn, wall)
            elif name in ("save", "epicsave"):
                prev = last_save.get(mn)
                if name == "save" and prev is not None and abs(cur_elapsed() - prev) <= 2.0:
                    continue
                last_save[mn] = cur_elapsed()
                add("save", mt, mn, wall, extra={"epic": True} if name == "epicsave" else None)
            elif name == "assist":
                add("assist", mt, mn, wall)
        elif ev == "MatchEnded":
            ended = True
            w = d.get("WinnerTeamNum")
            winner = w if w in (0, 1) else None
        elif ev == "MatchDestroyed":
            ended = True
    if not seen_clock and not events:
        return None
    totals = {k: [0, 0] for k in TL_KINDS}
    gscore = [0, 0]
    for e in events:
        if e["kind"] in totals and e["team"] in (0, 1):
            totals[e["kind"]][e["team"]] += 1
        if e["kind"] == "goal" and e["team"] in (0, 1):
            gscore[e["team"]] += 1
    for tn in (0, 1):
        score[tn] = max(score[tn], gscore[tn])
    bp = {}
    for n, rec in boost.items():
        bp[n] = {"team": rec["team"], "samples": [list(x) for x in rec["samples"]], "stats": _boost_stats(rec["samples"]),
                 "touches": None}
    for n, ps in plastats.items():
        if n not in bp:
            bp[n] = {"team": ps["team"], "samples": [], "stats": None, "touches": None}
    bteams = {}
    for tn in (0, 1):
        sts = [v["stats"] for v in bp.values() if v["team"] == tn and v["stats"]]
        bteams[str(tn)] = ({"avg": round(sum(x["avg"] for x in sts) / len(sts), 1),
                            "zero_pct": round(sum(x["zero_pct"] for x in sts) / len(sts), 1),
                            "used": sum(x["used"] for x in sts), "collected": sum(x["collected"] for x in sts)}
                           if sts else None)
    end = max(float(reg), elapsed, reg + ot_elapsed)
    return {
        "available": True, "guid": guid, "started": started, "ended": True,
        "end_reason": "MatchEnded" if winner is not None else "logged",
        "winner": winner, "regulation": reg, "clock": clock, "overtime": ot,
        "elapsed": round(elapsed, 1), "duration": round(end, 1),
        "teams": {"0": teams[0], "1": teams[1]}, "score": score, "totals": totals,
        "events": events, "boost": {"players": bp, "teams": bteams},
        "players_seen": players, "source": "log",
    }

def rebuild_timeline_from_replay(a, guid=None):
    goals = a.get("goals") or []
    if not goals:
        return None
    reg = 300
    events = []
    score = [0, 0]
    ot = bool(a.get("overtime"))
    max_t = 0.0
    for i, g in enumerate(goals):
        team = g.get("scorer_team")
        if team not in (0, 1):
            continue
        if g.get("overtime"):
            t = reg + float(g.get("clock_s") or 0)
        elif g.get("clock_s") is not None:
            t = reg - float(g["clock_s"])
        else:
            t = float(g.get("time_s") or 0)
        max_t = max(max_t, t)
        ev = {"seq": i + 1, "t": round(t, 1), "clock": g.get("clock_s"), "ot": bool(g.get("overtime")),
              "kind": "goal", "team": team, "player": g.get("scorer")}
        if g.get("own_goal"):
            ev["own_goal"] = True
            ev["last_touch"] = g.get("last_touch")
        if g.get("ball_speed_kmh") is not None:
            ev["speed"] = g.get("ball_speed_kmh")
        events.append(ev)
        score[team] += 1
    bp = {}
    for p in a.get("players") or []:
        b = p.get("boost") or {}
        st = None
        if b:
            st = {"avg": b.get("avg"), "zero_pct": b.get("pct_zero"), "full_pct": b.get("pct_full"),
                  "used": round(b.get("used") or 0), "collected": None, "samples": 0, "from_replay": True}
        bp[p.get("name")] = {"team": p.get("team"), "samples": [], "stats": st, "touches": p.get("touches")}
    dur = float(a.get("duration_s") or 0)
    end = max(float(reg), max_t, dur if ot else 0)
    return {"available": True, "guid": guid or a.get("match_guid"), "started": None, "ended": True,
            "end_reason": "replay", "winner": None, "regulation": reg, "clock": None, "overtime": ot,
            "elapsed": round(max_t, 1), "duration": round(end, 1), "teams": {"0": "Blue", "1": "Orange"},
            "score": score, "totals": dict({k: [0, 0] for k in TL_KINDS}, goal=score),
            "events": events, "boost": {"players": bp, "teams": {}}, "source": "replay",
            "replay_players": a.get("players") or []}

def _find_replay_analysis(m, guid):
    best = None
    for p in glob.glob(os.path.join(OUT, "replays", "*.analysis.json")):
        try:
            with open(p, encoding="utf-8") as f:
                a = json.load(f)
        except (OSError, ValueError):
            continue
        if guid and a.get("match_guid") == guid:
            return a
        lm = a.get("linked_match") or {}
        st = (lm.get("start") or "")[:19].replace("T", " ")
        if st and st == m.get("start"):
            best = a
    return best

_HIST_CACHE = {}

def history_match(key):
    """Live-layout data for an old match: timeline (stored, rebuilt from logs, or from a replay) + players."""
    ms = _recent_match_list()
    m = None
    for x in ms:
        if key and (x.get("key") == key or x.get("guid") == key or ("start:" + x["start"]) == key or x["start"] == key):
            m = x
            break
    if m is None and key:
        k8 = _tl_safe_id(key)[:8]
        for x in ms:
            if k8 and x.get("guid") and x["guid"].startswith(k8):
                m = x
                break
    if m is None:
        return None
    guid = m.get("guid")
    players, tv, winner = _match_players_view(m)
    tl = None
    source = None
    if guid:
        p = os.path.join(TIMELINE_DIR, _tl_safe_id(guid) + ".json")
        if os.path.exists(p):
            try:
                with open(p, encoding="utf-8") as f:
                    tl = json.load(f)
                source = "stored"
            except (OSError, ValueError):
                tl = None
    if tl is None:
        ck = (m["start"], guid)
        if ck in _HIST_CACHE:
            tl = _HIST_CACHE[ck]
        else:
            _, by_guid = _summary_index()
            files = []
            if guid:
                files = [f for f in by_guid.get(guid, []) if os.path.exists(f)]
            if not files:
                stamp = m["start"].replace("-", "").replace(":", "").replace(" ", "-")
                files = [f for f in glob.glob(os.path.join(OUT, stamp + "_*.jsonl"))]
            tl = rebuild_timeline_from_logs(sorted(set(files)), guid) if files else None
            if tl is not None:
                tl["source"] = "log"
            _HIST_CACHE[ck] = tl
        source = "log" if tl is not None else None
    ra = None
    if tl is None or not (tl.get("events") or []):
        ra = _find_replay_analysis(m, guid)
        if ra is not None:
            rt = rebuild_timeline_from_replay(ra, guid)
            if rt is not None:
                if tl is not None and (tl.get("boost") or {}).get("players"):
                    rt["boost"] = tl["boost"]
                tl = rt
                source = "replay"
    if tl is None and ra is None:
        ra = _find_replay_analysis(m, guid)
    # replay boost stats fill players that have no sampled boost
    if ra is None and tl is not None and source == "log":
        bpl = (tl.get("boost") or {}).get("players") or {}
        if any(not (bpl.get(p["name"]) or {}).get("stats") for p in players):
            ra = _find_replay_analysis(m, guid)
    if ra is not None and tl is not None:
        bpl = tl.setdefault("boost", {"players": {}, "teams": {}}).setdefault("players", {})
        for p in ra.get("players") or []:
            n = p.get("name")
            cur = bpl.get(n)
            if cur and cur.get("stats"):
                if cur.get("touches") is None and p.get("touches") is not None:
                    cur["touches"] = p.get("touches")
                continue
            b = p.get("boost") or {}
            if not b:
                continue
            bpl[n] = {"team": p.get("team"), "samples": (cur or {}).get("samples") or [],
                      "stats": {"avg": b.get("avg"), "zero_pct": b.get("pct_zero"), "full_pct": b.get("pct_full"),
                                "used": round(b.get("used") or 0), "collected": None, "samples": 0, "from_replay": True},
                      "touches": p.get("touches")}
    recorded = tl is not None and bool(tl.get("events") or ((tl.get("boost") or {}).get("players")))
    if tl is None:
        tl = {"available": False, "events": [], "elapsed": 0, "regulation": 300, "overtime": False, "ended": True,
              "totals": {k: [0, 0] for k in TL_KINDS}, "score": [tv["0"]["score"], tv["1"]["score"]]}
        source = "summary"
    tl = dict(tl)
    tl["ended"] = True
    tl["history"] = True
    tl["source"] = source
    tl["timeline_recorded"] = recorded
    if not recorded:
        tl["note"] = "No timeline recorded"
    # stored timelines carry the live player list; prefer summary stats (final) but keep touches
    if source == "stored" and tl.get("live_players") and not players:
        players = tl["live_players"]
    bpl = (tl.get("boost") or {}).get("players") or {}
    for p in players:
        rec = bpl.get(p["name"])
        if rec and p.get("touches") is None and rec.get("touches") is not None:
            p["touches"] = rec["touches"]
    w = tl.get("winner")
    if winner is None and w in (0, 1):
        winner = tv[str(w)]["name"]
    gf, ga = rl_kiosk_data._my_score(m)
    return {
        "found": True, "history": True, "key": m.get("key"), "guid": guid, "start": m["start"],
        "result": m.get("result"), "my_team": m.get("my_team"), "completed": m.get("completed"),
        "gf": gf, "ga": ga, "source": source, "timeline_recorded": recorded,
        "note": None if recorded else "No timeline recorded",
        "in_match": False, "winner": winner, "clock": 0, "overtime": bool(tl.get("overtime")),
        "teams": tv, "players": players, "timeline": tl,
        "playlist_name": m.get("playlist"), "arena_name": m.get("arena"), "own_rank": m.get("own_rank"),
        "realtime": realtime().get_history(guid) or {"mode": "empty", "label": "No real-time data for this match"},
    }

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass
    def do_GET(self):
        if not allowed(self.client_address[0]):
            self.send_response(403); self.end_headers(); self.wfile.write(b"LAN only"); return
        path = self.path.split("?")[0]
        if path in ("/", "/index.html"):
            body = PAGE.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers(); self.wfile.write(body)
        elif path in ("/kiosk", "/kiosk/", "/kiosk.html"):
            try:
                with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "kiosk.html"), "rb") as f:
                    body = f.read()
            except OSError:
                self.send_response(404); self.end_headers(); return
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers(); self.wfile.write(body)
        elif path in ("/version", "/version/"):
            body = json.dumps({"name": "rl-companion", "version": rl_version.__version__,
                               "playstyle_version": getattr(rl_playstyle, "VERSION", None)}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers(); self.wfile.write(body)
        elif path in ("/timeline", "/timeline/"):
            from urllib.parse import urlparse, parse_qs
            q = parse_qs(urlparse(self.path).query)
            key = (q.get("guid") or q.get("key") or q.get("start") or [None])[0]
            code = 200
            if key:
                try:
                    data = history_match(key)
                except Exception as e:
                    log(f"history error: {e!r}")
                    data = None
                if data is None:
                    data = {"found": False, "error": "match not found"}
                    code = 404
            else:
                data = timeline_snapshot()
            body = json.dumps(data, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers(); self.wfile.write(body)
        elif path == "/state":
            body = json.dumps(live_snapshot(), ensure_ascii=False).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers(); self.wfile.write(body)
        elif path in ("/h2h", "/h2h/"):
            from urllib.parse import urlparse, parse_qs
            q = parse_qs(urlparse(self.path).query)
            data, pub = h2h_cached()
            if data is None:
                body = json.dumps({"error": "h2h unavailable"}).encode(); code = 500
            elif q.get("name") or q.get("id"):
                name = (q.get("name") or [None])[0]
                pid = (q.get("id") or [None])[0]
                rec = rl_kiosk_data.h2h_lookup(data, name, pid)
                if rec is None:
                    body = json.dumps({"name": name, "id": pid, "found": False,
                                       "vs": {"games": 0, "wins": 0, "losses": 0}, "with": {"games": 0}}, ensure_ascii=False).encode()
                else:
                    body = json.dumps(dict(rec, found=True), ensure_ascii=False).encode()
                code = 200
            else:
                body = json.dumps(pub, ensure_ascii=False).encode(); code = 200
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers(); self.wfile.write(body)
        elif path in ("/replays", "/replays/"):
            if REPLAY_WATCHER is None:
                body = json.dumps({"count": 0, "replays": []}).encode()
            else:
                body = json.dumps(REPLAY_WATCHER.list_replays(), ensure_ascii=False).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers(); self.wfile.write(body)
        elif path in ("/replay", "/replay/"):
            from urllib.parse import urlparse, parse_qs
            q = parse_qs(urlparse(self.path).query)
            rid = (q.get("id") or [None])[0]
            guid = (q.get("guid") or [None])[0]
            if REPLAY_WATCHER is None:
                rec = None
            else:
                if not rid and guid:
                    rid = REPLAY_WATCHER.find_by_guid(guid)
                rec = REPLAY_WATCHER.get_replay(rid)
            if rec is None:
                body = json.dumps({"error": "replay not found"}).encode()
                code = 404
            else:
                body = json.dumps(rec, ensure_ascii=False).encode()
                code = 200
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers(); self.wfile.write(body)
        elif path in ("/playstyle", "/playstyle/"):
            data = get_playstyle()
            if data is None:
                body = json.dumps({"error": "playstyle unavailable"}).encode()
                code = 500
            else:
                body = json.dumps(data, ensure_ascii=False).encode()
                code = 200
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers(); self.wfile.write(body)
        elif path.startswith("/static/"):
            fname = os.path.basename(path[len("/static/"):])
            fpath = os.path.join(STATIC_DIR, fname)
            if not fname or not os.path.isfile(fpath):
                self.send_response(404); self.end_headers(); return
            ctype = "application/javascript; charset=utf-8" if fname.endswith(".js") else "application/octet-stream"
            with open(fpath, "rb") as f:
                body = f.read()
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "public, max-age=86400")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers(); self.wfile.write(body)
        elif path.startswith("/sounds/"):
            fname = os.path.basename(path[len("/sounds/"):])
            fpath = os.path.join(SOUNDS_DIR, fname)
            if not fname or not os.path.isfile(fpath):
                self.send_response(404); self.end_headers(); return
            ext = os.path.splitext(fname)[1].lower()
            ctype = {".wav": "audio/wav", ".mp3": "audio/mpeg", ".ogg": "audio/ogg"}.get(ext, "application/octet-stream")
            with open(fpath, "rb") as f:
                body = f.read()
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "public, max-age=3600")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers(); self.wfile.write(body)
        elif path in ("/replay3d", "/replay3d/"):
            from urllib.parse import urlparse, parse_qs
            q = parse_qs(urlparse(self.path).query)
            rid = (q.get("id") or [None])[0]
            if not rid and REPLAY_WATCHER is not None:
                recs = (REPLAY_WATCHER.list_replays() or {}).get("replays") or []
                if recs:
                    rid = recs[0]["id"]
            if not rid or rl_replay_3d is None:
                body = json.dumps({"error": "3d replay unavailable"}).encode()
                self.send_response(404); self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body); return
            rdir = os.path.join(OUT, "replays")
            os.makedirs(rdir, exist_ok=True)
            cache_3d = os.path.join(rdir, f"{os.path.basename(rid)}.3d.json")
            if os.path.isfile(cache_3d):
                try:
                    with open(cache_3d, "rb") as f:
                        body = f.read()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Cache-Control", "public, max-age=3600")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers(); self.wfile.write(body); return
                except OSError:
                    pass
            demos_dir = rl_config.DEMOS_DIR
            rp_file = os.path.join(demos_dir, f"{os.path.basename(rid)}.replay")
            if not os.path.isfile(rp_file) and REPLAY_WATCHER is not None:
                rec = REPLAY_WATCHER.get_replay(rid)
                if rec and rec.get("replay_file") and os.path.isfile(rec["replay_file"]):
                    rp_file = rec["replay_file"]
            if not os.path.isfile(rp_file):
                body = json.dumps({"error": "replay file not found", "id": rid}).encode()
                self.send_response(404); self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body); return
            try:
                with _REPLAY3D_LOCK:
                    if os.path.isfile(cache_3d):
                        with open(cache_3d, "rb") as f:
                            body = f.read()
                    else:
                        data3d = rl_replay_3d.extract_3d(rp_file, out_path=cache_3d)
                        body = json.dumps(data3d, separators=(",", ":"), ensure_ascii=False).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Cache-Control", "public, max-age=3600")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers(); self.wfile.write(body)
            except Exception as e:
                body = json.dumps({"error": str(e)}).encode()
                self.send_response(500); self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
        elif path in ("/tts", "/tts/"):
            from urllib.parse import urlparse, parse_qs
            q = parse_qs(urlparse(self.path).query)
            text = (q.get("text") or [""])[0]
            wav = rl_tts.synthesize_wav(text) if rl_tts else None
            if not wav:
                self.send_response(503); self.end_headers(); return
            self.send_response(200)
            self.send_header("Content-Type", "audio/wav")
            self.send_header("Cache-Control", "public, max-age=3600")
            self.send_header("Content-Length", str(len(wav)))
            self.end_headers(); self.wfile.write(wav)
        elif path == "/events":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            q = queue.Queue(maxsize=50)
            with SUBS_LOCK:
                SUBS.append(q)
            try:
                self.wfile.write(b"data: " + json.dumps(live_snapshot(), ensure_ascii=False).encode() + b"\n\n")
                self.wfile.flush()
                while True:
                    try:
                        payload = q.get(timeout=15)
                        self.wfile.write(b"data: " + payload.encode() + b"\n\n")
                    except queue.Empty:
                        self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                with SUBS_LOCK:
                    if q in SUBS:
                        SUBS.remove(q)
        else:
            self.send_response(404); self.end_headers()

def start_web():
    try:
        srv = ThreadingHTTPServer((WEB_BIND, WEB_PORT), Handler)
    except OSError as e:
        log(f"scoreboard web server failed on {WEB_BIND}:{WEB_PORT}: {e}")
        return
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    log(f"scoreboard serving on {WEB_BIND}:{WEB_PORT}")

def run():
    os.makedirs(OUT, exist_ok=True)
    lg = Logger()
    stop = {"v": False}
    def onsig(*_):
        stop["v"] = True
    signal.signal(signal.SIGTERM, onsig)
    signal.signal(signal.SIGINT, onsig)
    was_connected = False
    log(f"RL Companion {rl_version.__version__} logger started, target {HOST}:{PORT}")
    global ENRICHER
    if rl_config.ENABLE_ENRICHMENT:
        ENRICHER = rl_enrich.Enricher(OUT, on_result=on_enrich, log=log)
    global REPLAY_WATCHER
    def on_replay_analyzed(a):
        sc = a.get("score") or [0, 0]
        sub = f"{a.get('arena_name') or a.get('map') or 'Match'} · {sc[0]}–{sc[1]}"
        threading.Thread(target=recompute_playstyle, args=("replay",), daemon=True).start()
        if (time.time() - _LAST_MATCH_ENDED_TS) <= 90.0:
            _trigger_end_callout(replay=a)
        set_toast("replay", "REPLAY ANALYZED", sub, a.get("my_team"), 3600)
        push(force=True)
    REPLAY_WATCHER = rl_replay_watcher.ReplayWatcher(OUT, on_analyzed=on_replay_analyzed, log=log)
    REPLAY_WATCHER.start()
    threading.Thread(target=recompute_playstyle, args=("startup",), daemon=True).start()
    start_web()
    while not stop["v"]:
        try:
            s = socket.create_connection((HOST, PORT), timeout=5)
        except OSError:
            if was_connected:
                log("disconnected from game")
                lg.close_match("game closed / connection lost")
                was_connected = False
            time.sleep(3)
            continue
        if not was_connected:
            log("connected to Stats API")
            with LIVE_LOCK: LIVE["connected"] = True
            push(force=True)
            was_connected = True
        s.settimeout(2)
        dec = Decoder()
        try:
            while not stop["v"]:
                try:
                    chunk = s.recv(65536)
                except socket.timeout:
                    continue
                if not chunk:
                    break
                for msg in dec.feed(chunk.decode("utf-8", "replace")):
                    try:
                        lg.handle(msg)
                    except Exception as e:
                        log(f"handler error: {e!r}")
        finally:
            s.close()
        log("connection closed")
        lg.close_match("game closed / connection lost")
        with LIVE_LOCK:
            LIVE["connected"] = False
            LIVE["in_match"] = False
        push(force=True)
        was_connected = False
        time.sleep(2)
    lg.close_match("logger stopped")
    log("logger stopped")

if __name__ == "__main__":
    REPLAY = len(sys.argv) > 2 and sys.argv[1] == "--replay"
    if len(sys.argv) > 2 and sys.argv[1] == "--replay":
        os.makedirs(OUT, exist_ok=True)
        if rl_config.ENABLE_ENRICHMENT:
            ENRICHER = rl_enrich.Enricher(OUT, on_result=on_enrich, log=log)
        lg = Logger()
        dec = Decoder()
        with open(sys.argv[2]) as f:
            for msg in dec.feed(f.read()):
                lg.handle(msg)
        lg.close_match("replay finished")
        if ENRICHER is not None:
            ENRICHER.q.join()  # let background lookups finish and update summaries
    else:
        run()

