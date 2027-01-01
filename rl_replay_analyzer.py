#!/usr/bin/env python3
"""Rocket League .replay analyzer using rrrocket (--network-parse).

Parses a .replay file via ~/.local/bin/rrrocket, computes per-player positioning,
speed, air time, boost stats, touches, goals (with last-touch / own-goal detection),
24x32 field heatmaps for the local player and ball, and links to index.jsonl matches.
"""
import datetime
import glob
import json
import math
import os
import subprocess
import sys
import rl_config

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    import rl_kiosk_data
except Exception:
    rl_kiosk_data = None

RRROCKET_BIN = rl_config.RRROCKET_BIN
ME_NAMES = rl_config.ME_NAMES
ME_STEAM_IDS = rl_config.ME_STEAM_IDS

# Field & gameplay thresholds (Unreal Units, standard Ballchasing conventions)
FIELD_X = 4096.0
FIELD_Y = 5120.0
THIRD_Y = FIELD_Y / 3.0        # 1706.67 UU
SPEED_SUPERSONIC = 2200.0      # UU/s
SPEED_BOOST = 1410.0           # UU/s
Z_GROUND = 100.0               # UU
Z_HIGH_AIR = 642.0             # UU (crossbar height)
UU_TO_KMH = 0.036

HEAT_X = 24
HEAT_Y = 32


def is_me_player(name, online_id=None):
    if name in ME_NAMES:
        return True
    if online_id and str(online_id) in ME_STEAM_IDS:
        return True
    return False


def _arena_name(code):
    if rl_kiosk_data:
        return rl_kiosk_data.arena_name(code)
    return code or ""


def _playlist_name(pid):
    if rl_kiosk_data:
        return rl_kiosk_data.playlist_name(pid)
    return f"Playlist {pid}" if pid is not None else ""


def _parse_replay_date(date_str, fallback_ts=None):
    if date_str:
        for fmt in ("%Y-%m-%d %H-%M-%S", "%Y-%m-%d:%H-%M", "%Y-%m-%d %H:%M:%S"):
            try:
                dt = datetime.datetime.strptime(date_str.strip(), fmt)
                return dt.replace(tzinfo=datetime.datetime.now().astimezone().tzinfo)
            except ValueError:
                pass
    if fallback_ts:
        return datetime.datetime.fromtimestamp(fallback_ts).astimezone()
    return datetime.datetime.now().astimezone()


def _heat_bin(x, y):
    bx = int((x + FIELD_X) / (2.0 * FIELD_X) * HEAT_X)
    by = int((y + FIELD_Y) / (2.0 * FIELD_Y) * HEAT_Y)
    bx = max(0, min(HEAT_X - 1, bx))
    by = max(0, min(HEAT_Y - 1, by))
    return bx, by


def _link_logged_match(stats_dir, match_guid, replay_dt, player_names, scores):
    idx_path = os.path.join(stats_dir, "index.jsonl")
    if not os.path.exists(idx_path):
        return None
    best = None
    best_diff = 999999
    pset = {p.lower() for p in player_names if p}
    try:
        with open(idx_path) as f:
            for ln in f:
                ln = ln.strip()
                if not ln:
                    continue
                try:
                    rec = json.loads(ln)
                except ValueError:
                    continue
                if match_guid and rec.get("guid") == match_guid:
                    # Prefer MatchEnded entry if multiple exist for same guid
                    if best is None or rec.get("reason") == "MatchEnded":
                        best = rec
                        best_diff = 0
                    continue
                if best_diff == 0:
                    continue
                # Fallback: date within 20 min and overlapping players
                st = rec.get("start")
                if not st:
                    continue
                try:
                    mdt = datetime.datetime.fromisoformat(st)
                    diff = abs((replay_dt - mdt).total_seconds())
                except Exception:
                    continue
                if diff <= 1200:
                    rplayers = {p.lower() for p in (rec.get("players") or [])}
                    if pset and rplayers and len(pset & rplayers) >= min(2, len(pset)):
                        if diff < best_diff:
                            best = rec
                            best_diff = diff
    except OSError:
        return None
    if not best:
        return None
    out = {
        "file": best.get("file"),
        "guid": best.get("guid"),
        "start": best.get("start"),
        "reason": best.get("reason"),
    }
    if best.get("own_rank"):
        out["own_rank"] = best["own_rank"]
    if best.get("opponents"):
        out["opponents"] = best["opponents"]
    return out


# ---------------------------------------------------------------- team rotation (v1.4.0)
# Roles are judged from per-frame car positions of the whole team, in team coordinates
# (own goal at negative Y). "Depth" = Y toward the opponent goal.
ROT_AHEAD_UU = 800.0          # teammate must be this much further up-field to count as "forward"
ROT_DBL_BALL_UU = 900.0      # double commit: both cars this close to the ball ...
ROT_DBL_SIDE_UU = 500.0      # ... and within this depth of each other (side by side)
ROT_DBL_APART_UU = 1200.0    # ... and this close to each other
ROT_MIN_EVENT_S = 0.4        # ignore blips shorter than this
ROT_CUT_WINDOW_S = 1.5       # teammate touched this recently before my touch ...
ROT_CUT_BEHIND_UU = 300.0    # ... and I was this much further back than that teammate = I cut in


def _rot_pct(v, tot):
    return round(100.0 * v / tot, 1) if tot > 0 else 0.0


def compute_rotation(samples, my_name, my_team, touch_events=None):
    """Deterministic team-rotation analysis for the local player.

    samples: list of (frame_idx, dt, (ball_x, ball_y), [(name, team, x, y, vx, vy), ...])
    touch_events: list of (frame_idx, time_s, player_name, team)

    Metrics (seconds and % of active play with a teammate on the field):
      cover          - me in my defensive third, last man, a teammate >= 800 UU further up-field (good rotation)
      def_play       - me in my defensive third while the ball is in our defensive third (defending)
      stacked_back   - me in my defensive third, ball not there, a teammate as deep as me or deeper
      no_one_back    - whole team up-field while the ball is behind everyone in our half
      double_commit  - me and a teammate both within 900 UU of the ball, side by side
      ball_chase     - teammate already on the ball (<450 UU), I drive in on it (<1300 UU) and I am not last man
      cut_rotation   - I touch the ball within 1.5 s after a teammate's touch while I was behind that teammate
    1v1 / no teammate present: applicable=False, no team metrics.
    """
    out = {"applicable": False, "team_size": None, "active_s": 0.0}
    if not samples or my_name is None or my_team not in (0, 1):
        out["reason"] = "no data"
        return out
    sign = 1.0 if my_team == 0 else -1.0
    keys = ("cover", "def_play", "stacked", "def_other", "no_one_back", "double_commit", "ball_chase")
    acc = {k: 0.0 for k in keys}
    acc.update({"team": 0.0, "def_third": 0.0, "last_man": 0.0, "first_man": 0.0})
    max_team = 1
    flags = []          # (frame_idx, dt, dict or None, is_last, is_first)
    pos_at = {}         # frame_idx -> {name: (x, y)} for my team
    for fi, dt, (bx, by), cars in samples:
        me = None
        mates = []
        for nm, tm, x, y, vx, vy in cars:
            if tm != my_team:
                continue
            c = {"name": nm, "x": x * sign, "y": y * sign, "vx": vx * sign, "vy": vy * sign}
            if nm == my_name:
                me = c
            else:
                mates.append(c)
        if me is None or not mates:
            flags.append((fi, dt, None, False, False))
            continue
        pos_at[fi] = {c["name"]: (c["x"], c["y"]) for c in [me] + mates}
        max_team = max(max_team, 1 + len(mates))
        nby = by * sign
        nbx = bx * sign

        def dist(c):
            return math.hypot(c["x"] - nbx, c["y"] - nby)
        team = [me] + mates
        d_me = dist(me)
        deepest = min(c["y"] for c in team)
        is_last = me["y"] <= deepest + 150.0
        is_first = d_me <= min(dist(c) for c in mates) + 1e-6
        f = {k: False for k in keys}
        in_def = me["y"] < -THIRD_Y
        mate_forward = any(c["y"] >= me["y"] + ROT_AHEAD_UU for c in mates)
        if in_def:
            acc["def_third"] += dt
            if is_last and mate_forward:
                f["cover"] = True
            elif nby < -THIRD_Y:
                f["def_play"] = True
            elif any(c["y"] <= me["y"] + 300.0 for c in mates):
                f["stacked"] = True
            else:
                f["def_other"] = True
        if nby < 0 and all(nby < c["y"] - 1000.0 for c in team) and all(c["y"] > -THIRD_Y for c in team):
            f["no_one_back"] = True
        for c in mates:
            if d_me < ROT_DBL_BALL_UU and dist(c) < ROT_DBL_BALL_UU and abs(c["y"] - me["y"]) < ROT_DBL_SIDE_UU \
                    and math.hypot(c["x"] - me["x"], c["y"] - me["y"]) < ROT_DBL_APART_UU:
                f["double_commit"] = True
                break
        for c in mates:
            if dist(c) < 450.0 and d_me < 1300.0 and d_me > dist(c) and not is_last:
                tx, ty = nbx - me["x"], nby - me["y"]
                if me["vx"] * tx + me["vy"] * ty > 0 and math.hypot(me["vx"], me["vy"]) > 600.0:
                    f["ball_chase"] = True
                    break
        flags.append((fi, dt, f, is_last, is_first))

    n = len(flags)
    keep = [set() for _ in range(n)]
    for key in keys:
        i = 0
        while i < n:
            fi_ = flags[i][2]
            if fi_ and fi_.get(key):
                j = i
                dur = 0.0
                while j < n and flags[j][2] and flags[j][2].get(key):
                    dur += flags[j][1]
                    j += 1
                if dur >= ROT_MIN_EVENT_S or key in ("cover", "def_play", "stacked", "def_other"):
                    for k in range(i, j):
                        keep[k].add(key)
                i = j
            else:
                i += 1
    for i, fl in enumerate(flags):
        if fl[2] is None:
            continue
        dt = fl[1]
        acc["team"] += dt
        if fl[3]:
            acc["last_man"] += dt
        if fl[4]:
            acc["first_man"] += dt
        for key in keep[i]:
            acc[key] += dt
    if acc["team"] <= 0:
        out["reason"] = "no teammate on field (1v1)"
        out["team_size"] = 1
        return out

    # Cut rotation: my touch shortly after a teammate touch, while I was behind that teammate.
    cuts = 0
    my_touches = 0
    mate_names = set()
    for p in pos_at.values():
        mate_names.update(p.keys())
    mate_names.discard(my_name)
    ev = sorted(touch_events or [], key=lambda e: e[0])
    frame_keys = sorted(pos_at.keys())
    import bisect
    for i, (fi, t, nm, tm) in enumerate(ev):
        if nm != my_name:
            continue
        my_touches += 1
        for j in range(i - 1, -1, -1):
            pf, pt, pn, ptm = ev[j]
            if t - pt > ROT_CUT_WINDOW_S:
                break
            if pn == my_name or pn not in mate_names:
                continue
            k = bisect.bisect_right(frame_keys, fi) - 1
            if k < 0:
                break
            pos = pos_at[frame_keys[k]]
            if my_name in pos and pn in pos and pos[my_name][1] < pos[pn][1] - ROT_CUT_BEHIND_UU:
                cuts += 1
            break

    tot = acc["team"]
    out.update({
        "applicable": True,
        "team_size": max_team,
        "active_s": round(tot, 1),
        "pct_last_man": _rot_pct(acc["last_man"], tot),
        "pct_first_man": _rot_pct(acc["first_man"], tot),
        "def_third_s": round(acc["def_third"], 1),
        "pct_def_third": _rot_pct(acc["def_third"], tot),
        "cover_s": round(acc["cover"], 1),
        "pct_cover": _rot_pct(acc["cover"], tot),
        "pct_cover_of_def_third": _rot_pct(acc["cover"], acc["def_third"]),
        "pct_def_play_of_def_third": _rot_pct(acc["def_play"], acc["def_third"]),
        "stacked_back_s": round(acc["stacked"], 1),
        "pct_stacked_back": _rot_pct(acc["stacked"], tot),
        "pct_stacked_of_def_third": _rot_pct(acc["stacked"], acc["def_third"]),
        "pct_def_other_of_def_third": _rot_pct(acc["def_other"], acc["def_third"]),
        "no_one_back_s": round(acc["no_one_back"], 1),
        "pct_no_one_back": _rot_pct(acc["no_one_back"], tot),
        "double_commit_s": round(acc["double_commit"], 1),
        "pct_double_commit": _rot_pct(acc["double_commit"], tot),
        "ball_chase_s": round(acc["ball_chase"], 1),
        "pct_ball_chase": _rot_pct(acc["ball_chase"], tot),
        "cut_rotation": cuts,
        "my_touches": my_touches,
    })
    justified = out["pct_cover_of_def_third"] + out["pct_def_play_of_def_third"]
    out["pct_justified_of_def_third"] = round(min(100.0, justified), 1)
    return out


def build_rotation_review(analysis_like):
    """Per-replay review: rotation-aware weaknesses and positives (deterministic)."""
    pass


def build_replay_review(analysis, air_avg_10=None):
    """Deterministic per-replay review: weaknesses + positives, rotation-aware in team modes.

    Team modes (2v2/3v3, teammate on the field): time in the defensive third is judged by
    team roles. Defensive-third time spent as last man while a teammate is forward, or while
    the ball itself is in our defensive third, is good rotation / defending and is never a
    weakness. Only real rotation errors are flagged.
    1v1: unchanged individual rules (no team-rotation logic).
    """
    weaknesses = []
    positives = []
    me = next((p for p in (analysis.get("players") or []) if p.get("is_me")), None)
    if not me:
        return {"weaknesses": [], "positives": [], "rotation_applied": False}
    pos = me.get("positioning") or {}
    air = me.get("air") or {}
    spd = me.get("speed") or {}
    bst = me.get("boost") or {}
    ha = float(air.get("pct_high_air") or 0.0)
    la = float(air.get("pct_low_air") or 0.0)
    def3 = float(pos.get("pct_def_third") or 0.0)
    off3 = float(pos.get("pct_off_third") or 0.0)
    zero_b = float(bst.get("pct_zero") or 0.0)
    shots = int(me.get("shots") or 0)
    saves = int(me.get("saves") or 0)
    goals = int(me.get("goals") or 0)
    demos = int(me.get("demos") or 0)
    super_p = float(spd.get("pct_supersonic") or 0.0)
    ha_ref = float(air_avg_10) if air_avg_10 is not None else 4.5
    rot = analysis.get("rotation") or {}
    team_mode = bool(rot.get("applicable"))

    if ha < max(2.5, ha_ref - 1.0):
        weaknesses.append((100 - ha, f"Low high-air time ({ha:.1f}% vs {ha_ref:.1f}% avg) — challenge earlier in the air."))
    if zero_b >= 18.0:
        weaknesses.append((zero_b * 2, f"Ran out of boost too often ({zero_b:.0f}% at zero boost) — grab small pads."))
    if shots <= 1:
        weaknesses.append((55, f"Only {shots} shot{'s' if shots != 1 else ''} on target — look for more shots on net."))
    if super_p < 5.0:
        weaknesses.append((35, f"Slow rotation speed ({super_p:.1f}% supersonic)."))

    if not team_mode:
        if def3 >= 46.0:
            weaknesses.append((def3, f"Too much time in defensive third ({def3:.0f}%) — push up after clears."))
        if off3 < 18.0:
            weaknesses.append((45, f"Low offensive pressure ({off3:.0f}% in attacking third)."))
    else:
        nob = float(rot.get("pct_no_one_back") or 0.0)
        dbl = float(rot.get("pct_double_commit") or 0.0)
        chase = float(rot.get("pct_ball_chase") or 0.0)
        stacked = float(rot.get("pct_stacked_back") or 0.0)
        cuts = int(rot.get("cut_rotation") or 0)
        if nob >= 3.0:
            weaknesses.append((60 + nob, f"Caught up-field with no teammate back ({nob:.1f}% of play) — keep one player behind the ball."))
        if dbl >= 6.0:
            weaknesses.append((55 + dbl, f"Double commits with a teammate ({dbl:.1f}% of play) — back off when a teammate is already challenging."))
        if cuts >= 3:
            weaknesses.append((58, f"Cut into a teammate's play {cuts} times — let the teammate ahead finish the challenge."))
        if chase >= 1.8:
            weaknesses.append((50 + chase, f"Chased the ball while a teammate was already on it ({chase:.1f}% of play)."))
        if stacked >= 10.0:
            weaknesses.append((48 + stacked, f"Stayed back while a teammate was already back ({stacked:.0f}% of play) — push up when your teammate covers."))
        # Low offensive presence only counts when he was not holding the last-man role.
        if off3 < 18.0 and float(rot.get("pct_last_man") or 0.0) < 45.0 and float(rot.get("pct_cover") or 0.0) < 15.0:
            weaknesses.append((45, f"Low offensive pressure ({off3:.0f}% in attacking third)."))

    if ha >= max(5.0, ha_ref + 0.8):
        positives.append(f"Strong aerial presence: {ha:.1f}% high-air time!")
    if goals >= 2:
        positives.append(f"Clinical finishing with {goals} goals.")
    if saves >= 2:
        positives.append(f"Solid defense with {saves} saves.")
    if demos >= 2:
        positives.append(f"Physical play with {demos} demolitions.")
    rot_positive = None
    if team_mode:
        cover_def = float(rot.get("pct_cover_of_def_third") or 0.0)
        if def3 >= 40.0 and cover_def >= 35.0:
            rot_positive = (f"Good rotation: covering as last man {cover_def:.0f}% of your defensive-third time while a teammate pushed up.")
        elif float(rot.get("pct_justified_of_def_third") or 0.0) >= 75.0 and def3 >= 40.0:
            rot_positive = "Good defensive positioning: most of your defensive-third time was as last man or defending the ball."
        if rot_positive:
            positives.insert(0, rot_positive)
    elif def3 <= 36.0 and off3 >= 28.0:
        positives.append(f"Great forward pressure ({off3:.0f}% attacking third).")
    if not positives:
        positives.append(f"Good air work ({ha + la:.1f}% total air time)." if (ha + la) >= 20 else "Kept competing to the final whistle.")

    weaknesses.sort(key=lambda x: -x[0])
    return {
        "weaknesses": [w[1] for w in weaknesses],
        "positives": positives,
        "rotation_applied": team_mode,
    }


def analyze_replay(replay_path, stats_dir=None):
    """Run rrrocket on replay_path and return structured analysis dict."""
    proc = subprocess.run(
        [RRROCKET_BIN, "-n", replay_path],
        capture_output=True,
        text=True,
        timeout=60,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"rrrocket failed ({proc.returncode}): {proc.stderr[:300]}")
    data = json.loads(proc.stdout)
    props = data.get("properties") or {}
    objs = data.get("objects") or []
    frames = (data.get("network_frames") or {}).get("frames") or []

    replay_id = props.get("Id") or os.path.splitext(os.path.basename(replay_path))[0]
    st = os.stat(replay_path)
    replay_dt = _parse_replay_date(props.get("Date"), st.st_mtime)
    map_code = props.get("MapName") or ""
    team0_score = int(props.get("Team0Score") or 0)
    team1_score = int(props.get("Team1Score") or 0)
    team_size = int(props.get("TeamSize") or 1)

    # Header PlayerStats baseline
    pstats_by_name = {}
    for ps in props.get("PlayerStats") or []:
        nm = ps.get("Name")
        if nm:
            pstats_by_name[nm] = {
                "name": nm,
                "team": int(ps.get("Team", 0)),
                "online_id": str(ps.get("OnlineID") or ""),
                "score": int(ps.get("Score") or 0),
                "goals": int(ps.get("Goals") or 0),
                "assists": int(ps.get("Assists") or 0),
                "saves": int(ps.get("Saves") or 0),
                "shots": int(ps.get("Shots") or 0),
                "bot": bool(ps.get("bBot")),
            }

    header_goals = props.get("Goals") or []
    goal_frames_set = {int(g["frame"]): g for g in header_goals if "frame" in g}

    # Dynamic actor state
    actor_type = {}          # actor_id -> object name
    team_actors = {}         # actor_id -> 0 or 1
    pri_info = {}            # pri_aid -> {name, team, online_id, touches, demos}
    car_to_pri = {}          # car_aid -> pri_aid
    car_rb = {}              # car_aid -> {x, y, z, vx, vy, vz, speed}
    boost_to_car = {}        # boost_aid -> car_aid
    car_boost = {}           # car_aid -> float (0..100)
    car_boost_init = set()   # car_aid seen boost at least once
    ball_aid = None
    ball_rb = None
    last_hit_team = None

    match_guid = None
    playlist_id = None
    seconds_remaining = 300
    overtime = False
    ball_has_been_hit = False
    in_goal_replay = False

    # Touch & goal tracking
    prev_touches = {}        # player_name -> int
    touch_events = []        # (frame_idx, time_s, player_name, player_team)
    hit_team_events = []     # (frame_idx, time_s, team_num)
    ball_history = {}        # frame_idx -> (speed_kmh, x, y, z, clock_s, overtime)
    demos_by_player = {}     # player_name -> count
    seen_demo_keys = set()

    # Per-player accumulators
    def _new_acc():
        return {
            "active_s": 0.0,
            "speed_sum": 0.0,
            "supersonic_s": 0.0,
            "boost_speed_s": 0.0,
            "slow_s": 0.0,
            "ground_s": 0.0,
            "low_air_s": 0.0,
            "high_air_s": 0.0,
            "def_third_s": 0.0,
            "mid_third_s": 0.0,
            "off_third_s": 0.0,
            "own_half_s": 0.0,
            "opp_half_s": 0.0,
            "behind_ball_s": 0.0,
            "in_front_ball_s": 0.0,
            "boost_time_s": 0.0,
            "boost_weighted": 0.0,
            "boost_used": 0.0,
            "zero_boost_s": 0.0,
            "full_boost_s": 0.0,
            "big_pads": 0,
            "small_pads": 0,
            "wasted_boost": 0.0,
        }

    acc = {}  # player_name -> _new_acc()
    # Heatmaps: [row y 0..31][col x 0..23] in milliseconds
    heat_me = [[0] * HEAT_X for _ in range(HEAT_Y)]
    heat_ball = [[0] * HEAT_X for _ in range(HEAT_Y)]
    heat_opp = [[0] * HEAT_X for _ in range(HEAT_Y)]

    prev_time = None
    last_goal_frame = -999
    rot_samples = []

    for idx, fr in enumerate(frames):
        t = float(fr.get("time") or 0.0)
        dt = (t - prev_time) if prev_time is not None else 0.0
        prev_time = t
        if dt < 0:
            dt = 0.0
        if dt > 0.25:
            dt = 0.25

        # Handle deleted actors
        for da in fr.get("deleted_actors") or []:
            actor_type.pop(da, None)
            car_to_pri.pop(da, None)
            car_rb.pop(da, None)
            boost_to_car.pop(da, None)
            car_boost.pop(da, None)
            car_boost_init.discard(da)
            if da == ball_aid:
                ball_aid = None
                ball_rb = None

        # Handle new actors
        for na in fr.get("new_actors") or []:
            aid = na["actor_id"]
            oname = objs[na["object_id"]] if na["object_id"] < len(objs) else ""
            actor_type[aid] = oname
            if oname == "Archetypes.Teams.Team0":
                team_actors[aid] = 0
            elif oname == "Archetypes.Teams.Team1":
                team_actors[aid] = 1
            elif oname.startswith("Archetypes.Ball."):
                ball_aid = aid
            elif oname == "TAGame.Default__PRI_TA":
                pri_info.setdefault(aid, {"name": None, "team": None, "online_id": None, "touches": 0})

        # Handle updated actors
        for ua in fr.get("updated_actors") or []:
            aid = ua["actor_id"]
            oname = objs[ua["object_id"]] if ua["object_id"] < len(objs) else ""
            attr = ua.get("attribute") or {}

            if oname == "ProjectX.GRI_X:MatchGUID":
                val = attr.get("String")
                if val:
                    match_guid = val
            elif oname == "ProjectX.GRI_X:ReplicatedGamePlaylist":
                val = attr.get("Int")
                if val is not None:
                    playlist_id = int(val)
            elif oname == "TAGame.GameEvent_Soccar_TA:SecondsRemaining":
                val = attr.get("Int")
                if val is not None:
                    seconds_remaining = int(val)
            elif oname == "TAGame.GameEvent_Soccar_TA:bOverTime":
                overtime = bool(attr.get("Boolean"))
            elif oname == "TAGame.GameEvent_Soccar_TA:bBallHasBeenHit":
                new_hit = bool(attr.get("Boolean"))
                if new_hit and not ball_has_been_hit:
                    in_goal_replay = False
                ball_has_been_hit = new_hit
            elif oname == "TAGame.GameEvent_TA:ReplicatedRoundCountDownNumber":
                # Kickoff countdown started -> definitely out of goal replay
                in_goal_replay = False
            elif oname == "Engine.PlayerReplicationInfo:PlayerName":
                nm = attr.get("String")
                if nm:
                    p = pri_info.setdefault(aid, {"name": nm, "team": None, "online_id": None, "touches": 0})
                    p["name"] = nm
                    if nm in pstats_by_name and p["team"] is None:
                        p["team"] = pstats_by_name[nm]["team"]
                        p["online_id"] = pstats_by_name[nm]["online_id"]
            elif oname == "Engine.PlayerReplicationInfo:Team":
                aa = attr.get("ActiveActor") or {}
                ta = aa.get("actor")
                if ta in team_actors:
                    p = pri_info.setdefault(aid, {"name": None, "team": None, "online_id": None, "touches": 0})
                    p["team"] = team_actors[ta]
            elif oname == "Engine.PlayerReplicationInfo:UniqueId":
                uid = attr.get("UniqueId") or {}
                rid = uid.get("remote_id") or {}
                if isinstance(rid, dict):
                    for _, v in rid.items():
                        if isinstance(v, (str, int)):
                            p = pri_info.setdefault(aid, {"name": None, "team": None, "online_id": None, "touches": 0})
                            p["online_id"] = str(v)
                            break
            elif oname == "TAGame.PRI_TA:BallTouches":
                val = int(attr.get("Int") or 0)
                p = pri_info.setdefault(aid, {"name": None, "team": None, "online_id": None, "touches": 0})
                p["touches"] = max(p["touches"], val)
                nm = p.get("name")
                if nm and val > prev_touches.get(nm, 0):
                    prev_touches[nm] = val
                    tm = p.get("team")
                    if tm is None and nm in pstats_by_name:
                        tm = pstats_by_name[nm]["team"]
                    touch_events.append((idx, t, nm, tm))
            elif oname == "Engine.Pawn:PlayerReplicationInfo":
                aa = attr.get("ActiveActor") or {}
                if aa.get("active") and aa.get("actor") is not None:
                    car_to_pri[aid] = aa["actor"]
            elif oname == "TAGame.CarComponent_TA:Vehicle":
                aa = attr.get("ActiveActor") or {}
                if aa.get("active") and aa.get("actor") is not None:
                    boost_to_car[aid] = aa["actor"]
            elif oname == "TAGame.CarComponent_Boost_TA:ReplicatedBoost":
                rb = attr.get("ReplicatedBoost") or {}
                raw_b = rb.get("boost_amount")
                if raw_b is not None:
                    cid = boost_to_car.get(aid)
                    if cid is not None:
                        new_b = max(0.0, min(100.0, float(raw_b) * 100.0 / 255.0))
                        prev_b = car_boost.get(cid)
                        car_boost[cid] = new_b
                        if cid in car_boost_init and prev_b is not None and ball_has_been_hit and not in_goal_replay:
                            pri_aid = car_to_pri.get(cid)
                            p = pri_info.get(pri_aid) if pri_aid is not None else None
                            nm = p.get("name") if p else None
                            if nm:
                                pa = acc.setdefault(nm, _new_acc())
                                delta = new_b - prev_b
                                if delta < -0.5:
                                    pa["boost_used"] += -delta
                                elif delta > 2.0:
                                    if delta >= 25.0 or (new_b >= 99.5 and prev_b < 88.0):
                                        pa["big_pads"] += 1
                                        pa["wasted_boost"] += prev_b
                                    else:
                                        pa["small_pads"] += 1
                                        if prev_b > 88.0:
                                            pa["wasted_boost"] += (prev_b + 12.0 - 100.0)
                        car_boost_init.add(cid)
            elif oname == "TAGame.RBActor_TA:ReplicatedRBState":
                rb = attr.get("RigidBody") or {}
                loc = rb.get("location")
                vel = rb.get("linear_velocity")
                if loc:
                    vx = float(vel["x"]) if vel else 0.0
                    vy = float(vel["y"]) if vel else 0.0
                    vz = float(vel["z"]) if vel else 0.0
                    spd = math.sqrt(vx * vx + vy * vy + vz * vz)
                    state_obj = {
                        "x": float(loc["x"]), "y": float(loc["y"]), "z": float(loc["z"]),
                        "vx": vx, "vy": vy, "vz": vz, "speed": spd,
                    }
                    if aid == ball_aid or actor_type.get(aid, "").startswith("Archetypes.Ball."):
                        ball_aid = aid
                        ball_rb = state_obj
                    elif actor_type.get(aid, "").startswith("Archetypes.Car."):
                        car_rb[aid] = state_obj
            elif oname == "TAGame.Ball_TA:HitTeamNum":
                val = attr.get("Byte")
                if val is not None:
                    last_hit_team = int(val)
                    hit_team_events.append((idx, t, last_hit_team))
            elif oname == "TAGame.Car_TA:ReplicatedDemolishExtended":
                de = attr.get("DemolishExtended") or {}
                apri = (de.get("attacker_pri") or {}).get("actor")
                vpri = (de.get("victim_pri") or {}).get("actor")
                if apri in pri_info and apri != vpri:
                    aname = pri_info[apri].get("name")
                    # Deduplicate same demo across keyframes (bucket by 2 sec)
                    dkey = (aname, vpri, int(t // 2))
                    if aname and dkey not in seen_demo_keys:
                        seen_demo_keys.add(dkey)
                        demos_by_player[aname] = demos_by_player.get(aname, 0) + 1

        # Record ball state around goals
        if ball_rb is not None:
            ball_history[idx] = (
                ball_rb["speed"] * UU_TO_KMH,
                ball_rb["x"], ball_rb["y"], ball_rb["z"],
                seconds_remaining, overtime, t,
            )

        # Check if this frame is a goal frame -> enter goal replay after integrating
        if idx in goal_frames_set:
            in_goal_replay = True
            last_goal_frame = idx

        # Integrate active gameplay stats
        if dt > 0 and ball_has_been_hit and not in_goal_replay:
            dt_ms = int(round(dt * 1000.0))
            if ball_rb is not None:
                bx, by = _heat_bin(ball_rb["x"], ball_rb["y"])
                heat_ball[by][bx] += dt_ms

            for cid, rb in car_rb.items():
                pri_aid = car_to_pri.get(cid)
                if pri_aid is None or pri_aid not in pri_info:
                    continue
                p = pri_info[pri_aid]
                nm = p.get("name")
                if not nm:
                    continue
                tm = p.get("team")
                if tm is None and nm in pstats_by_name:
                    tm = pstats_by_name[nm]["team"]
                if tm not in (0, 1):
                    continue

                pa = acc.setdefault(nm, _new_acc())
                pa["active_s"] += dt

                # Speed
                spd = rb["speed"]
                pa["speed_sum"] += spd * dt
                if spd >= SPEED_SUPERSONIC:
                    pa["supersonic_s"] += dt
                elif spd >= SPEED_BOOST:
                    pa["boost_speed_s"] += dt
                else:
                    pa["slow_s"] += dt

                # Air / ground
                z = rb["z"]
                if z < Z_GROUND:
                    pa["ground_s"] += dt
                elif z < Z_HIGH_AIR:
                    pa["low_air_s"] += dt
                else:
                    pa["high_air_s"] += dt

                # Positioning (normalized so own goal is -5120, opponent goal is +5120)
                sign = 1.0 if tm == 0 else -1.0
                ny = rb["y"] * sign
                if ny < -THIRD_Y:
                    pa["def_third_s"] += dt
                elif ny <= THIRD_Y:
                    pa["mid_third_s"] += dt
                else:
                    pa["off_third_s"] += dt

                if ny < 0:
                    pa["own_half_s"] += dt
                else:
                    pa["opp_half_s"] += dt

                if ball_rb is not None:
                    nby = ball_rb["y"] * sign
                    if ny < nby:
                        pa["behind_ball_s"] += dt
                    else:
                        pa["in_front_ball_s"] += dt

                # Boost
                b = car_boost.get(cid)
                if b is not None:
                    pa["boost_time_s"] += dt
                    pa["boost_weighted"] += b * dt
                    if b < 1.0:
                        pa["zero_boost_s"] += dt
                    elif b >= 99.5:
                        pa["full_boost_s"] += dt

                # Heatmaps
                hx, hy = _heat_bin(rb["x"], rb["y"])
                if is_me_player(nm, p.get("online_id")):
                    heat_me[hy][hx] += dt_ms
                else:
                    heat_opp[hy][hx] += dt_ms

        if dt > 0 and ball_has_been_hit and not in_goal_replay and ball_rb is not None:
            cars_now = []
            for cid, rb in car_rb.items():
                pri_aid = car_to_pri.get(cid)
                p = pri_info.get(pri_aid) if pri_aid is not None else None
                if not p or not p.get("name"):
                    continue
                tm = p.get("team")
                if tm is None and p["name"] in pstats_by_name:
                    tm = pstats_by_name[p["name"]]["team"]
                if tm in (0, 1):
                    cars_now.append((p["name"], tm, rb["x"], rb["y"], rb["vx"], rb["vy"]))
            uniq = {}
            for c in cars_now:
                uniq[(c[0], c[1])] = c   # one car per player (newest actor wins)
            rot_samples.append((idx, dt, (ball_rb["x"], ball_rb["y"]), list(uniq.values())))

    # Build goals list with speed, position, clock, last touch & own-goal flag
    goals_out = []
    for g in header_goals:
        gf = int(g.get("frame") or 0)
        scorer = g.get("PlayerName") or "?"
        scorer_team = int(g.get("PlayerTeam", 0))

        # Peak ball speed in [gf-12, gf+2]
        best_spd = 0.0
        g_pos = None
        g_clock = None
        g_ot = False
        g_time = None
        for f_i in range(max(0, gf - 12), gf + 3):
            bh = ball_history.get(f_i)
            if bh:
                if bh[0] > best_spd:
                    best_spd = bh[0]
                if f_i <= gf or g_pos is None:
                    g_pos = [round(bh[1], 1), round(bh[2], 1), round(bh[3], 1)]
                    g_clock = bh[4]
                    g_ot = bh[5]
                    g_time = bh[6]

        # Last hit team before goal
        lt_team = None
        for h_f, h_t, h_tm in reversed(hit_team_events):
            if h_f <= gf + 2:
                lt_team = h_tm
                break

        # Last touch player before goal (matching lt_team if known)
        lt_player = None
        lt_player_team = None
        for t_f, t_t, t_nm, t_tm in reversed(touch_events):
            if t_f <= gf + 2:
                if lt_team is None or t_tm == lt_team:
                    lt_player = t_nm
                    lt_player_team = t_tm
                    break
        if lt_player is None:
            for t_f, t_t, t_nm, t_tm in reversed(touch_events):
                if t_f <= gf + 2:
                    lt_player = t_nm
                    lt_player_team = t_tm
                    break

        own_goal = bool(lt_team is not None and lt_team != scorer_team)
        goals_out.append({
            "frame": gf,
            "time_s": round(g_time, 1) if g_time is not None else None,
            "clock_s": g_clock,
            "overtime": g_ot,
            "scorer": scorer,
            "scorer_team": scorer_team,
            "is_me": is_me_player(scorer),
            "ball_speed_kmh": round(best_spd, 1),
            "ball_pos": g_pos,
            "last_touch": lt_player,
            "last_touch_team": lt_team if lt_team is not None else lt_player_team,
            "own_goal": own_goal,
        })

    # Finalize per-player stats
    players_out = []
    all_names = list(pstats_by_name.keys())
    for nm in acc:
        if nm not in pstats_by_name:
            all_names.append(nm)

    my_name = None
    my_team = None
    for nm in all_names:
        ps = pstats_by_name.get(nm) or {"name": nm, "team": 0, "online_id": "", "score": 0, "goals": 0, "assists": 0, "saves": 0, "shots": 0, "bot": False}
        pa = acc.get(nm) or _new_acc()
        act = pa["active_s"] or 1.0
        bt = pa["boost_time_s"] or act
        pct = lambda v, tot=act: round(100.0 * v / tot, 1)
        me_flag = is_me_player(nm, ps.get("online_id"))
        if me_flag:
            my_name = nm
            my_team = ps["team"]
        touches = prev_touches.get(nm, 0)
        players_out.append({
            "name": nm,
            "team": ps["team"],
            "is_me": me_flag,
            "online_id": ps.get("online_id") or "",
            "score": ps["score"],
            "goals": ps["goals"],
            "assists": ps["assists"],
            "saves": ps["saves"],
            "shots": ps["shots"],
            "demos": demos_by_player.get(nm, 0),
            "touches": touches,
            "active_s": round(pa["active_s"], 1),
            "speed": {
                "avg_uu": round(pa["speed_sum"] / act, 0),
                "avg_kmh": round((pa["speed_sum"] / act) * UU_TO_KMH, 1),
                "pct_supersonic": pct(pa["supersonic_s"]),
                "pct_boost_speed": pct(pa["boost_speed_s"]),
                "pct_slow": pct(pa["slow_s"]),
            },
            "air": {
                "pct_ground": pct(pa["ground_s"]),
                "pct_low_air": pct(pa["low_air_s"]),
                "pct_high_air": pct(pa["high_air_s"]),
            },
            "positioning": {
                "pct_def_third": pct(pa["def_third_s"]),
                "pct_mid_third": pct(pa["mid_third_s"]),
                "pct_off_third": pct(pa["off_third_s"]),
                "pct_own_half": pct(pa["own_half_s"]),
                "pct_opp_half": pct(pa["opp_half_s"]),
                "pct_behind_ball": pct(pa["behind_ball_s"]),
                "pct_in_front_ball": pct(pa["in_front_ball_s"]),
            },
            "boost": {
                "avg": round(pa["boost_weighted"] / bt, 1),
                "per_min": round(pa["boost_used"] / (act / 60.0), 1),
                "used": round(pa["boost_used"], 0),
                "pct_zero": pct(pa["zero_boost_s"], bt),
                "time_zero_s": round(pa["zero_boost_s"], 1),
                "pct_full": pct(pa["full_boost_s"], bt),
                "time_full_s": round(pa["full_boost_s"], 1),
                "big_pads": pa["big_pads"],
                "small_pads": pa["small_pads"],
                "wasted": round(pa["wasted_boost"], 0),
            },
        })

    # Sort: me first, then team, then score desc
    players_out.sort(key=lambda p: (0 if p["is_me"] else 1, p["team"], -p["score"]))

    result = None
    if my_team in (0, 1):
        mine = team0_score if my_team == 0 else team1_score
        theirs = team1_score if my_team == 0 else team0_score
        result = "W" if mine > theirs else ("L" if mine < theirs else "D")

    linked = _link_logged_match(stats_dir, match_guid, replay_dt, all_names, [team0_score, team1_score]) if stats_dir else None

    duration_s = round(float(frames[-1]["time"]), 1) if frames else 0.0
    rotation = compute_rotation(rot_samples, my_name, my_team, touch_events)
    review = build_replay_review({"players": players_out, "rotation": rotation})

    return {
        "version": 1,
        "id": replay_id,
        "file": os.path.basename(replay_path),
        "analyzed_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "date": replay_dt.isoformat(timespec="seconds"),
        "date_display": replay_dt.strftime("%Y-%m-%d %H:%M"),
        "match_guid": match_guid,
        "map": map_code,
        "arena_name": _arena_name(map_code),
        "playlist_id": playlist_id,
        "playlist_name": _playlist_name(playlist_id),
        "team_size": team_size,
        "score": [team0_score, team1_score],
        "my_name": my_name,
        "my_team": my_team,
        "result": result,
        "duration_s": duration_s,
        "overtime": overtime,
        "linked_match": linked,
        "players": players_out,
        "goals": goals_out,
        "rotation": rotation,
        "review": review,
        "heatmaps": {
            "grid_x": HEAT_X,
            "grid_y": HEAT_Y,
            "me": heat_me,
            "ball": heat_ball,
            "opponents": heat_opp,
            "me_max": max((max(r) for r in heat_me), default=1) or 1,
            "ball_max": max((max(r) for r in heat_ball), default=1) or 1,
        },
    }


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: rl_replay_analyzer.py <replay.replay> [stats_dir]")
        sys.exit(1)
    sdir = sys.argv[2] if len(sys.argv) > 2 else os.path.expanduser("~/rl-stats")
    res = analyze_replay(sys.argv[1], sdir)
    # Print compact summary without raw heatmap matrices
    compact = dict(res)
    compact["heatmaps"] = {k: v for k, v in res["heatmaps"].items() if k not in ("me", "ball", "opponents")}
    print(json.dumps(compact, indent=2, ensure_ascii=False))
