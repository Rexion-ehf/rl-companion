"""Deterministic per-tick statistics for the Live kiosk panel."""
import copy
import datetime
import json
import os
import threading

# The game omits false boolean fields and zero Boost from UpdateState.
VEHICLE_KEYS = ("bHasCar", "Speed", "bOnGround", "bOnWall", "bSupersonic")


def pct(a, b):
    return round(100.0 * a / b, 1) if b else 0.0


def numeric(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def atomic_save(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, path)


class Realtime:
    def __init__(self, out, identity, log, persist=True):
        self.out = out
        self.identity = identity  # callable returning (names, ids)
        self.log = log
        self.persist = persist
        self.lock = threading.RLock()
        self.path = os.path.join(out, "realtime_last.json")
        self.probe_path = os.path.join(out, "field_probe.json")
        self.cur = None
        self.last = None
        self.history = []
        self.probe = None
        try:
            with open(self.path, encoding="utf-8") as f:
                saved = json.load(f)
            self.last = saved.get("last")
            self.history = saved.get("history") or []
        except (OSError, ValueError, AttributeError):
            pass

    def _me(self, p):
        names, ids = self.identity()
        pid = p.get("PrimaryId")
        if pid and pid in ids:
            return True
        # A conflicting platform ID identifies somebody else, even with the same name.
        if pid and ids and any(str(pid).split("|")[0] == str(i).split("|")[0] for i in ids):
            return False
        return p.get("Name") in names

    def _new(self, guid):
        c = {
            "guid": guid or None,
            "started": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
            "ended": False, "team": None, "own_name": None, "own_shortcut": None,
            "ticks": 0, "poss_own": 0, "poss_opp": 0,
            "boost_n": 0, "boost_sum": 0.0, "boost_zero": 0, "boost_high": 0,
            "boost_now": None, "boost_samples": [],
            "touch_ground": 0, "touch_low": 0, "touch_high": 0,
            "thirds": [0, 0, 0], "halves": [0, 0],
            "ball_speed": [0, 0, 0], "ball_speed_sum": 0.0, "ball_speed_n": 0,
            "vehicle_available": False, "has_car_field": False,
            "car_n": 0, "ground": 0, "wall": 0, "air": 0,
            "super_n": 0, "super": 0, "speed_n": 0, "speed_sum": 0.0,
            "replay": False, "paused": False,
        }
        self.cur = c

    def _has_data(self, c):
        return bool(c and (c["ticks"] or c["touch_ground"] or c["touch_low"] or c["touch_high"]))

    def _start(self, guid):
        self._finish()
        self._new(guid)

    def _finish(self):
        c = self.cur
        if not c or c["ended"]:
            return
        c["ended"] = True
        if self._has_data(c):
            snap = self._summary(c)
            self.last = snap
            self.history = [h for h in self.history if not self._same(h, snap)]
            self.history.append(snap)
            self.history = self.history[-20:]
            self._save()
        p = self.probe
        if p and not p.get("logged") and p.get("ticks"):
            p["logged"] = True
            summary = self._probe_summary(p)
            self.log("FieldProbe " + json.dumps(summary, ensure_ascii=False, sort_keys=True))
            self._save_probe()

    @staticmethod
    def _same(a, b):
        if a.get("guid") and b.get("guid"):
            return a["guid"] == b["guid"]
        return a.get("started") == b.get("started")

    def _save(self):
        if not self.persist:
            return
        last = self.last
        if self.cur and not self.cur["ended"] and self._has_data(self.cur):
            last = self._summary(self.cur)
        try:
            os.makedirs(self.out, exist_ok=True)
            atomic_save(self.path, {"last": last, "history": self.history})
        except OSError as e:
            self.log(f"realtime save error: {e!r}")

    def _probe_summary(self, p):
        return {
            "guid": p["guid"],
            "live_ticks": p["ticks"],
            "replay_ticks": p["replay_ticks"],
            "keys": {k: sorted(v) for k, v in p["keys"].items()},
            "replay_keys": {k: sorted(v) for k, v in p["replay_keys"].items()},
            "field_counts": {k: dict(v) for k, v in p["counts"].items()},
            "BoostPickup": dict(p["pickups"]),
        }

    def _save_probe(self):
        if not self.persist or not self.probe:
            return
        try:
            os.makedirs(self.out, exist_ok=True)
            data = self._probe_summary(self.probe)
            data["last_own_player"] = self.probe.get("last_own_player")
            atomic_save(self.probe_path, data)
        except OSError as e:
            self.log(f"field probe save error: {e!r}")

    def finish(self):
        with self.lock:
            self._finish()

    def handle(self, ev, d):
        with self.lock:
            self._handle(ev, d)

    def _handle(self, ev, d):
        guid = d.get("MatchGuid") or None
        c = self.cur
        if ev == "MatchCreated":
            if c and not c["ended"] and (not guid or not c["guid"] or guid == c["guid"]):
                if guid:
                    self._set_guid(guid)
                return
            self._start(guid)
            return
        if ev in ("MatchEnded", "MatchDestroyed", "PodiumStart"):
            if c and (not guid or not c["guid"] or guid == c["guid"]):
                self._finish()
            return
        if ev == "ReplayCreated":
            self._finish()
            return
        if ev not in ("UpdateState", "BallHit", "BoostPickup", "MatchInitialized",
                      "MatchPaused", "MatchUnpaused"):
            return

        if ev == "UpdateState":
            g = d.get("Game") or {}
            if c and c["ended"]:
                if g.get("bHasWinner") or g.get("bReplay"):
                    return
                if guid and guid == c["guid"]:
                    return
                if not guid:
                    return
            new = (c is None or (c["ended"] and guid and guid != c["guid"])
                   or (c and guid and c["guid"] and guid != c["guid"]))
            if new:
                if g.get("bHasWinner") or g.get("bReplay"):
                    return
                players = d.get("Players") or []
                if not any(self._me(p) for p in players if isinstance(p, dict)):
                    # Still allow a replay-only state to be skipped.
                    return
                self._start(guid)
                c = self.cur
        if c is None:
            return
        if guid and not c["guid"]:
            if not c["ended"]:
                self._set_guid(guid)
        elif guid and c["guid"] and guid != c["guid"]:
            return
        if c["ended"]:
            return

        if ev == "MatchPaused":
            c["paused"] = True
        elif ev == "MatchUnpaused":
            c["paused"] = False
        elif ev == "UpdateState":
            self._state(c, d)
        elif ev == "BallHit":
            self._hit(c, d)
        elif ev == "BoostPickup":
            self._pickup(c, d)

    def _set_guid(self, guid):
        self.cur["guid"] = guid
        if self.probe and not self.probe.get("guid"):
            self.probe["guid"] = guid

    def _ensure_probe(self, c):
        p = self.probe
        if not p or p.get("owner") != id(c):
            p = {"owner": id(c), "guid": c["guid"], "ticks": 0, "replay_ticks": 0,
                 "keys": {"You": set(), "teammate": set(), "opponents": set()},
                 "replay_keys": {"You": set(), "teammate": set(), "opponents": set()},
                 "counts": {"You": {}, "teammate": {}, "opponents": {}},
                 "pickups": {"You": 0, "teammate": 0, "opponents": 0, "unknown": 0, "replay": 0},
                 "last_own_player": None, "logged": False}
            self.probe = p
        return p

    def _state(self, c, d):
        g = d.get("Game") or {}
        players = [p for p in (d.get("Players") or []) if isinstance(p, dict)]
        me = next((p for p in players if self._me(p)), None)
        replay = bool(g.get("bReplay"))
        c["replay"] = replay
        pbe = self._ensure_probe(c)
        if me is not None:
            c["team"] = me.get("TeamNum")
            c["own_name"] = me.get("Name")
            c["own_shortcut"] = me.get("Shortcut")
            if replay:
                pbe["replay_ticks"] += 1
            else:
                pbe["ticks"] += 1
                pbe["last_own_player"] = copy.deepcopy(me)
            for p in players:
                role = "You" if p is me else "teammate" if p.get("TeamNum") == me.get("TeamNum") else "opponents"
                if replay:
                    pbe["replay_keys"][role].update(p.keys())
                else:
                    pbe["keys"][role].update(p.keys())
                    counts = pbe["counts"][role]
                    for k in p:
                        counts[k] = counts.get(k, 0) + 1
            if not pbe["logged"] and (pbe["ticks"] + pbe["replay_ticks"]) % 150 == 1:
                self._save_probe()

        if g.get("bHasWinner"):
            self._finish()
            return
        if replay or c["paused"]:
            return
        team = c["team"]
        if team not in (0, 1):
            return
        c["ticks"] += 1
        ball = g.get("Ball") or {}
        bt = ball.get("TeamNum") if isinstance(ball, dict) else None
        if bt in (0, 1):
            if bt == team:
                c["poss_own"] += 1
            else:
                c["poss_opp"] += 1

        if me is not None:
            vehicle = any(k in me for k in VEHICLE_KEYS)
            if vehicle:
                c["vehicle_available"] = True
            if "bHasCar" in me:
                c["has_car_field"] = True
            destroyed = bool(me.get("bDemolished")) or (c["has_car_field"] and not me.get("bHasCar"))
            boost = me.get("Boost")
            if not numeric(boost):
                # Zero boost is omitted by the current game client.
                boost = 0 if vehicle and not destroyed else None
            if boost is not None and not destroyed:
                boost = max(0.0, min(100.0, float(boost)))
                c["boost_n"] += 1
                c["boost_sum"] += boost
                c["boost_zero"] += int(boost <= 0)
                c["boost_high"] += int(boost > 80)
                c["boost_now"] = round(boost)
                if c["boost_n"] % 10 == 1:
                    c["boost_samples"].append(round(boost))

            if vehicle and not destroyed:
                c["car_n"] += 1
                if me.get("bOnWall"):
                    c["wall"] += 1
                elif me.get("bOnGround"):
                    c["ground"] += 1
                else:
                    c["air"] += 1
                c["super_n"] += 1
                c["super"] += int(bool(me.get("bSupersonic")))
            if numeric(me.get("Speed")) and not destroyed:
                speed = float(me["Speed"])
                # Current clients send km/h; older documentation specifies UU/s.
                if speed > 400:
                    speed *= 0.036
                c["speed_n"] += 1
                c["speed_sum"] += speed
        if c["ticks"] % 150 == 0:
            self._save()

    def _hit(self, c, d):
        if c["replay"] or d.get("bReplay"):
            return
        names, _ = self.identity()
        mine = None
        for p in d.get("Players") or []:
            if not isinstance(p, dict):
                continue
            if (c["own_name"] is not None and p.get("Name") == c["own_name"]) or (
                c["own_name"] is None and p.get("Name") in names
            ):
                mine = p
                break
        if mine is None:
            return
        ball = d.get("Ball") or {}
        loc = ball.get("Location") or {}
        z = loc.get("Z", 0) if "Location" in ball else None
        y = loc.get("Y", 0) if "Location" in ball else None
        if not numeric(z):
            return
        # Same thresholds as the existing Air & Positioning tracker.
        if z < 140.0:
            c["touch_ground"] += 1
        elif z < 642.0:
            c["touch_low"] += 1
        else:
            c["touch_high"] += 1
        if numeric(y):
            team = mine.get("TeamNum", c["team"])
            if team == 1:
                y = -y
            c["thirds"][0 if y < -1706.67 else 1 if y <= 1706.67 else 2] += 1
            c["halves"][0 if y < 0 else 1] += 1
        spd = ball.get("PostHitSpeed")
        if numeric(spd):
            c["ball_speed_n"] += 1
            c["ball_speed_sum"] += float(spd)
            c["ball_speed"][0 if spd < 50 else 1 if spd < 85 else 2] += 1

    def _pickup(self, c, d):
        p = self._ensure_probe(c)
        pl = d.get("Player") or {}
        if c["replay"] or d.get("bReplay"):
            role = "replay"
        elif self._me(pl) or (c["own_name"] and pl.get("Name") == c["own_name"]):
            role = "You"
        elif pl.get("TeamNum") in (0, 1) and c["team"] in (0, 1):
            role = "teammate" if pl.get("TeamNum") == c["team"] else "opponents"
        else:
            role = "unknown"
        p["pickups"][role] += 1

    def _summary(self, c):
        poss = c["poss_own"] + c["poss_opp"]
        touches = c["touch_ground"] + c["touch_low"] + c["touch_high"]
        nt = sum(c["thirds"])
        ns = c["ball_speed_n"]
        samples = c["boost_samples"]
        if len(samples) > 120:
            step = (len(samples) - 1) / 119.0
            samples = [samples[round(i * step)] for i in range(120)]
        else:
            samples = list(samples)
        out = {
            "guid": c["guid"], "started": c["started"], "team": c["team"], "ticks": c["ticks"],
            "possession": {
                "own_pct": pct(c["poss_own"], poss) if poss else None,
                "opp_pct": pct(c["poss_opp"], poss) if poss else None,
                "own_ticks": c["poss_own"], "opp_ticks": c["poss_opp"],
            },
            "boost": {
                "avg": round(c["boost_sum"] / c["boost_n"], 1) if c["boost_n"] else None,
                "zero_pct": pct(c["boost_zero"], c["boost_n"]),
                "high_pct": pct(c["boost_high"], c["boost_n"]),
                "now": c["boost_now"], "samples": samples,
            },
            "touches": {
                "total": touches, "ground": c["touch_ground"],
                "air": c["touch_low"] + c["touch_high"],
                "low_air": c["touch_low"], "high_air": c["touch_high"],
            },
            "positioning": {
                "pct_def_third": pct(c["thirds"][0], nt),
                "pct_mid_third": pct(c["thirds"][1], nt),
                "pct_off_third": pct(c["thirds"][2], nt),
                "pct_own_half": pct(c["halves"][0], sum(c["halves"])),
                "pct_opp_half": pct(c["halves"][1], sum(c["halves"])),
            },
            "ball_speed": {
                "pct_slow": pct(c["ball_speed"][0], ns),
                "pct_fast": pct(c["ball_speed"][1], ns),
                "pct_hard": pct(c["ball_speed"][2], ns),
                "avg_kmh": round(c["ball_speed_sum"] / ns, 1) if ns else 0.0,
            },
            "car": None,
        }
        if c["vehicle_available"] and c["car_n"]:
            out["car"] = {
                "air_pct": pct(c["air"], c["car_n"]),
                "ground_pct": pct(c["ground"], c["car_n"]),
                "wall_pct": pct(c["wall"], c["car_n"]),
                "supersonic_pct": pct(c["super"], c["super_n"]),
                "avg_speed_kmh": round(c["speed_sum"] / c["speed_n"], 1) if c["speed_n"] else None,
            }
        return out

    def snapshot(self):
        with self.lock:
            c = self.cur
            if c and not c["ended"] and self._has_data(c):
                out = self._summary(c)
                out["mode"] = "live"
                out["label"] = "Live"
            elif c and not c["ended"]:
                # A new match starts clean; never present the previous match as live.
                out = self._summary(c)
                out["mode"] = "live"
                out["label"] = "Live · waiting for data"
            elif self.last:
                out = copy.deepcopy(self.last)
                out["mode"] = "last"
                out["label"] = "Last match"
            else:
                out = {"mode": "empty", "label": "No data yet"}
            return out

    def get_history(self, guid):
        if not guid:
            return None
        with self.lock:
            candidates = list(self.history)
            if self.last:
                candidates.append(self.last)
            for h in reversed(candidates):
                if h.get("guid") == guid:
                    out = copy.deepcopy(h)
                    out["mode"] = "history"
                    out["label"] = "Saved match"
                    return out
        return None

    def probe_snapshot(self):
        with self.lock:
            if not self.probe:
                return None
            out = self._probe_summary(self.probe)
            own = self.probe.get("last_own_player")
            out["last_own_player"] = None if own is None else {
                k: copy.deepcopy(v) for k, v in own.items() if k not in ("Loadout", "PrimaryId")
            }
            return out
