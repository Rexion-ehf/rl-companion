"""Session / history data for the kiosk view (reads ~/rl-stats summaries + index, read-only)."""
import datetime, glob, json, os, re

import rl_config
import rl_enrich

ME = rl_config.ME_NAMES

ARENAS = {
    "stadium_p": "DFH Stadium", "stadium_day_p": "DFH Stadium (Day)", "stadium_night_p": "DFH Stadium (Night)",
    "stadium_rainy_p": "DFH Stadium (Stormy)", "stadium_foggy_p": "DFH Stadium (Stormy)",
    "eurostadium_p": "Mannfield", "eurostadium_night_p": "Mannfield (Night)", "eurostadium_rainy_p": "Mannfield (Stormy)",
    "eurostadium_snowy_p": "Mannfield (Snowy)", "cs_p": "Champions Field", "cs_day_p": "Champions Field (Day)",
    "park_p": "Beckwith Park", "park_night_p": "Beckwith Park (Midnight)", "park_rainy_p": "Beckwith Park (Stormy)",
    "park_snowy_p": "Beckwith Park (Snowy)", "trainstation_p": "Urban Central", "trainstation_night_p": "Urban Central (Night)",
    "trainstation_dawn_p": "Urban Central (Dawn)", "underwater_p": "AquaDome", "chn_stadium_p": "Forbidden Temple",
    "chn_stadium_day_p": "Forbidden Temple (Day)", "uf_day_p": "Futura Garden", "uf_night_p": "Futura Garden (Night)",
    "eurostadium_dusk_p": "Mannfield (Dusk)", "wasteland_p": "Wasteland", "wasteland_night_p": "Wasteland (Night)",
    "neotokyo_p": "Neo Tokyo", "neotokyo_standard_p": "Neo Tokyo", "beach_p": "Salty Shores",
    "beach_night_p": "Salty Shores (Night)", "beach_night_grs_p": "Salty Shores (Salty Fest)",
    "ff_dusk_p": "Estadio Vida (Dusk)", "ff_p": "Estadio Vida", "music_p": "Neon Fields",
    "farm_p": "Farmstead", "farm_night_p": "Farmstead (Night)", "farm_hw_p": "Farmstead (Spooky)",
    "mall_day_p": "Boostfield Mall", "hoopsstadium_p": "Dunk House", "throwbackhockey_p": "Throwback Stadium (Snow Day)",
    "arc_p": "Starbase ARC", "arc_standard_p": "Starbase ARC", "utopiastadium_p": "Utopia Coliseum",
    "utopiastadium_dusk_p": "Utopia Coliseum (Dusk)", "utopiastadium_snow_p": "Utopia Coliseum (Snowy)",
    "wasteland_s_p": "Wasteland", "stadium_winter_p": "DFH Stadium (Snowy)", "eurostadium_snownight_p": "Mannfield (Snowy)",
    "swoosh_p": "Champions Field (NFL)", "stadium_race_day_p": "DFH Stadium (Circuit)", "park_day_p": "Beckwith Park (Day)",
    "outlaw_p": "Deadeye Canyon", "shattershot_p": "Core 707", "throwbackstadium_p": "Throwback Stadium",
    "cs_hw_p": "Champions Field (Halloween)", "farm_grs_p": "Farmstead (Pitched)", "stadium_day_10a_p": "DFH Stadium",
    "stadium_10a_p": "DFH Stadium",
}

def arena_name(code):
    if not code:
        return None
    k = code.lower()
    if k in ARENAS:
        return ARENAS[k]
    base = re.sub(r"_p$", "", code, flags=re.I).replace("_", " ")
    return base.title()

PLAYLISTS = dict(rl_enrich.PLAYLISTS)
PLAYLISTS.update({6: "Private Match", 7: "Season", 8: "Exhibition", 9: "Training", 12: "Ranked Solo Standard",
                  15: "Snow Day", 16: "Rocket Labs", 18: "Hoops", 19: "Rumble", 22: "Dropshot",
                  23: "Hoops", 26: "Dropshot", 29: "Dropshot", 30: "Snow Day", 34: "Tournament"})

def playlist_name(pid):
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return None
    return PLAYLISTS.get(pid, f"Playlist {pid}")

_SUM_PLAYER = re.compile(r"^  (\S.*?)\s{2,}(\S+)\s+score=(\S+) goals=(\S+) assists=(\S+) saves=(\S+) shots=(\S+) demos=(\S+)")

def parse_summary(path):
    try:
        lines = open(path, encoding="utf-8", errors="replace").read().splitlines()
    except OSError:
        return None
    s = {"players": [], "file": os.path.basename(path)}
    section = None
    for ln in lines:
        if ln.startswith("Match "):
            s["guid"] = ln[6:].strip()
        elif ln.startswith("Started:"):
            m = re.search(r"Started: (\S+ \S+)\s+Ended: (\S+ \S+) \((.*)\)\s*$", ln)
            if m:
                s["start"], s["end"], s["reason"] = m.group(1), m.group(2), m.group(3)
        elif ln.startswith("Arena:"):
            s["arena"] = ln[6:].strip()
        elif ln.startswith("PlaylistId:"):
            s["playlist_id"] = ln.split(":", 1)[1].strip()
        elif ln.startswith("Final score:"):
            m = re.match(r"Final score: (.+?) (\d+) - (\d+) (.+)$", ln)
            if m:
                s["teams"] = [m.group(1), m.group(4)]
                s["score"] = [int(m.group(2)), int(m.group(3))]
        elif ln.startswith("Winner:"):
            s["winner"] = ln.split(":", 1)[1].strip()
        elif ln.startswith("Players:"):
            section = "players"
        elif ln.startswith(("Goals:", "Saves:", "Demolitions:")):
            section = None
        elif section == "players":
            m = _SUM_PLAYER.match(ln)
            if m:
                num = lambda x: None if x == "?" else int(x)
                s["players"].append({"name": m.group(1).strip(), "team": m.group(2), "score": num(m.group(3)),
                                     "goals": num(m.group(4)), "assists": num(m.group(5)), "saves": num(m.group(6)),
                                     "shots": num(m.group(7)), "demos": num(m.group(8))})
    return s

def _index_ranks(out_dir):
    ranks = {}
    try:
        for ln in open(os.path.join(out_dir, "index.jsonl"), encoding="utf-8"):
            try:
                r = json.loads(ln)
            except ValueError:
                continue
            if r.get("own_rank"):
                ranks.setdefault(r.get("file"), r["own_rank"])
    except OSError:
        pass
    return ranks

def _duration_s(s):
    try:
        a = datetime.datetime.strptime(s["start"], "%Y-%m-%d %H:%M:%S")
        b = datetime.datetime.strptime(s["end"], "%Y-%m-%d %H:%M:%S")
        return (b - a).total_seconds()
    except Exception:
        return 0

def collect_matches(out_dir, day=None):
    """Real matches (one per match), oldest first, with local player result."""
    ranks = _index_ranks(out_dir)
    raw = []
    for p in sorted(glob.glob(os.path.join(out_dir, "2*.summary.txt"))):
        s = parse_summary(p)
        if not s or "start" not in s or not s.get("players"):
            continue
        if not any(pl["name"] in ME for pl in s["players"]):
            continue
        if len([pl for pl in s["players"]]) < 2:
            continue
        if s.get("reason") == "new match created":
            continue
        if str(s.get("playlist_id")) in ("9", "8") :  # training / exhibition offline
            continue
        raw.append(s)
    # merge duplicates of the same match (MatchEnded file + post-match 'left match' file)
    merged = []
    for s in raw:
        dup = None
        for m in merged:
            same_guid = s.get("guid") not in (None, "noguid") and s.get("guid") == m.get("guid")
            close = False
            try:
                gap = (datetime.datetime.strptime(s["start"], "%Y-%m-%d %H:%M:%S") -
                       datetime.datetime.strptime(m["end"], "%Y-%m-%d %H:%M:%S")).total_seconds()
                close = 0 <= gap <= 5 and s.get("score") == m.get("score") and \
                    sorted(p["name"] for p in s["players"]) == sorted(p["name"] for p in m["players"])
            except Exception:
                pass
            if same_guid or close:
                dup = m
                break
        if dup is None:
            merged.append(dict(s))
        else:
            if dup.get("reason") != "MatchEnded" and s.get("reason") == "MatchEnded":
                keep_start = min(dup["start"], s["start"])
                dup.update(s)
                dup["start"] = keep_start
            if not dup.get("winner") and s.get("winner"):
                dup["winner"] = s["winner"]
            dup.setdefault("files", [dup["file"]]).append(s["file"])
    out = []
    for m in merged:
        if day and not m["start"].startswith(day):
            continue
        teams = m.get("teams") or ["Blue", "Orange"]
        score = m.get("score") or [0, 0]
        me = next((p for p in m["players"] if p["name"] in ME), None)
        my_team = me["team"] if me else "?"
        result = None
        if my_team in teams and score[0] != score[1]:
            mine = score[teams.index(my_team)]
            theirs = score[1 - teams.index(my_team)]
            result = "W" if mine > theirs else "L"
        elif m.get("winner") and my_team in teams:
            result = "W" if m["winner"] == my_team else "L"
        if m.get("reason") != "MatchEnded" and score[0] == score[1]:
            continue  # abandoned / unfinished with a tie: not a result
        opp = [p["name"] for p in m["players"] if p["name"] not in ME and p["team"] in teams and (my_team not in teams or p["team"] != my_team)]
        mates = [p["name"] for p in m["players"] if p["name"] not in ME and my_team in teams and p["team"] == my_team]
        rank = None
        for f in [m["file"]] + m.get("files", []):
            if f in ranks:
                rank = ranks[f]
                break
        out.append({
            "start": m["start"], "end": m.get("end"), "time": m["start"][11:16],
            "playlist": playlist_name(m.get("playlist_id")), "arena": arena_name(m.get("arena")),
            "teams": teams, "score": score, "my_team": my_team, "result": result,
            "completed": m.get("reason") == "MatchEnded", "reason": m.get("reason"),
            "opponents": opp, "teammates": mates,
            "players": m["players"], "own_rank": rank,
            "duration_min": round(_duration_s(m) / 60, 1),
        })
    out.sort(key=lambda x: x["start"])
    _attach_ranks(out)
    return out

def _attach_ranks(matches):
    """Fill own_rank from Launch.log queue entries (works for matches logged before rank logging existed)."""
    try:
        entries = rl_enrich.parse_launch_log()
    except Exception:
        entries = []
    if not entries:
        return
    for m in matches:
        if m.get("own_rank"):
            continue
        try:
            t = datetime.datetime.strptime(m["start"], "%Y-%m-%d %H:%M:%S").astimezone()
        except ValueError:
            continue
        r = rl_enrich.own_rank_at(t, entries)
        if r:
            m["own_rank"] = {k: r.get(k) for k in ("tier", "tier_name", "mmr", "playlist", "change")}

def session(out_dir, day=None):
    day = day or datetime.datetime.now().strftime("%Y-%m-%d")
    ms = collect_matches(out_dir, day)
    wins = sum(1 for m in ms if m["result"] == "W")
    losses = sum(1 for m in ms if m["result"] == "L")
    ranks = {}
    trend = {}
    try:
        for e in rl_enrich.parse_launch_log():
            if e["time"].strftime("%Y-%m-%d") != day or e.get("tier") is None:
                continue
            pl = e.get("playlist") or "?"
            ranks[pl] = {"tier_name": e["tier_name"], "tier": e["tier"], "mmr": e["mmr"],
                         "time": e["time"].strftime("%H:%M")}
            if e.get("mmr") is not None:
                trend.setdefault(pl, []).append(round(e["mmr"], 3))
    except Exception:
        pass
    slim = [{k: m[k] for k in ("time", "playlist", "arena", "score", "teams", "my_team", "result", "opponents",
                               "teammates", "completed", "own_rank")} for m in ms]
    last = None
    if ms:
        last = dict(ms[-1])
    return {"day": day, "wins": wins, "losses": losses, "matches": slim[-12:], "count": len(ms),
            "ranks": ranks, "trend": trend, "last": last}


# ---------------------------------------------------------------- head-to-head history
def _name_ids(out_dir):
    """player name -> PrimaryId, from PlayerJoined events in all logged match files."""
    ids = {}
    for p in sorted(glob.glob(os.path.join(out_dir, "2*.jsonl"))):
        try:
            with open(p, encoding="utf-8", errors="replace") as f:
                for ln in f:
                    if '"PlayerJoined"' not in ln:
                        continue
                    try:
                        d = json.loads(ln).get("Data") or {}
                    except ValueError:
                        continue
                    n, pid = d.get("PlayerName"), d.get("PrimaryId")
                    if n and pid:
                        ids[n] = pid
        except OSError:
            continue
    return ids

def _my_score(m):
    t = m.get("teams") or ["Blue", "Orange"]
    sc = m.get("score") or [0, 0]
    if m.get("my_team") == t[1]:
        return sc[1], sc[0]
    return sc[0], sc[1]

def _blank(name):
    return {"name": name, "names": [], "id": None, "sources": [],
            "vs": {"games": 0, "wins": 0, "losses": 0, "goals_for": 0, "goals_against": 0, "last": None},
            "with": {"games": 0, "wins": 0, "losses": 0, "goals_for": 0, "goals_against": 0, "last": None}}


DEMOS_DIR_DEFAULT = rl_config.DEMOS_DIR
RRROCKET_BIN = rl_config.RRROCKET_BIN
ME_STEAM_IDS = rl_config.ME_STEAM_IDS


def _parse_replay_dt(date_str, mtime):
    if date_str:
        for fmt in ("%Y-%m-%d %H-%M-%S", "%Y-%m-%d:%H-%M", "%Y-%m-%d %H:%M:%S"):
            try:
                return datetime.datetime.strptime(date_str.strip(), fmt)
            except ValueError:
                pass
    return datetime.datetime.fromtimestamp(mtime)


def _scan_replay_matches(out_dir):
    """Return list of match dicts from all .replay headers in Demos + replays/*.analysis.json, cached on disk."""
    import subprocess
    cache_path = os.path.join(out_dir, "replay_players_cache.json")
    cache = {}
    if os.path.isfile(cache_path):
        try:
            with open(cache_path) as f:
                cache = json.load(f) or {}
        except Exception:
            cache = {}

    changed = False
    by_id = {}

    # 1. Read already-analyzed JSONs in out_dir/replays/
    rdir = os.path.join(out_dir, "replays")
    if os.path.isdir(rdir):
        for fn in os.listdir(rdir):
            if not fn.endswith(".analysis.json"):
                continue
            fp = os.path.join(rdir, fn)
            try:
                st = os.stat(fp)
                ck = f"an:{fn}:{st.st_mtime_ns}"
                if ck in cache:
                    rec = cache[ck]
                else:
                    with open(fp) as f:
                        d = json.load(f)
                    ps = d.get("players") or []
                    me = next((p for p in ps if p.get("is_me") or p.get("name") in ME or str(p.get("online_id") or "") in ME_STEAM_IDS), None)
                    if not me:
                        rec = None
                    else:
                        mt = me.get("team")
                        sc = d.get("score") or [0, 0]
                        gf, ga = (sc[0], sc[1]) if mt == 0 else (sc[1], sc[0])
                        res = "W" if gf > ga else ("L" if gf < ga else None)
                        opps = [(p.get("name"), str(p.get("online_id") or "")) for p in ps if p.get("team") != mt and p.get("name")]
                        mates = [(p.get("name"), str(p.get("online_id") or "")) for p in ps if p.get("team") == mt and p is not me and p.get("name")]
                        dt = _parse_replay_dt(d.get("date"), st.st_mtime)
                        rec = {
                            "rid": d.get("id") or fn.split(".")[0],
                            "guid": d.get("match_guid") or "",
                            "start": dt.strftime("%Y-%m-%d %H:%M:%S"),
                            "ts": dt.timestamp(),
                            "result": res,
                            "gf": int(gf), "ga": int(ga),
                            "playlist": d.get("playlist_name") or "",
                            "opponents": opps, "teammates": mates,
                            "source": "replays",
                        }
                    cache[ck] = rec
                    changed = True
                if rec:
                    by_id[rec["rid"]] = rec
            except Exception:
                continue

    # 2. Header-only scan of all .replay files in Demos folder
    if os.path.isdir(DEMOS_DIR_DEFAULT) and os.path.isfile(RRROCKET_BIN):
        for fn in os.listdir(DEMOS_DIR_DEFAULT):
            if not fn.endswith(".replay"):
                continue
            rid = os.path.splitext(fn)[0]
            if rid in by_id:
                continue
            fp = os.path.join(DEMOS_DIR_DEFAULT, fn)
            try:
                st = os.stat(fp)
                ck = f"rp:{fn}:{st.st_mtime_ns}"
                if ck in cache:
                    rec = cache[ck]
                else:
                    proc = subprocess.run([RRROCKET_BIN, fp], capture_output=True, text=True, timeout=10)
                    if proc.returncode != 0:
                        rec = None
                    else:
                        raw = json.loads(proc.stdout)
                        props = raw.get("properties") or {}
                        ps = props.get("PlayerStats") or []
                        me = next((p for p in ps if (p.get("Name") in ME) or (str(p.get("OnlineID") or "") in ME_STEAM_IDS)), None)
                        if not me:
                            rec = None
                        else:
                            mt = int(me.get("Team") or 0)
                            b_sc = int(props.get("Team0Score") or 0)
                            o_sc = int(props.get("Team1Score") or 0)
                            gf, ga = (b_sc, o_sc) if mt == 0 else (o_sc, b_sc)
                            res = "W" if gf > ga else ("L" if gf < ga else None)
                            opps = [(p.get("Name"), str(p.get("OnlineID") or "")) for p in ps if int(p.get("Team") or 0) != mt and p.get("Name")]
                            mates = [(p.get("Name"), str(p.get("OnlineID") or "")) for p in ps if int(p.get("Team") or 0) == mt and p is not me and p.get("Name")]
                            dt = _parse_replay_dt(props.get("Date"), st.st_mtime)
                            rec = {
                                "rid": props.get("Id") or rid,
                                "guid": props.get("MatchGUID") or "",
                                "start": dt.strftime("%Y-%m-%d %H:%M:%S"),
                                "ts": dt.timestamp(),
                                "result": res,
                                "gf": gf, "ga": ga,
                                "playlist": "",
                                "opponents": opps, "teammates": mates,
                                "source": "replays",
                            }
                    cache[ck] = rec
                    changed = True
                if rec:
                    by_id[rec["rid"]] = rec
            except Exception:
                continue

    if changed:
        try:
            tmp = cache_path + ".tmp"
            with open(tmp, "w") as f:
                json.dump(cache, f)
            os.replace(tmp, cache_path)
        except OSError:
            pass

    return sorted(by_id.values(), key=lambda r: r.get("start") or "")


def head_to_head(out_dir):
    """All-time history per other player, combining logged matches + all local Demos replays (deduped)."""
    ms = collect_matches(out_dir)
    ids = _name_ids(out_dir)
    players = {}      # key -> record
    name_key = {}     # name -> key
    id_key = {}       # id -> key

    # Track logged matches for deduplication against replays
    logged_guids = set()
    logged_sigs = []  # (ts, set_of_lower_names)

    def _add_player_meeting(n, pid, role, res, gf, ga, meeting, src_tag):
        if not n or n in ME or n.startswith("*"):
            return
        if pid in ("0", "None", ""):
            pid = None
        key = id_key.get(pid) if pid else None
        if key is None:
            key = name_key.get(n) or name_key.get(n.lower())
        if key is None:
            key = pid or ("name:" + n.lower())
            players[key] = _blank(n)
        rec = players[key]
        rec["name"] = n
        if n not in rec["names"]:
            rec["names"].append(n)
        if pid and not rec["id"]:
            rec["id"] = pid
        if src_tag and src_tag not in rec["sources"]:
            rec["sources"].append(src_tag)
        name_key[n] = key
        name_key[n.lower()] = key
        if pid:
            id_key[pid] = key
        r = rec[role]
        r["games"] += 1
        if res == "W":
            r["wins"] += 1
        elif res == "L":
            r["losses"] += 1
        r["goals_for"] += gf
        r["goals_against"] += ga
        if r["last"] is None or (meeting.get("start") or "") >= (r["last"].get("start") or ""):
            r["last"] = meeting

    for m in ms:
        gf, ga = _my_score(m)
        if m.get("guid"):
            logged_guids.add(m["guid"])
        try:
            dt = datetime.datetime.strptime(m["start"], "%Y-%m-%d %H:%M:%S")
            when = dt.strftime("%-d %b %H:%M")
            mts = dt.timestamp()
        except ValueError:
            when = m["start"]
            mts = 0.0
        pset = {n.lower() for n in (m.get("opponents") or []) + (m.get("teammates") or []) if n}
        if mts:
            logged_sigs.append((mts, pset))
        meeting = {"start": m["start"], "when": when, "result": m.get("result"),
                   "score": f"{gf}–{ga}", "goals_for": gf, "goals_against": ga,
                   "playlist": m.get("playlist"), "completed": m.get("completed"), "source": "logs"}
        for role, names in (("vs", m.get("opponents") or []), ("with", m.get("teammates") or [])):
            for n in names:
                _add_player_meeting(n, ids.get(n), role, m.get("result"), gf, ga, meeting, "logs")

    # Merge replays not already represented in logged matches
    replay_added = 0
    for rm in _scan_replay_matches(out_dir):
        if rm.get("guid") and rm["guid"] in logged_guids:
            continue
        r_names = {n.lower() for n, _ in (rm.get("opponents") or []) + (rm.get("teammates") or []) if n}
        rts = rm.get("ts") or 0.0
        dup = False
        for mts, pset in logged_sigs:
            if abs(rts - mts) <= 900 and r_names and pset and (r_names & pset):
                dup = True
                break
        if dup:
            continue
        replay_added += 1
        try:
            dt = datetime.datetime.strptime(rm["start"], "%Y-%m-%d %H:%M:%S")
            when = dt.strftime("%-d %b")
        except ValueError:
            when = rm["start"][:10]
        gf, ga = rm.get("gf", 0), rm.get("ga", 0)
        meeting = {"start": rm["start"], "when": when, "result": rm.get("result"),
                   "score": f"{gf}–{ga}", "goals_for": gf, "goals_against": ga,
                   "playlist": rm.get("playlist") or "", "completed": True, "source": "replays"}
        for role, pairs in (("vs", rm.get("opponents") or []), ("with", rm.get("teammates") or [])):
            for n, oid in pairs:
                _add_player_meeting(n, oid or ids.get(n), role, rm.get("result"), gf, ga, meeting, "replays")

    by_name = {}
    for key, rec in players.items():
        for n in rec["names"]:
            by_name[n] = rec
            by_name[n.lower()] = rec
    opps = sorted((r for r in players.values() if r["vs"]["games"]),
                  key=lambda r: ((r["vs"]["last"] or {}).get("start") or ""), reverse=True)
    opps.sort(key=lambda r: -r["vs"]["games"])
    mates = sorted((r for r in players.values() if r["with"]["games"]),
                   key=lambda r: ((r["with"]["last"] or {}).get("start") or ""), reverse=True)
    mates.sort(key=lambda r: -r["with"]["games"])
    slim = lambda r: {"name": r["name"], "id": r["id"], "sources": r["sources"], "vs": r["vs"], "with": r["with"]}
    return {"matches": len(ms) + replay_added, "logged_matches": len(ms), "replay_matches": replay_added,
            "players": players, "by_name": by_name, "by_id": {r["id"]: r for r in players.values() if r["id"]},
            "opponents": [slim(r) for r in opps], "teammates": [slim(r) for r in mates]}

def h2h_lookup(h, name=None, pid=None):
    if pid and pid in h["by_id"]:
        return h["by_id"][pid]
    if name:
        return h["by_name"].get(name) or h["by_name"].get(name.lower())
    return None

def h2h_public(h):
    """Compact form for /state: keyed by player name (case-preserved + lowercase fallback)."""
    bn = {}
    for n, r in h["by_name"].items():
        if n == r["name"] or n not in bn:
            bn[n] = {"name": r["name"], "id": r["id"], "sources": r.get("sources") or ["logs"], "vs": r["vs"], "with": r["with"]}
    return {"matches": h["matches"], "logged_matches": h.get("logged_matches", h["matches"]),
            "replay_matches": h.get("replay_matches", 0),
            "by_name": bn, "opponents": h["opponents"], "teammates": h["teammates"]}
